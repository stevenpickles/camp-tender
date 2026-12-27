"""The HTTP API: who may call it, and what a refused command does."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import httpx
import pytest
from camp_tender import api
from camp_tender.api import create_app
from camp_tender.drivers.base import Sample
from camp_tender.gatekeeper import AuthorizedCommand
from camp_tender.models import CommandDenied, DenyReason, NodeDescriptor, Source
from camp_tender.state_store import StateStore
from fastapi import FastAPI

from tests.helpers.fakes import until
from tests.helpers.gate import Rig, request_for

TOKEN = "k7Qm2vXz9LrT4wBn8sYc1dFg"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SNAPSHOT = "/api/v1/snapshot"
TICKETS, COMMANDS = "/api/v1/command-tickets", "/api/v1/commands"


class RecordingDriver:
    """Redeems like the real driver, and records what it would have sent."""

    def __init__(self, rig: Rig) -> None:
        self.gate = rig.gate
        self.can_transmit = True
        self.sent: list[NodeDescriptor] = []
        self.calls = 0
        self.error: Exception | None = None

    async def execute(self, command: AuthorizedCommand) -> None:
        self.calls += 1
        node = self.gate.redeem(command)
        if self.error is not None:
            raise self.error
        self.sent.append(node)


@pytest.fixture
def rig() -> Rig:
    return Rig()


@pytest.fixture
def driver(rig: Rig) -> RecordingDriver:
    return RecordingDriver(rig)


@pytest.fixture
def store(rig: Rig) -> StateStore:
    store = StateStore(clock=rig.clock)
    store.register("light.test", primary=Source.IDS_CAN)
    store.register("power.l1_watts", primary=Source.WATCHDOG)
    return store


@pytest.fixture
def app(rig: Rig, driver: RecordingDriver, store: StateStore) -> FastAPI:
    return create_app(
        store=store, gatekeeper=rig.gate, command_driver=driver, token=TOKEN, clock=rig.clock
    )


def client_for(app: FastAPI, **headers: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://gateway", headers=headers)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(app, **AUTH) as client:
        yield client


async def body(client: httpx.AsyncClient, **changes: Any) -> dict[str, Any]:
    response = await client.post(TICKETS)
    assert response.status_code in (200, 201)
    ticket = response.json()
    ticket.pop("expires_in_ms")
    command = {"request_id": str(uuid4()), "logical_device_id": "light.test", "action": "turn_on"}
    return ticket | command | changes


# --- authentication ---

# Everything that answers without a token, spelled out: a new open path must be added here too.
WEB = [
    "/",
    "/style.css",
    "/icon.svg",
    "/app.mjs",
    "/catalog.mjs",
    "/clock.mjs",
    "/commands.mjs",
    "/devices.mjs",
    "/dom.mjs",
    "/exceptions.mjs",
    "/format.mjs",
    "/limits.mjs",
    "/link.mjs",
    "/pairing.mjs",
    "/protocol.mjs",
    "/readings.mjs",
    "/token.mjs",
    "/view.mjs",
]
# Pairing wants a code instead of a token: tests/integration/test_pairing.py.
OPEN = {("GET", "/healthz"), ("POST", "/api/v1/pair")} | {
    (method, path) for path in WEB for method in ("GET", "HEAD")
}


async def test_every_route_needs_the_token(app: FastAPI, driver: RecordingDriver) -> None:
    routes = [
        (method, route.path)
        for route in app.routes
        for method in getattr(route, "methods", None) or ()
        if (method, route.path) not in OPEN
    ]
    assert {("GET", SNAPSHOT), ("POST", TICKETS), ("POST", COMMANDS)} <= set(routes)
    routes += [("GET", "/docs"), ("GET", "/openapi.json"), ("GET", "/no/such/path")]
    routes += [("POST", path) for path in WEB]
    wrong = [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer "},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Bearer {TOKEN[:-1]}"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": TOKEN},
        {"X-Api-Key": TOKEN},
    ]
    async with client_for(app) as anonymous:
        for method, path in routes:
            for headers in wrong:
                response = await anonymous.request(method, path, headers=headers)
                assert response.status_code == 401, (method, path, headers)
                assert TOKEN not in response.text
            for query in ("token", "access_token"):
                response = await anonymous.request(method, path, params={query: TOKEN})
                assert response.status_code == 401, "a token in the URL must not work"
    assert driver.calls == 0


async def test_only_the_exact_health_path_is_open(app: FastAPI) -> None:
    async def reached() -> dict[str, bool]:
        return {"reached": True}

    paths = ["/healthz/", "/healthz/more", "/healthz2", "/healthz.json", "/Healthz", "//healthz"]
    for path in paths:
        app.add_api_route(path, reached)  # as if someone added a route there later
    async with client_for(app) as anonymous:
        assert (await anonymous.get("/healthz")).status_code == 200
        for path in [*paths, "/healthz%2Fmore", "/healthz;x", "/healthz%00"]:
            assert (await anonymous.get(f"http://gateway{path}")).status_code == 401, path


async def test_token_is_never_logged(
    app: FastAPI,
    client: httpx.AsyncClient,
    driver: RecordingDriver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    command = await body(client)
    await client.post(COMMANDS, json=command)
    await client.post(COMMANDS, json=command)
    await client.post(COMMANDS, content=b"{not json")
    driver.error = RuntimeError("driver fell over")
    await client.post(COMMANDS, json=await body(client))
    async with client_for(app) as anonymous:
        await anonymous.get(SNAPSHOT, headers={"Authorization": f"Bearer {TOKEN}x"})
    assert any(r.name.startswith("camp_tender") for r in caplog.records), "proves nothing"
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("token", ["", " ", "short", "changeme-changeme-changeme"])
def test_app_refuses_an_unusable_token(rig: Rig, store: StateStore, token: str) -> None:
    with pytest.raises(ValueError, match="token"):
        create_app(store=store, gatekeeper=rig.gate, command_driver=None, token=token)


# --- health and inhibit status ---


async def test_healthz_is_open_and_shows_only_a_word(app: FastAPI, rig: Rig) -> None:
    async with client_for(app) as anonymous:
        response = await anonymous.get("/healthz")
        assert (response.status_code, response.json()) == (200, {"status": "ok"})
        # Losing the link is routine and heals itself. A latched fault needs a person.
        rig.gate.link_down("unplugged")
        assert (await anonymous.get("/healthz")).json() == {"status": "ok"}
        rig.gate.inhibit("bus-off")
        rig.gate.link_up()
        response = await anonymous.get("/healthz")
        # Still 200: a restart loop would clear the latch and hide the fault.
        assert (response.status_code, response.json()) == (200, {"status": "degraded"})
        rig.gate.reset_fault()
        assert (await anonymous.get("/healthz")).json() == {"status": "ok"}


async def test_snapshot_says_whether_commands_are_inhibited(
    client: httpx.AsyncClient, rig: Rig
) -> None:
    async def status() -> tuple[bool, str | None]:
        snapshot = (await client.get(SNAPSHOT)).json()
        return snapshot["commands_inhibited"], snapshot["inhibit_reason"]

    assert await status() == (False, None)
    rig.gate.inhibit("bus-off")
    inhibited, reason = await status()
    assert inhibited is True
    assert "bus-off" in str(reason)


# --- state ---


async def test_snapshot_shows_absence_as_null_with_a_quality(
    client: httpx.AsyncClient, store: StateStore, rig: Rig
) -> None:
    store.apply(
        Sample(
            logical_device_id="light.test",
            value=True,
            source=Source.IDS_CAN,
            rx_monotonic=rig.clock.now,
        )
    )
    snapshot = (await client.get(SNAPSHOT)).json()
    records = {record["logical_device_id"]: record for record in snapshot["records"]}
    assert snapshot["boot_id"] == store.boot_id
    assert snapshot["revision"] == store.state_revision
    missing, light = records["power.l1_watts"], records["light.test"]
    assert (missing["value"], missing["quality"]) == (None, "unavailable")
    assert (light["value"], light["quality"]) == (True, "valid")
    assert not [key for key in light if "monotonic" in key], "meaningless on another host"


# --- commands ---


async def test_an_allowed_command_is_transmitted_once(
    client: httpx.AsyncClient, driver: RecordingDriver
) -> None:
    command = await body(client)
    assert (await client.post(COMMANDS, json=command)).status_code in (200, 202)
    assert [node.address for node in driver.sent] == [0x40]
    again = await client.post(COMMANDS, json=command)
    assert again.status_code == 409
    assert len(driver.sent) == 1


@pytest.mark.parametrize("present", [True, False])
async def test_no_transmit_path_is_503_and_nothing_is_queued(
    rig: Rig, driver: RecordingDriver, store: StateStore, present: bool
) -> None:
    """The M0 release: there is no driver that can transmit."""
    driver.can_transmit = False
    app = create_app(
        store=store,
        gatekeeper=rig.gate,
        command_driver=driver if present else None,
        token=TOKEN,
        clock=rig.clock,
    )
    async with client_for(app, **AUTH) as client:
        command = await body(client)
        before = store.state_revision
        assert (await client.post(COMMANDS, json=command)).status_code == 503
        driver.can_transmit = True
        await client.get(SNAPSHOT)
    assert driver.calls == 0, "it must not run later, once a driver is able to"
    assert store.state_revision == before, "no pending state may be shown for it"


async def test_denials_carry_a_reason_and_never_reach_the_driver(
    client: httpx.AsyncClient, driver: RecordingDriver
) -> None:
    cases: list[tuple[dict[str, Any], int, DenyReason]] = [
        ({"logical_device_id": "slide.main"}, 403, DenyReason.NOT_ALLOWLISTED),
        ({"action": "set_brightness", "brightness": 50}, 403, DenyReason.ACTION_NOT_ALLOWED),
        ({"ticket": "guess"}, 409, DenyReason.BAD_TICKET),
        ({"boot_nonce": "previous-boot"}, 409, DenyReason.BAD_NONCE),
        ({"connection_epoch": 999}, 409, DenyReason.STALE_CONNECTION_EPOCH),
    ]
    for changes, status, reason in cases:
        response = await client.post(COMMANDS, json=await body(client, **changes))
        assert (response.status_code, response.json()["reason"]) == (status, reason.value)
    assert driver.calls == 0


async def test_rate_limit_is_429(client: httpx.AsyncClient, driver: RecordingDriver) -> None:
    statuses = [
        (await client.post(COMMANDS, json=await body(client))).status_code for _ in range(6)
    ]
    assert statuses[-1] == 429
    assert len(driver.sent) == 5


async def test_expired_ticket_is_409(
    client: httpx.AsyncClient, driver: RecordingDriver, rig: Rig
) -> None:
    command = await body(client)
    rig.clock.advance(2.0)
    response = await client.post(COMMANDS, json=command)
    assert (response.status_code, response.json()["reason"]) == (409, "expired")
    assert driver.calls == 0


async def test_inhibited_gate_issues_no_ticket(client: httpx.AsyncClient, rig: Rig) -> None:
    rig.gate.inhibit("bus-off")
    response = await client.post(TICKETS)
    assert (response.status_code, response.json()["reason"]) == (409, "inhibited")


@pytest.mark.parametrize(
    "change",
    [
        {"address": 64},
        {"raw": "00"},
        {"action": "extend"},
        {"action": "set_brightness"},
        {"brightness": 50},
        {"action": "set_brightness", "brightness": 0},
        {"action": "set_brightness", "brightness": 101},
        {"request_id": "not-a-uuid"},
        {"connection_epoch": -1},
    ],
    ids=str,
)
async def test_malformed_commands_are_422(
    client: httpx.AsyncClient, driver: RecordingDriver, change: dict[str, Any]
) -> None:
    response = await client.post(COMMANDS, json=await body(client, **change))
    assert response.status_code == 422
    assert driver.calls == 0


async def test_failed_driver_reports_unknown_outcome_and_does_not_retry(
    client: httpx.AsyncClient, driver: RecordingDriver, store: StateStore
) -> None:
    driver.error = OSError("bus fell over")
    response = await client.post(COMMANDS, json=await body(client))
    assert 500 <= response.status_code < 600
    assert driver.calls == 1
    record = store.get("light.test")
    assert record is not None
    assert record.pending_command_id is None


async def test_accepted_is_not_reported_as_done(
    client: httpx.AsyncClient, store: StateStore
) -> None:
    """A light is on when the coach says so, not when we asked."""
    await client.post(COMMANDS, json=await body(client))
    record = store.get("light.test")
    assert record is not None
    assert record.value is None


async def test_oversized_body_is_refused(client: httpx.AsyncClient) -> None:
    response = await client.post(COMMANDS, content=b"x" * 1_000_000)
    assert response.status_code == 413


# --- a request that ends before its command does ---


class ThreadedDriver:
    """Redeems on one worker thread, like the CAN driver, so a started job cannot be cancelled.

    ``hold`` names the point where the job waits until ``release`` is set: before or after
    redeem. ``occupy`` keeps the worker on another job first, so the command only queues.
    """

    def __init__(self, rig: Rig, hold: str | None = None) -> None:
        self.gate = rig.gate
        self.can_transmit = True
        self.hold = hold
        self.reached = threading.Event()
        self.release = threading.Event()
        self.submitted = asyncio.Event()
        self.revokes: list[bool] = []  # what each call to the gatekeeper's revoke returned
        self.sent: list[NodeDescriptor] = []
        self.refused: list[DenyReason] = []
        self.worker = ThreadPoolExecutor(1)

    def occupy(self) -> None:
        """Give the worker another job, which ends when ``release`` is set."""
        self.worker.submit(self._wait)

    async def execute(self, command: AuthorizedCommand) -> None:
        job = asyncio.get_running_loop().run_in_executor(self.worker, self._transmit, command)
        self.submitted.set()  # run_in_executor has queued the job by now
        await job

    def _wait(self) -> None:
        self.reached.set()
        assert self.release.wait(10), "the test never released the worker"

    def _transmit(self, command: AuthorizedCommand) -> None:
        if self.hold == "before_redeem":
            self._wait()
        try:
            node = self.gate.redeem(command)
        except CommandDenied as exc:
            self.refused.append(exc.reason)
            raise
        if self.hold == "after_redeem":
            self._wait()
        self.sent.append(node)


async def post_then_leave(app: FastAPI, command: dict[str, Any], leave: asyncio.Event) -> Any:
    """POST a command over raw ASGI. The client disconnects when ``leave`` is set."""
    payload = json.dumps(command).encode()
    delivered = False
    started: list[int] = []
    chunks: list[bytes] = []

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await leave.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            started.append(message["status"])
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": COMMANDS,
        "raw_path": COMMANDS.encode(),
        "query_string": b"",
        "root_path": "",
        "server": ("gateway", 80),
        "client": ("client", 1),
        "headers": [
            (b"authorization", AUTH["Authorization"].encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
        ],
    }
    await app(scope, receive, send)  # type: ignore[arg-type]
    return started[0], json.loads(b"".join(chunks))


def command_for(rig: Rig) -> dict[str, Any]:
    return request_for(rig.gate).model_dump(mode="json")


async def reached(driver: ThreadedDriver) -> None:
    await until(driver.reached.is_set)


async def finished(driver: ThreadedDriver) -> None:
    await until(lambda: bool(driver.sent or driver.refused))


def start(
    rig: Rig, store: StateStore, driver: ThreadedDriver, leave: asyncio.Event | None = None
) -> asyncio.Task[Any]:
    app = threaded_app(rig, store, driver)
    return asyncio.create_task(post_then_leave(app, command_for(rig), leave or asyncio.Event()))


def threaded_app(rig: Rig, store: StateStore, driver: ThreadedDriver) -> FastAPI:
    return create_app(
        store=store, gatekeeper=rig.gate, command_driver=driver, token=TOKEN, clock=rig.clock
    )


@pytest.fixture
def threaded(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., ThreadedDriver]]:
    """Makes drivers whose held job is released as soon as the API revokes the command.

    So each test shows what the revoke itself does, with no race against a timer.
    """
    made: list[ThreadedDriver] = []
    revoke = rig.gate.revoke
    release_on_revoke = True

    def revoke_then_release(command: AuthorizedCommand) -> bool:
        taken_back = revoke(command)
        for driver in made:
            driver.revokes.append(taken_back)
            if release_on_revoke:
                driver.release.set()
        return taken_back

    monkeypatch.setattr(rig.gate, "revoke", revoke_then_release)

    def make(hold: str | None = None, *, release: bool = True) -> ThreadedDriver:
        nonlocal release_on_revoke
        release_on_revoke = release
        made.append(ThreadedDriver(rig, hold))
        return made[-1]

    yield make
    for driver in made:
        driver.release.set()
        driver.worker.shutdown(wait=True)


def nothing_pending(store: StateStore) -> bool:
    record = store.get("light.test")
    assert record is not None
    return record.pending_command_id is None


async def test_a_command_not_yet_redeemed_when_the_client_leaves_is_never_sent(
    rig: Rig, store: StateStore, threaded: Callable[..., ThreadedDriver]
) -> None:
    driver = threaded("before_redeem")
    leave = asyncio.Event()
    request = start(rig, store, driver, leave)
    await reached(driver)
    leave.set()
    status, answer = await request
    assert (status, answer["reason"]) == (499, "client_disconnected")
    assert answer["detail"] == "nothing was sent"
    assert driver.sent == []
    assert driver.refused == [DenyReason.NOT_AUTHORIZED]
    assert nothing_pending(store)


async def test_a_command_only_queued_when_the_client_leaves_is_never_sent(
    rig: Rig, store: StateStore, threaded: Callable[..., ThreadedDriver]
) -> None:
    driver = threaded()
    driver.occupy()
    await reached(driver)
    leave = asyncio.Event()
    request = start(rig, store, driver, leave)
    await driver.submitted.wait()
    leave.set()
    status, _ = await request
    assert status == 499
    assert driver.sent == []
    assert driver.refused == [DenyReason.NOT_AUTHORIZED]


async def test_a_command_redeemed_before_the_client_leaves_is_reported_as_sent(
    rig: Rig,
    store: StateStore,
    threaded: Callable[..., ThreadedDriver],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Revoking cannot recall a frame. The answer, and the log, must then say it went."""
    driver = threaded("after_redeem")
    leave = asyncio.Event()
    request = start(rig, store, driver, leave)
    await reached(driver)
    leave.set()
    with caplog.at_level(logging.WARNING, logger="camp_tender.api"):
        status, answer = await request
    assert (status, answer["status"]) == (202, "transmitted")
    assert len(driver.sent) == 1
    assert "redeemed before its request ended (client_disconnected)" in caplog.text


async def test_a_command_not_yet_redeemed_at_the_timeout_is_never_sent(
    rig: Rig,
    store: StateStore,
    threaded: Callable[..., ThreadedDriver],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The clock is frozen, so the ticket has not expired: only revoking stops the frame."""
    monkeypatch.setattr(api, "COMMAND_TIMEOUT_S", 0.05)
    driver = threaded("before_redeem")
    status, answer = await start(rig, store, driver)
    assert (status, answer["reason"], answer["detail"]) == (504, "timeout", "nothing was sent")
    assert driver.sent == []
    assert driver.refused == [DenyReason.NOT_AUTHORIZED]


async def test_a_transmit_job_that_never_finishes_latches_a_fault(
    rig: Rig,
    store: StateStore,
    threaded: Callable[..., ThreadedDriver],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api, "COMMAND_TIMEOUT_S", 0.05)
    monkeypatch.setattr(api, "SETTLE_TIMEOUT_S", 0.05)
    driver = threaded("after_redeem", release=False)
    status, answer = await start(rig, store, driver)
    assert (status, answer["reason"]) == (504, "outcome_unknown")
    assert "outcome is unknown" in answer["detail"]
    assert rig.gate.fault_latched


async def test_a_cancelled_request_revokes_a_command_not_yet_redeemed(
    rig: Rig, store: StateStore, threaded: Callable[..., ThreadedDriver]
) -> None:
    """A server shutting down cancels the handler: only the revoke in its finally is left."""
    driver = threaded("before_redeem")
    request = start(rig, store, driver)
    await reached(driver)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    await finished(driver)
    assert driver.sent == []
    assert driver.refused == [DenyReason.NOT_AUTHORIZED]
    assert nothing_pending(store)


async def test_a_cancelled_request_logs_a_command_it_can_no_longer_stop(
    rig: Rig,
    store: StateStore,
    threaded: Callable[..., ThreadedDriver],
    caplog: pytest.LogCaptureFixture,
) -> None:
    driver = threaded("after_redeem")
    request = start(rig, store, driver)
    await reached(driver)
    with caplog.at_level(logging.WARNING, logger="camp_tender.api"):
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    await finished(driver)
    assert len(driver.sent) == 1
    assert "could not be revoked and may still be sent after its request ended" in caplog.text


async def test_a_request_cancelled_while_it_settles_does_not_claim_the_command_went(
    rig: Rig,
    store: StateStore,
    threaded: Callable[..., ThreadedDriver],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Revoked once already, the second revoke finds nothing. That is not a redeem."""
    driver = threaded("before_redeem", release=False)
    leave = asyncio.Event()
    request = start(rig, store, driver, leave)
    await reached(driver)
    with caplog.at_level(logging.WARNING, logger="camp_tender.api"):
        leave.set()
        await until(lambda: driver.revokes == [True])  # now waiting in _settle
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    driver.release.set()
    await finished(driver)
    assert driver.sent == []
    assert driver.refused == [DenyReason.NOT_AUTHORIZED]
    assert "may still be sent" not in caplog.text
