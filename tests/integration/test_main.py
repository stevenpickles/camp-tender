"""The assembled process, over a real loopback socket."""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from camp_tender import main
from camp_tender.config import Settings
from camp_tender.drivers.ids_can import LinkModeError

from tests.helpers.fakes import FakeBus, until

TOKEN = "k7Qm2vXz9LrT4wBn8sYc1dFg"


def settings(tmp_path: Path) -> Settings:
    return Settings.from_env(
        {
            "CAMP_TENDER_API_TOKEN": TOKEN,
            "CAMP_TENDER_CAN_ENABLED": "true",
            "CAMP_TENDER_CAN_LOCK_PATH": str(tmp_path / "can0.lock"),
        }
    )


@asynccontextmanager
async def running(gateway: main.Gateway) -> AsyncIterator[httpx.AsyncClient]:
    stop = asyncio.Event()
    with socket.create_server(("127.0.0.1", 0)) as sock:
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        task = asyncio.create_task(gateway.run(sock, stop))
        try:
            async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
                yield client
        finally:
            stop.set()
            await asyncio.wait_for(task, 20)


async def test_m0_gateway_listens_and_cannot_transmit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = FakeBus()
    opened: list[object] = []

    def open_bus(interface: str, *, listen_only: bool) -> FakeBus:
        opened.append((interface, listen_only))
        return bus

    monkeypatch.setattr(main, "SocketCanBus", open_bus)
    gateway = main.Gateway(settings(tmp_path), ())
    async with running(gateway) as client:
        await until(lambda: not gateway.gatekeeper.inhibited)
        assert (await client.get("/healthz")).json() == {"status": "ok"}
        assert (await client.get("/api/v1/snapshot")).status_code == 401
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        ticket = (await client.post("/api/v1/command-tickets")).json()
        ticket.pop("expires_in_ms")
        command = {
            "request_id": str(uuid4()),
            "logical_device_id": "light.test",
            "action": "turn_on",
        }
        response = await client.post("/api/v1/commands", json=ticket | command)
        assert response.status_code == 503
    assert opened == [("can0", True)]
    assert "send" not in bus.log
    assert bus.log[-1] == "shutdown"
    assert gateway.gatekeeper.inhibited


async def test_permanent_can_failure_is_degraded_but_still_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = []

    def refuse(interface: str, *, listen_only: bool) -> FakeBus:
        attempts.append(interface)
        raise LinkModeError("can0: listen-only is off but must be on")

    monkeypatch.setattr(main, "SocketCanBus", refuse)
    gateway = main.Gateway(settings(tmp_path), ())
    async with running(gateway) as client:
        await until(lambda: gateway.gatekeeper.fault_latched)
        response = await client.get("/healthz")
        assert (response.status_code, response.json()) == (200, {"status": "degraded"})
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        snapshot = (await client.get("/api/v1/snapshot")).json()
        assert snapshot["commands_inhibited"] is True
        assert "listen-only is off" in snapshot["inhibit_reason"]
        assert (await client.post("/api/v1/command-tickets")).status_code == 409
    assert attempts == ["can0"], "a wrong mode is never retried"


class StubCan:
    """A CAN driver whose link is up and which itself never touches the gatekeeper."""

    def __init__(self, gateway: main.Gateway) -> None:
        self.gate = gateway.gatekeeper
        self.end: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.latched_when_cancelled: bool | None = None

    async def run(self) -> None:
        self.gate.link_up()
        try:
            await self.end
        except asyncio.CancelledError:
            self.latched_when_cancelled = self.gate.fault_latched
            raise


@pytest.fixture
async def stubbed(tmp_path: Path) -> tuple[main.Gateway, StubCan]:
    gateway = main.Gateway(settings(tmp_path), ())
    stub = StubCan(gateway)
    gateway.can = stub  # type: ignore[assignment]
    return gateway, stub


async def test_shutdown_inhibits_before_it_stops_the_can_driver(
    stubbed: tuple[main.Gateway, StubCan],
) -> None:
    gateway, stub = stubbed
    async with running(gateway):
        await until(lambda: not gateway.gatekeeper.inhibited)
    assert stub.latched_when_cancelled is True
    assert gateway.gatekeeper.inhibit_reason is not None
    assert "shutting down" in gateway.gatekeeper.inhibit_reason


@pytest.mark.parametrize("error", [None, RuntimeError("bug")], ids=["returns", "raises"])
async def test_commands_stop_when_the_can_task_ends(
    stubbed: tuple[main.Gateway, StubCan], error: Exception | None
) -> None:
    gateway, stub = stubbed
    async with running(gateway) as client:
        await until(lambda: not gateway.gatekeeper.inhibited)
        if error is None:
            stub.end.set_result(None)
        else:
            stub.end.set_exception(error)
        await until(lambda: gateway.gatekeeper.fault_latched)
        assert (await client.get("/healthz")).json() == {"status": "degraded"}
        gateway.gatekeeper.link_up()
        assert gateway.gatekeeper.inhibited, "nothing automatic may clear it"


@pytest.mark.parametrize("token", [None, "", "changeme-changeme-changeme"])
def test_process_refuses_to_start_without_a_real_token(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, token: str | None
) -> None:
    monkeypatch.delenv("CAMP_TENDER_API_TOKEN", raising=False)
    monkeypatch.delenv("CAMP_TENDER_API_TOKEN_FILE", raising=False)
    if token is not None:
        monkeypatch.setenv("CAMP_TENDER_API_TOKEN", token)
    monkeypatch.setattr(main, "Gateway", lambda *_: pytest.fail("started"))
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as stopped:
        main.run()
    assert stopped.value.code == 1
    assert "cannot start" in caplog.text
    if token:
        assert token not in caplog.text
