"""The authenticated client API: cached state out, one gated command path in.

A command runs entirely inside its HTTP request: ticket, authorize, transmit. There
is no queue and no retry. A command not yet redeemed when its request ends is revoked;
one already redeemed may still reach the bus, and the answer or the log says so.
Commands are not accepted over the WebSocket.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect, WebSocketState

from camp_tender.config import validate_token
from camp_tender.devices import (
    MAX_NAME,
    Device,
    DeviceRegistry,
    PairingError,
    pairing_url,
    qr_rows,
)
from camp_tender.drivers.base import CommandDriver
from camp_tender.gatekeeper import Gatekeeper
from camp_tender.models import (
    CommandAction,
    CommandDenied,
    CommandRequest,
    DenyReason,
    StateValue,
)
from camp_tender.state_store import Delta, Snapshot, StateStore
from camp_tender.web_ui import add_routes, is_open

logger = logging.getLogger(__name__)

HEARTBEAT_S = 1.0
CLIENT_STALE_AFTER_MS = 3_000
CLIENT_DISCONNECTED_AFTER_MS = 10_000
MAX_MESSAGE_BYTES = 4096
MAX_WS_CLIENTS = 16
MAX_WS_UNAUTHENTICATED = 4
AUTH_TIMEOUT_S = 5.0
SEND_TIMEOUT_S = 5.0
"""A client that cannot take a message for this long is dropped, not buffered for."""
COMMAND_TIMEOUT_S = 2.0
"""How long a command may take before the request gives up on it. The gatekeeper enforces
the TTL itself, before each frame. A job already running then gets up to
``SETTLE_TIMEOUT_S`` more, so a request can last the sum of the two."""
SETTLE_TIMEOUT_S = 5.0
"""How long a request that ended early waits for a transmit job already running.

Such a job is bounded (a netlink read, a capped drain, a non-blocking send), so one that
takes longer than this is stuck, and the gatekeeper latches a fault.
"""

# WebSocket close codes. The 44xx ones are from the range reserved for applications.
WS_POLICY = 1008
WS_TOO_BIG = 1009
WS_TRY_LATER = 1013
WS_UNAUTHORIZED = 4401
WS_AUTH_TIMEOUT = 4408

REFUSAL_LOG_S = 10.0
"""Anybody may try to pair, so refusals are logged no more often than this."""

PAIR_PATH = "/api/v1/pair"
"""Open without a token: a new device has none yet. It needs a pairing code instead."""

_NO_STORE = {"Cache-Control": "no-store"}
_FORBIDDEN = frozenset(
    {
        DenyReason.NOT_ALLOWLISTED,
        DenyReason.ACTION_NOT_ALLOWED,
        DenyReason.CLASS_NOT_WRITABLE,
        DenyReason.NOT_AUTHORIZED,
    }
)
# Monotonic times mean nothing outside this process, so they never go to a client.
_INTERNAL = {"last_rx_monotonic", "last_valid_sample_monotonic", "last_change_monotonic"}


class _NotSentError(Exception):
    """The request ended before its command did, and the command was not sent."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class _Body(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class _CodeRequest(_Body):
    origin: str = Field(max_length=120)


class _PairRequest(_Body):
    code: str = Field(min_length=1, max_length=100)
    name: str = Field(max_length=200)


class _Auth:
    """Tells who a token belongs to: a paired device, or the holder of the API token."""

    def __init__(self, token: str, devices: DeviceRegistry) -> None:
        self._token = validate_token(token).encode()
        self._devices = devices
        self._owner = Device(id="", name="API token", token_hash="")  # never revoked

    def caller(self, candidate: object) -> Device | None:
        if not isinstance(candidate, str):
            return None
        if secrets.compare_digest(candidate.encode("utf-8", "surrogatepass"), self._token):
            return self._owner
        return self._devices.identify(candidate)

    def header_caller(self, header: str) -> Device | None:
        scheme, _, credentials = header.partition(" ")
        return self.caller(credentials.strip()) if scheme.lower() == "bearer" else None


class _RequireBearer:
    """Guards every HTTP path, unknown ones included, so a new route starts closed.

    The exceptions are /healthz, the web UI's own files and, where pairing is set up, PAIR_PATH,
    each by its exact path.
    WebSockets authenticate in their own handler, because browsers cannot set headers there.
    """

    def __init__(self, app: ASGIApp, auth: _Auth, pairing: bool) -> None:
        self._app = app
        self._auth = auth
        self._pairing = pairing

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not (
            scope["path"] == "/healthz" or is_open(scope["method"], scope["path"])
        ):
            refusal = self._refusal(scope)
            if refusal is not None:
                await refusal(scope, receive, send)
                return
        await self._app(scope, receive, send)

    def _refusal(self, scope: Scope) -> JSONResponse | None:
        headers = Headers(scope=scope)
        if not self._pairing or (scope["method"], scope["path"]) != ("POST", PAIR_PATH):
            caller = self._auth.header_caller(headers.get("authorization", ""))
            if caller is None:
                return _unauthorized()
            scope.setdefault("state", {})["caller"] = caller
        if "transfer-encoding" in headers:
            return _error(411, "length_required")
        length = headers.get("content-length", "0")
        if not length.isdecimal() or int(length) > MAX_MESSAGE_BYTES:
            return _error(413, "too_large")
        return None


def _error(
    status: int, reason: str, detail: str = "", headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        {"reason": reason, "detail": detail},
        status_code=status,
        headers={**_NO_STORE, **(headers or {})},
    )


def _unauthorized() -> JSONResponse:
    return _error(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})


_PAIRING_STATUS = {
    "bad_origin": 422,
    "code_refused": 403,
    "too_many_devices": 409,
    "pairing_off": 503,
    "not_saved": 500,
}


def _not_paired(exc: PairingError) -> JSONResponse:
    return _error(_PAIRING_STATUS[exc.reason], exc.reason, exc.detail)


def _denied(exc: CommandDenied) -> JSONResponse:
    if exc.reason is DenyReason.RATE_LIMITED:
        status = 429
    else:
        status = 403 if exc.reason in _FORBIDDEN else 409
    return _error(status, exc.reason.value, exc.detail)


def _body(state: Snapshot | Delta, store: StateStore) -> dict[str, Any]:
    body = state.model_dump(mode="json", exclude={"records": {"__all__": _INTERNAL}})
    for shown, record in zip(body["records"], state.records, strict=True):
        # As of now. A client adds the time since the message, by its own clock.
        age = store.age_s(record)
        shown["age_ms"] = None if age is None else round(age * 1000)
    return body


def _requested(command: CommandRequest) -> StateValue:
    if command.brightness is not None:
        return command.brightness
    return command.action is CommandAction.TURN_ON


async def _until_disconnected(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


def create_app(
    *,
    store: StateStore,
    gatekeeper: Gatekeeper,
    command_driver: CommandDriver | None,
    token: str,
    mock: bool = False,
    devices: DeviceRegistry | None = None,
    clock: Callable[[], float] = time.monotonic,
    heartbeat_s: float = HEARTBEAT_S,
    auth_timeout_s: float = AUTH_TIMEOUT_S,
) -> FastAPI:
    registry = devices if devices is not None else DeviceRegistry()
    auth = _Auth(token, registry)
    app = FastAPI(title="camp-tender", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(_RequireBearer, auth=auth, pairing=registry.enabled)
    add_routes(app)

    def _command_state() -> dict[str, Any]:
        reason = gatekeeper.inhibit_reason
        return {
            "mock": mock,
            "commands_inhibited": reason is not None,
            "inhibit_reason": reason,
            "commands_available": command_driver is not None and command_driver.can_transmit,
            "controls": {
                name: {"actions": [action.value for action in actions]}
                for name, actions in gatekeeper.controls.items()
            },
        }

    def _source_state() -> dict[str, Any]:
        return {"sources": {s.value: x.model_dump(mode="json") for s, x in store.sources().items()}}

    def _snapshot_body() -> dict[str, Any]:
        return {**_body(store.snapshot(), store), **_command_state(), **_source_state()}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        # Always 200: an unhealthy container invites a restart, which would clear the latch.
        return {"status": "degraded" if gatekeeper.fault_latched else "ok"}

    @app.get("/api/v1/snapshot")
    async def snapshot() -> JSONResponse:
        return JSONResponse(_snapshot_body(), headers=_NO_STORE)

    @app.post("/api/v1/command-tickets")
    async def command_tickets() -> JSONResponse:
        try:
            ticket = gatekeeper.issue_ticket()
        except CommandDenied as exc:
            return _denied(exc)
        return JSONResponse(ticket.model_dump(mode="json"), status_code=201, headers=_NO_STORE)

    @app.post("/api/v1/commands")
    async def commands(command: CommandRequest, request: Request) -> JSONResponse:
        if command_driver is None or not command_driver.can_transmit:
            return _error(503, "no_transmitter", "no driver can transmit; nothing was queued")
        if request.state.caller.revoked.is_set():
            # Removed while its request was still arriving.
            return _unauthorized()
        started = clock()
        try:
            await _execute(command, request, command_driver)
        except CommandDenied as exc:
            return _denied(exc)
        except _NotSentError as exc:
            logger.warning(
                "command %s not sent: %s (%s)", command.request_id, exc.reason, exc.__cause__
            )
            return _error(exc.status, exc.reason, "nothing was sent")
        except TimeoutError:
            logger.warning("command %s timed out, outcome unknown", command.request_id)
            return _error(
                504,
                "outcome_unknown",
                "timed out; the outcome is unknown, check the reported state",
            )
        except Exception:
            logger.exception("command %s failed in the driver", command.request_id)
            return _error(502, "driver_error", "the outcome is unknown; check the reported state")
        logger.info(
            "command %s sent: %s %s in %.0f ms",
            command.request_id,
            command.action.value,
            command.logical_device_id,
            (clock() - started) * 1000,
        )
        # Sent is not done. Only telemetry says what the device did.
        return JSONResponse(
            {"request_id": str(command.request_id), "status": "transmitted"},
            status_code=202,
            headers=_NO_STORE,
        )

    async def _execute(command: CommandRequest, request: Request, driver: CommandDriver) -> None:
        authorized = gatekeeper.authorize(command)
        device = command.logical_device_id
        tracked = store.get(device) is not None
        if tracked:
            store.set_pending(device, command.request_id, _requested(command))
        execution = asyncio.ensure_future(driver.execute(authorized))
        watcher = asyncio.create_task(_until_disconnected(request))
        revoked = False
        try:
            ended: _NotSentError | None = None
            try:
                async with asyncio.timeout(COMMAND_TIMEOUT_S):
                    await asyncio.wait({execution, watcher}, return_when=asyncio.FIRST_COMPLETED)
            except TimeoutError:
                ended = _NotSentError(504, "timeout")
            if ended is None and not execution.done():
                ended = _NotSentError(499, "client_disconnected")
            if ended is not None:
                # Taken back before waiting: see _settle.
                revoked = gatekeeper.revoke(authorized)
                await _settle(command, execution, ended)
            execution.result()
        finally:
            # Whatever ended the request, a command not yet redeemed dies with it. Revoking
            # comes first, before any await, so that a cancelled request is covered too.
            revoked = gatekeeper.revoke(authorized) or revoked
            if not revoked and not execution.done():
                # Redeemed, or voided by the gatekeeper: the "redeemed" log line says which.
                logger.warning(
                    "command %s could not be revoked and may still be sent after its request ended",
                    command.request_id,
                )
            execution.cancel()
            watcher.cancel()
            await asyncio.gather(execution, watcher, return_exceptions=True)
            if tracked:
                store.clear_pending(device, command.request_id)

    async def _settle(
        command: CommandRequest, execution: asyncio.Future[None], ended: _NotSentError
    ) -> None:
        """The request ended before its command did, which the caller has just revoked.

        A transmit job already running on the CAN thread cannot be cancelled, so cancelling
        only its task would let it redeem and send after the answer. Revoked, it is refused
        at redeem instead, unless it has redeemed already. Waiting for it lets the answer
        say which.
        """
        done, _ = await asyncio.wait({execution}, timeout=SETTLE_TIMEOUT_S)
        if not done:
            gatekeeper.inhibit("a transmit job did not finish after its request ended")
            raise TimeoutError
        if execution.cancelled():
            raise RuntimeError("the transmit job was cancelled; the outcome is unknown")
        error = execution.exception()
        if error is None:
            logger.warning(
                "command %s was redeemed before its request ended (%s), so it was sent",
                command.request_id,
                ended.reason,
            )
        elif isinstance(error, CommandDenied):
            raise ended from error

    @app.get("/api/v1/devices")
    async def list_devices(request: Request) -> JSONResponse:
        if not registry.enabled:
            return _not_paired(PairingError("pairing_off", "pairing is not set up here"))
        shown = [
            {
                "id": device.id,
                "name": device.name,
                "connected": device.connections > 0,
                "current": device is request.state.caller,
            }
            for device in registry.devices
        ]
        return JSONResponse({"devices": shown, "code_id": registry.code_id}, headers=_NO_STORE)

    @app.post("/api/v1/pairing-codes")
    async def pairing_codes(wanted: _CodeRequest, request: Request) -> JSONResponse:
        if request.state.caller.revoked.is_set():
            return _unauthorized()
        try:
            pairing_url(wanted.origin, "")  # a bad address must not cancel the last code
            made = registry.new_code()
        except PairingError as exc:
            return _not_paired(exc)
        url = pairing_url(wanted.origin, made.code)
        logger.info("%r made a pairing code", request.state.caller.name)
        answer = {
            "url": url,
            # A few ms on a PC and more on a Pi, on the loop that times the commands.
            "qr": await asyncio.to_thread(qr_rows, url),
            "code_id": made.id,
            "expires_in_ms": round(made.ttl_s * 1000),
        }
        return JSONResponse(answer, status_code=201, headers=_NO_STORE)

    refusal_logged = -REFUSAL_LOG_S + clock()

    @app.post(PAIR_PATH)
    async def pair(wanted: _PairRequest) -> JSONResponse:
        nonlocal refusal_logged
        name = " ".join(wanted.name.split())
        if not 1 <= len(name) <= MAX_NAME or not name.isprintable():
            # Checked first, so that a bad name does not use up the code.
            return _error(422, "bad_name", f"a name has 1 to {MAX_NAME} ordinary characters")
        try:
            device, device_token = await registry.pair(wanted.code, name)
        except PairingError as exc:
            if clock() - refusal_logged >= REFUSAL_LOG_S:
                refusal_logged = clock()
                logger.warning("refused to pair a device: %s", exc.reason)
            return _not_paired(exc)
        answer = {"token": device_token, "name": device.name}
        return JSONResponse(answer, status_code=201, headers=_NO_STORE)

    @app.delete("/api/v1/devices/{device_id}")
    async def remove_device(device_id: str, request: Request) -> Response:
        logger.info("%r asks to remove device %r", request.state.caller.name, device_id[:40])
        try:
            found = await registry.remove(device_id)
        except PairingError as exc:
            return _not_paired(exc)
        if not found:
            return _error(404, "no_such_device")
        return Response(status_code=204, headers=_NO_STORE)

    clients = 0
    unauthenticated = 0

    @app.websocket("/api/v1/ws")
    async def ws(websocket: WebSocket) -> None:
        nonlocal clients, unauthenticated
        header = websocket.headers.get("authorization")
        caller = None if header is None else auth.header_caller(header)
        if header is not None and caller is None:
            await websocket.close(WS_UNAUTHORIZED)
            return
        if header is None:
            if unauthenticated >= MAX_WS_UNAUTHENTICATED:
                await websocket.close(WS_TRY_LATER)
                return
            unauthenticated += 1
            try:
                caller = await _authenticate(websocket)
            finally:
                unauthenticated -= 1
        if caller is None:
            return
        if clients >= MAX_WS_CLIENTS:
            await websocket.close(WS_TRY_LATER)
            return
        clients += 1
        caller.connections += 1
        try:
            if header is not None:
                await websocket.accept()
            await _serve(websocket, caller)
        finally:
            clients -= 1
            caller.connections -= 1

    async def _authenticate(websocket: WebSocket) -> Device | None:
        await websocket.accept()
        try:
            async with asyncio.timeout(auth_timeout_s):
                first = await websocket.receive()
        except TimeoutError:
            await _close(websocket, WS_AUTH_TIMEOUT)
            return None
        text = first.get("text") or ""
        if len(text) > MAX_MESSAGE_BYTES:
            await _close(websocket, WS_TOO_BIG)
            return None
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):
            message = None
        caller = None
        if isinstance(message, dict) and message.get("type") == "auth":
            caller = auth.caller(message.get("token"))
        if caller is None:
            await _close(websocket, WS_UNAUTHORIZED)
        return caller

    async def _serve(websocket: WebSocket, caller: Device) -> None:
        # This socket only sends, so any incoming message ends it, a disconnect included.
        receiver = asyncio.ensure_future(websocket.receive())
        sender = asyncio.create_task(_send_state(websocket))
        removed = asyncio.create_task(caller.revoked.wait())
        try:
            await asyncio.wait({sender, receiver, removed}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            sender.cancel()
            receiver.cancel()
            removed.cancel()
            results = await asyncio.gather(sender, receiver, removed, return_exceptions=True)
        for result in results:
            # TimeoutError is an OSError: a client that stopped reading.
            if isinstance(result, Exception) and not isinstance(
                result, WebSocketDisconnect | OSError
            ):
                logger.error("websocket failed", exc_info=result)
        await _close(websocket, WS_UNAUTHORIZED if caller.revoked.is_set() else WS_POLICY)

    async def _send(websocket: WebSocket, kind: str, body: dict[str, Any]) -> None:
        async with asyncio.timeout(SEND_TIMEOUT_S):
            await websocket.send_json({"type": kind, **body})

    async def _send_state(websocket: WebSocket) -> None:
        # Subscribe first: a change between the two would otherwise be lost.
        with store.subscribe() as subscription:
            await _send(
                websocket,
                "hello",
                {
                    "boot_id": store.boot_id,
                    "heartbeat_ms": round(heartbeat_s * 1000),
                    "stale_after_ms": CLIENT_STALE_AFTER_MS,
                    "disconnected_after_ms": CLIENT_DISCONNECTED_AFTER_MS,
                    **_command_state(),
                },
            )
            current = _snapshot_body()
            await _send(websocket, "snapshot", current)
            revision = current["revision"]
            loop = asyncio.get_running_loop()
            next_beat = loop.time() + heartbeat_s
            while True:
                if loop.time() >= next_beat:
                    next_beat = loop.time() + heartbeat_s
                    store.age()
                    # Repeated here because they can change after hello, with no state delta.
                    beat = {
                        "boot_id": store.boot_id,
                        "revision": revision,
                        **_command_state(),
                        **_source_state(),
                    }
                    await _send(websocket, "heartbeat", beat)
                try:
                    async with asyncio.timeout_at(next_beat):
                        delta = await subscription.get()
                except TimeoutError:
                    continue
                if delta is not None and delta.revision <= revision:
                    continue
                if delta is None or delta.prev_revision != revision:
                    await _send(websocket, "resync", {"reason": "overflow"})
                    current = _snapshot_body()
                    await _send(websocket, "snapshot", current)
                    revision = current["revision"]
                    continue
                await _send(websocket, "delta", _body(delta, store))
                revision = delta.revision

    async def _close(websocket: WebSocket, code: int) -> None:
        if WebSocketState.DISCONNECTED in (websocket.client_state, websocket.application_state):
            return
        try:
            async with asyncio.timeout(1.0):
                await websocket.close(code)
        except (RuntimeError, OSError, WebSocketDisconnect):
            logger.debug("websocket was already gone")

    return app
