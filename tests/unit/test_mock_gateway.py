"""Switching the pretend lights, through the real gateway code, and nothing else."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from camp_tender import main
from camp_tender.config import Settings
from camp_tender.drivers import ids_can
from camp_tender.drivers.home_assistant import HA_FIELDS
from camp_tender.drivers.ids_can import CanState, LinkInfo, ListenOnlyError, TransmitBlockedError
from camp_tender.gatekeeper import AuthorizedCommand
from camp_tender.models import CommandAction, DeviceClass
from camp_tender.protocol.ids_can_codec import (
    CanFrame,
    UnverifiedEncoder,
    assert_transmittable,
)

from mock_coach import can_nodes, gateway
from mock_coach.__main__ import obey
from mock_coach.model import LIGHTS, Coach, Scenario
from tests.helpers import static_rules as rules
from tests.helpers.fakes import FakeBus, until
from tests.integration.test_main import TOKEN, running
from tests.integration.test_main import settings as real_settings

LIGHT = "light.galley"
LIGHT_ADDRESS = can_nodes.NODES["light_galley"].address
LIGHT_IDS = {f.logical_device_id for f in HA_FIELDS if f.logical_device_id.startswith("light.")}
SOURCE = Path(gateway.__file__).read_text(encoding="utf-8")


class Bench:
    """The mock's gateway and the pretend coach, joined by a bus that remembers."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bus = FakeBus()
        self.coach = Coach(speed=1.0, seed=1)
        monkeypatch.setattr(gateway, "SocketCanBus", self._open)
        monkeypatch.setattr(gateway, "require_virtual", lambda _: None)
        self.gateway = gateway.MockGateway(real_settings(tmp_path), ())
        assert self.gateway.can is not None
        self.gateway.can._settle_s = 0.0  # tested with a fake clock in test_ids_can_driver.py

    def _open(self, interface: str, *, listen_only: bool) -> FakeBus:
        assert listen_only is False
        return self.bus

    async def announce(self, scenario: Scenario = Scenario.NORMAL) -> None:
        frames = can_nodes.announcements(scenario)
        for can_id, data in frames:
            now = self.gateway.inventory._clock()
            self.bus.incoming.put(CanFrame(can_id, False, data, now))
        await until(lambda: len(self.gateway.inventory.nodes) == len(frames))

    def deliver(self) -> None:
        """The pretend coach hears what was sent."""
        while self.bus.sent:
            frame = self.bus.sent.pop(0)
            obey(self.coach, frame.arbitration_id, frame.is_extended, frame.data)


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    return Bench(tmp_path, monkeypatch)


@pytest.fixture
async def client(bench: Bench) -> AsyncIterator[httpx.AsyncClient]:
    async with running(bench.gateway) as opened:
        opened.headers["Authorization"] = f"Bearer {TOKEN}"
        await until(lambda: not bench.gateway.gatekeeper.inhibited)
        yield opened


async def send(client: httpx.AsyncClient, name: str, action: str) -> httpx.Response:
    ticket = (await client.post("/api/v1/command-tickets")).json()
    ticket.pop("expires_in_ms")
    body = {"request_id": str(uuid4()), "logical_device_id": name, "action": action}
    return await client.post("/api/v1/commands", json=ticket | body)


async def test_a_light_switches_on_and_off(bench: Bench, client: httpx.AsyncClient) -> None:
    await bench.announce()
    assert bench.coach.light("light_galley") is False
    for action, on in (("turn_on", True), ("turn_off", False)):
        response = await send(client, LIGHT, action)
        assert response.status_code == 202, response.text
        assert len(bench.bus.sent) == 1
        bench.deliver()
        assert bench.coach.light("light_galley") is on
        assert bench.coach.light("light_loft") is False


async def test_a_motor_at_the_lights_address_stops_the_command(
    bench: Bench, client: httpx.AsyncClient
) -> None:
    await bench.announce(Scenario.CAN_ADDRESS_SWAP)
    response = await send(client, "light.front_awning", "turn_on")
    assert (response.status_code, response.json()["reason"]) == (409, "node_ambiguous")
    assert bench.bus.sent == []


async def test_nothing_but_the_lights_can_be_named(bench: Bench, client: httpx.AsyncClient) -> None:
    await bench.announce()
    snapshot = (await client.get("/api/v1/snapshot")).json()
    assert snapshot["mock"] is True, "the screen must be able to say so"
    assert snapshot["commands_available"] is True
    both = {"actions": ["turn_on", "turn_off"]}
    assert snapshot["controls"] == dict.fromkeys(LIGHT_IDS, both)
    assert {entry.logical_device_id for entry in gateway.ALLOWLIST} == LIGHT_IDS
    # One of each kind, because more would meet the rate limit first.
    for name in ("motion.slide_1", "motion.front_awning", "onecontrol.generator.state",
                 "water.fresh_tank_heater"):  # fmt: skip
        response = await send(client, name, "turn_on")
        assert (response.status_code, response.json()["reason"]) == (403, "not_allowlisted")
    assert bench.bus.sent == []


def link(kind: str | None) -> LinkInfo:
    return LinkInfo(
        kind=kind,
        up=True,
        listen_only=False,
        bitrate=250_000,
        restart_ms=0,
        state=CanState.ACTIVE,
    )


@pytest.mark.parametrize("info", [link("can"), link(None), link("vxcan"), None])
def test_it_refuses_a_real_interface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, info: LinkInfo | None
) -> None:
    """The mock's own lock, with the gateway's taken away, as M5 may do one day."""

    def opened(interface: str, *, listen_only: bool) -> FakeBus:
        pytest.fail(f"opened {interface} for sending")

    monkeypatch.setattr(gateway, "SocketCanBus", opened)
    monkeypatch.setattr(can_nodes.require_virtual, "__defaults__", (lambda _: info,))
    made = gateway.MockGateway(real_settings(tmp_path), ())
    with pytest.raises(can_nodes.NotAMockBusError):
        made._open_bus()


def test_the_gateways_own_block_holds_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """The other lock, without the mock's."""

    class Opened:
        def __init__(self, channel: str) -> None: ...
        def shutdown(self) -> None: ...

    monkeypatch.setattr(ids_can, "read_link", lambda _: link("can"))
    monkeypatch.setattr("can.interfaces.socketcan.SocketcanBus", Opened)
    with pytest.raises(TransmitBlockedError):
        ids_can.SocketCanBus("can0", listen_only=False)


def test_the_mock_gateway_only_swaps_parts_in() -> None:
    assert rules.mock_gateway_problems(SOURCE) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("        require_virtual(interface)\n", "        self._raw().send(interface)\n"),
        (
            "    def _make_inventory(",
            "    def _on_sample(self) -> None: ...\n\n    def _make_inventory(",
        ),
        ("class MockGateway(", "class Driver(IdsCanDriver):\n    pass\n\n\nclass MockGateway("),
        ("return SocketCanBus(interface, listen_only=False)", "return can.Bus(interface)"),
        ("class MockGateway(", "def write(bus):\n    bus.put()\n\n\nclass MockGateway("),
        ("class MockGateway(", "IdsCanDriver._transmit = print\n\n\nclass MockGateway("),
        ("    def _make_inventory(", "    execute = None\n\n    def _make_inventory("),
    ],
)
def test_a_mock_gateway_with_its_own_path_is_detected(old: str, new: str) -> None:
    assert old in SOURCE, "the file changed: update this sample"
    assert rules.mock_gateway_problems(SOURCE.replace(old, new, 1))


def test_it_takes_no_allowlist_from_outside(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="its own allowlist"):
        gateway.MockGateway(real_settings(tmp_path), gateway.ALLOWLIST)


# --- the real gateway stays as it was ---


async def test_the_real_gateway_offers_a_listed_light_but_cannot_switch_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = FakeBus()
    modes = []

    def open_bus(interface: str, *, listen_only: bool) -> FakeBus:
        modes.append(listen_only)
        return bus

    monkeypatch.setattr(main, "SocketCanBus", open_bus)
    real = main.Gateway(real_settings(tmp_path), gateway.ALLOWLIST)
    assert real.can is not None
    assert isinstance(real.can._encoder, UnverifiedEncoder)
    assert real.can._listen_only is True
    async with running(real) as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        await until(lambda: not real.gatekeeper.inhibited)
        snapshot = (await client.get("/api/v1/snapshot")).json()
        assert set(snapshot["controls"]) == LIGHT_IDS
        assert snapshot["commands_available"] is False
        assert snapshot["mock"] is False
        assert (await send(client, LIGHT, "turn_on")).status_code == 503
        # Each layer by itself, so that one cannot hide the loss of another.
        with pytest.raises(ListenOnlyError):
            await real.can.execute(AuthorizedCommand.__new__(AuthorizedCommand))
    assert modes == [True]
    assert "send" not in bus.log


def test_the_real_program_builds_the_real_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[Callable[..., Any]] = []

    async def pretend_main(settings: Settings, allowlist: Any, build: Callable[..., Any]) -> None:
        built.append(build)

    monkeypatch.setenv("CAMP_TENDER_API_TOKEN", TOKEN)
    monkeypatch.setattr(main, "_main", pretend_main)
    main.run()
    main.run(gateway.MockGateway)
    assert built == [main.Gateway, gateway.MockGateway]


# --- the frames ---


@pytest.mark.parametrize("action", [CommandAction.TURN_ON, CommandAction.TURN_OFF])
@pytest.mark.parametrize("name", list(can_nodes.NODES))
def test_the_encoder_and_the_pretend_nodes_agree(action: CommandAction, name: str) -> None:
    """Every address, a motor's too: only the gatekeeper tells them apart, never the frame."""
    node = can_nodes.NODES[name]
    inventory = gateway.NodeInventory(device_classes=gateway.DEVICE_CLASSES)
    can_id, data = can_nodes.announcement(node)
    inventory.observe(CanFrame(can_id, False, data, inventory._clock()))
    frame = gateway.MockLightEncoder().encode(inventory.nodes[0], action, None)
    assert_transmittable(frame)
    heard = can_nodes.command_target(frame.arbitration_id, frame.is_extended, frame.data)
    assert heard == (name, action is CommandAction.TURN_ON)


def test_the_encoder_refuses_what_a_relay_cannot_do() -> None:
    node: Any = None
    with pytest.raises(ValueError, match="set_brightness"):
        gateway.MockLightEncoder().encode(node, CommandAction.SET_BRIGHTNESS, 50)


def test_only_the_mock_knows_the_light_type() -> None:
    can_id, data = can_nodes.announcement(can_nodes.NODES["light_galley"])
    seen = {}
    for name, classes in (("real", None), ("mock", gateway.DEVICE_CLASSES)):
        inventory = gateway.NodeInventory(device_classes=classes)
        inventory.observe(CanFrame(can_id, False, data, inventory._clock()))
        seen[name] = inventory.nodes[0].identity.device_class
    assert seen == {"real": DeviceClass.UNKNOWN, "mock": DeviceClass.LATCHING_RELAY}


@pytest.mark.parametrize(
    ("can_id", "extended", "data"),
    [
        (0x200 | LIGHT_ADDRESS, False, b""),
        (0x00020002 | LIGHT_ADDRESS << 8, True, b""),  # message data 2 would be REVERSE on a motor
        (0x00020001 | LIGHT_ADDRESS << 8, True, b"\x01"),
        (0x0002EE01, True, b""),
        (0x00000001 | LIGHT_ADDRESS << 8, True, b""),
    ],
)
def test_other_frames_switch_nothing(can_id: int, extended: bool, data: bytes) -> None:
    assert can_nodes.command_target(can_id, extended, data) is None


def test_a_good_frame_does_switch_that_light() -> None:
    """So that the frames above fail for what is wrong with them, and not for their address."""
    good = 0x00020001 | LIGHT_ADDRESS << 8
    assert can_nodes.command_target(good, True, b"") == ("light_galley", True)


def test_a_command_that_reaches_a_motor_is_shouted_about(
    caplog: pytest.LogCaptureFixture,
) -> None:
    slide = can_nodes.NODES["slide_1"].address
    with caplog.at_level(logging.ERROR):
        obey(Coach(), 0x00020001 | slide << 8, True, b"")
    assert "DANGER" in caplog.text


def test_a_motor_at_the_lights_address_is_shouted_about_too(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Else a gatekeeper that let this through would look like a light switching on."""
    coach = Coach()
    coach.scenario = Scenario.CAN_ADDRESS_SWAP
    address = can_nodes.NODES[can_nodes.SWAPPED_LIGHT].address
    with caplog.at_level(logging.ERROR):
        obey(coach, 0x00020001 | address << 8, True, b"")
    assert "DANGER" in caplog.text
    assert coach.light(can_nodes.SWAPPED_LIGHT) is False


# --- the lights themselves ---


def test_a_switched_light_stays_so_until_the_next_dusk() -> None:
    coach = Coach(speed=3600.0, seed=1)
    coach.switch("light_loft", True)
    assert [name for name in LIGHTS if coach.light(name)] == ["light_loft"]
    coach.step(8.0)  # 17:00
    assert coach.light("light_loft")
    coach.switch("light_galley", False)
    coach.step(1.5)  # 18:30
    assert all(coach.light(name) for name in LIGHTS)


def test_a_stuck_light_ignores_commands() -> None:
    coach = Coach()
    coach.scenario = Scenario.LIGHT_STUCK
    coach.switch("light_galley", True)
    assert coach.light("light_galley") is False


@pytest.mark.parametrize("name", ["slide_1", "front_awning"])
def test_only_lights_can_be_switched(name: str) -> None:
    assert name in can_nodes.NODES, "a real node, and one of them shares a light's name"
    with pytest.raises(ValueError, match=f"{name} is not a light"):
        Coach().switch(name, True)
