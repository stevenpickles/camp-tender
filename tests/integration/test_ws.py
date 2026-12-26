"""The WebSocket feed: authentication, no lost or repeated updates, slow clients.

The app is driven over raw ASGI in one event loop, so a test can change the store at the
exact moment between two messages.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Callable, Sequence
from contextlib import suppress
from typing import Any

import pytest
from camp_tender.api import create_app
from camp_tender.drivers.base import Sample
from camp_tender.gatekeeper import Gatekeeper
from camp_tender.models import Source
from camp_tender.state_store import StateStore
from fastapi import FastAPI

from tests.helpers.fakes import FakeClock, until
from tests.helpers.gate import Rig

TOKEN = "k7Qm2vXz9LrT4wBn8sYc1dFg"
FIELDS = ("a", "b", "c")


class WsClient:
    """One WebSocket connection, as the server sees it."""

    def __init__(self, app: FastAPI, *, header: str | None = None, query: bytes = b"") -> None:
        headers = [] if header is None else [(b"authorization", header.encode())]
        self.scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": "/api/v1/ws",
            "raw_path": b"/api/v1/ws",
            "query_string": query,
            "headers": headers,
            "client": ("test", 1),
            "server": ("gateway", 80),
            "subprotocols": [],
        }
        self.app = app
        self.inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.inbox.put_nowait({"type": "websocket.connect"})
        self.messages: list[dict[str, Any]] = []
        self.accepted = False
        self.closed: int | None = None
        self.on_message: Callable[[dict[str, Any]], None] = lambda message: None
        self.may_send = asyncio.Event()
        self.may_send.set()

    async def __aenter__(self) -> WsClient:
        self.task = asyncio.create_task(self.app(self.scope, self.inbox.get, self._send))
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.may_send.set()
        self.inbox.put_nowait({"type": "websocket.disconnect", "code": 1001})
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(self.task, 5)

    async def _send(self, event: Any) -> None:
        if event["type"] == "websocket.accept":
            self.accepted = True
        elif event["type"] == "websocket.close":
            self.closed = event.get("code", 1000)
        else:
            await self.may_send.wait()
            message = json.loads(event["text"])
            self.messages.append(message)
            self.on_message(message)

    def say(self, message: object) -> None:
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(message)})

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [message for message in self.messages if message["type"] == kind]


@pytest.fixture
def store(clock: FakeClock) -> StateStore:
    store = StateStore(clock=clock)
    for name in FIELDS:
        store.register(name, primary=Source.WATCHDOG)
    return store


@pytest.fixture
def gate() -> Gatekeeper:
    return Rig().gate


@pytest.fixture
def make_app(store: StateStore, gate: Gatekeeper) -> Callable[..., FastAPI]:
    def make(**options: Any) -> FastAPI:
        return create_app(store=store, gatekeeper=gate, command_driver=None, token=TOKEN, **options)

    return make


@pytest.fixture
def app(make_app: Callable[..., FastAPI]) -> FastAPI:
    return make_app()


def change(store: StateStore, clock: FakeClock, name: str, value: float) -> None:
    store.apply(
        Sample(logical_device_id=name, value=value, source=Source.WATCHDOG, rx_monotonic=clock.now)
    )


def replay(messages: Sequence[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    """Follow the protocol exactly as a client must, failing on a gap or a repeat."""
    boot_id = messages[0]["boot_id"]
    assert [m["type"] for m in messages[:2]] == ["hello", "snapshot"]
    revision, state, resyncing = -1, {}, False
    for message in messages[1:]:
        match message["type"]:
            case "snapshot":
                assert message["boot_id"] == boot_id
                assert revision == -1 or resyncing, "a snapshot nobody was told to expect"
                assert message["revision"] >= revision
                state = {r["logical_device_id"]: r for r in message["records"]}
                revision, resyncing = message["revision"], False
            case "delta":
                assert not resyncing, "deltas are useless until the new snapshot"
                assert message["prev_revision"] == revision, "gap or repeat"
                assert message["revision"] > revision
                state |= {r["logical_device_id"]: r for r in message["records"]}
                revision = message["revision"]
            case "resync":
                assert message["reason"]
                resyncing = True
            case "heartbeat":
                assert message["revision"] == revision
            case other:
                raise AssertionError(f"unknown message {other}")
    return revision, state


async def caught_up(client: WsClient, store: StateStore) -> None:
    """Wait for the last delta, then require what the client holds to equal the store."""
    await until(
        lambda: len(client.messages) > 1 and replay(client.messages)[0] == store.state_revision
    )
    _, state = replay(client.messages)
    snapshot = store.snapshot().model_dump(mode="json")
    assert snapshot["revision"] == store.state_revision
    # The wire leaves out the monotonic times, which only mean something on the gateway, and
    # adds the age of each value as of its message.
    for record in state.values():
        assert (record.pop("age_ms") is None) is (record["value"] is None)
    assert state == {
        record["logical_device_id"]: {k: v for k, v in record.items() if "monotonic" not in k}
        for record in snapshot["records"]
    }


# --- authentication ---


async def test_header_auth(app: FastAPI) -> None:
    async with WsClient(app, header=f"Bearer {TOKEN}") as client:
        await until(lambda: client.of("snapshot"))
    assert client.messages[0]["type"] == "hello"


async def test_first_message_auth(app: FastAPI) -> None:
    async with WsClient(app) as client:
        await until(lambda: client.accepted)
        assert client.messages == [], "nothing before the token"
        client.say({"type": "auth", "token": TOKEN})
        await until(lambda: client.of("snapshot"))


@pytest.mark.parametrize("header", ["Bearer wrong", "Bearer ", TOKEN, f"Basic {TOKEN}", ""])
async def test_wrong_header_gets_nothing(app: FastAPI, header: str) -> None:
    async with WsClient(app, header=header) as client:
        await until(lambda: client.closed is not None)
        assert client.messages == []


@pytest.mark.parametrize(
    "first",
    [
        {"type": "auth", "token": "wrong"},
        {"type": "auth"},
        {"type": "auth", "token": None},
        {"type": "auth", "token": [TOKEN]},
        {"type": "hello", "token": TOKEN},
        [TOKEN],
        TOKEN,
        {"type": "auth", "token": "x" * 100_000},
    ],
    ids=["wrong", "none", "null", "list", "type", "array", "bare", "huge"],
)
async def test_wrong_first_message_gets_nothing(app: FastAPI, first: object) -> None:
    async with WsClient(app) as client:
        client.say(first)
        await until(lambda: client.closed is not None)
        assert client.messages == []


async def test_token_in_the_url_does_not_count(make_app: Callable[..., FastAPI]) -> None:
    app = make_app(auth_timeout_s=0.01)
    async with WsClient(app, query=f"token={TOKEN}".encode()) as client:
        await until(lambda: client.closed is not None)
        assert client.messages == []


async def test_commands_are_not_accepted_here(app: FastAPI) -> None:
    async with WsClient(app, header=f"Bearer {TOKEN}") as client:
        await until(lambda: client.of("snapshot"))
        client.say({"type": "command", "action": "turn_on", "logical_device_id": "a"})
        await until(lambda: client.closed is not None)


# --- the feed ---


async def test_changes_between_every_two_messages_are_neither_lost_nor_repeated(
    app: FastAPI, store: StateStore, clock: FakeClock
) -> None:
    """Mutates the store while each message is being sent, hello and snapshot included."""
    values = itertools.count()
    names = itertools.cycle(FIELDS)

    async with WsClient(app, header=f"Bearer {TOKEN}") as client:

        def interfere(message: dict[str, Any]) -> None:
            seen = len(client.messages)
            if seen > 200:
                return
            for _ in range(seen % 3 + (message["type"] != "delta")):
                change(store, clock, next(names), float(next(values)))
            if seen % 50 == 0:
                store.set_link(Source.WATCHDOG, False)
                store.set_link(Source.WATCHDOG, True)

        client.on_message = interfere
        await until(lambda: len(client.messages) > 200)
        await caught_up(client, store)
        assert len(client.of("delta")) > 100


async def test_changes_from_a_concurrent_task(
    app: FastAPI, store: StateStore, clock: FakeClock
) -> None:
    header = f"Bearer {TOKEN}"
    async with WsClient(app, header=header) as first, WsClient(app, header=header) as second:
        for step in range(500):
            change(store, clock, FIELDS[step % 3], float(step))
            if step % 7 == 0:
                await asyncio.sleep(0)
        for client in (first, second):
            await caught_up(client, store)


async def test_slow_client_is_told_to_resync(
    app: FastAPI, store: StateStore, clock: FakeClock
) -> None:
    async with WsClient(app, header=f"Bearer {TOKEN}") as client:
        await until(lambda: client.of("snapshot"))
        client.may_send.clear()
        for step in range(5000):
            change(store, clock, "a", float(step))
        client.may_send.set()
        await until(lambda: len(client.of("snapshot")) == 2)
        await caught_up(client, store)
        assert len(client.of("resync")) == 1
        assert len(client.of("delta")) < 5000


async def test_client_that_stops_reading_does_not_hold_up_the_others(
    app: FastAPI, store: StateStore, clock: FakeClock
) -> None:
    header = f"Bearer {TOKEN}"
    async with WsClient(app, header=header) as stuck, WsClient(app, header=header) as healthy:
        await until(lambda: stuck.of("snapshot") and healthy.of("snapshot"))
        stuck.may_send.clear()
        change(store, clock, "a", 1.0)
        await caught_up(healthy, store)
        assert not stuck.of("delta")


async def test_hello_and_heartbeat(make_app: Callable[..., FastAPI], app: FastAPI) -> None:
    async with WsClient(app, header=f"Bearer {TOKEN}") as client:
        await until(lambda: client.of("hello"))
        hello = client.of("hello")[0]
    assert hello["heartbeat_ms"] == 1000
    assert hello["stale_after_ms"] == 3000
    assert hello["disconnected_after_ms"] == 10_000

    async with WsClient(make_app(heartbeat_s=0.01), header=f"Bearer {TOKEN}") as fast:
        await until(lambda: len(fast.of("heartbeat")) >= 3)


async def test_ages_and_source_health_are_sent(
    app: FastAPI, store: StateStore, clock: FakeClock
) -> None:
    store.set_link(Source.WATCHDOG, True)
    change(store, clock, "a", 1.0)
    clock.advance(2.5)
    async with WsClient(app, header=f"Bearer {TOKEN}") as client:
        await until(lambda: client.of("snapshot"))
        shown = client.of("snapshot")[0]
        ages = {r["logical_device_id"]: r["age_ms"] for r in shown["records"]}
        assert ages == {"a": 2500, "b": None, "c": None}
        assert shown["sources"] == {"watchdog": {"connected": True, "quality": "valid"}}
        change(store, clock, "b", 2.0)
        await until(lambda: client.of("delta"))
        assert client.of("delta")[-1]["records"][0]["age_ms"] == 0


async def test_controls_are_in_hello_snapshot_and_heartbeat(
    make_app: Callable[..., FastAPI],
) -> None:
    async with WsClient(make_app(heartbeat_s=0.01), header=f"Bearer {TOKEN}") as client:
        await until(lambda: client.of("heartbeat"))
        actions = ["turn_on", "turn_off", "set_brightness"]
        for kind in ("hello", "snapshot", "heartbeat"):
            message = client.of(kind)[0]
            assert message["controls"] == {"light.test": {"actions": actions}}
            assert message["commands_available"] is False, "no driver here can transmit"


async def test_source_health_is_in_the_heartbeat(
    make_app: Callable[..., FastAPI], store: StateStore
) -> None:
    async with WsClient(make_app(heartbeat_s=0.01), header=f"Bearer {TOKEN}") as client:
        await until(lambda: client.of("heartbeat"))
        store.set_link(Source.WATCHDOG, False)
        await until(
            lambda: (
                client.of("heartbeat")[-1]["sources"]
                == {"watchdog": {"connected": False, "quality": None}}
            )
        )


async def test_inhibit_status_is_in_hello_snapshot_and_heartbeat(
    make_app: Callable[..., FastAPI], gate: Gatekeeper
) -> None:
    """A fault causes no state delta, so the heartbeat is how an open client finds out."""
    app = make_app(heartbeat_s=0.01)

    def status(message: dict[str, Any]) -> tuple[bool, str | None]:
        return message["commands_inhibited"], message["inhibit_reason"]

    async with WsClient(app, header=f"Bearer {TOKEN}") as client:
        await until(lambda: client.of("heartbeat"))
        assert {status(m) for m in client.messages} == {(False, None)}
        gate.inhibit("bus-off")
        await until(lambda: client.messages[-1].get("commands_inhibited"))
        assert client.messages[-1]["type"] == "heartbeat"
        assert "bus-off" in client.messages[-1]["inhibit_reason"]

    async with WsClient(app, header=f"Bearer {TOKEN}") as later:
        await until(lambda: later.of("snapshot"))
        assert all(status(m)[0] and "bus-off" in str(status(m)[1]) for m in later.messages[:2])


async def test_disconnect_frees_the_subscription(app: FastAPI, store: StateStore) -> None:
    """More connections, one after another, than the server allows at once."""
    for _ in range(40):
        async with WsClient(app, header=f"Bearer {TOKEN}") as client:
            await until(lambda client=client: client.of("snapshot"))
    assert not store._subscriptions
