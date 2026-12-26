"""The real SocketCAN path on vcan0: real sockets, real netlink, real lock, no hardware.

vcan has no controller, so this cannot show listen-only at the electrical level, ACKs or
bus-off. Those are bench tests (docs/M1_bench_qualification.md).
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import can
import pytest
from camp_tender import cli
from camp_tender.config import Settings
from camp_tender.drivers.ids_can import (
    CanLinkError,
    IdsCanDriver,
    InterfaceLock,
    ListenOnlyError,
    LockHeldError,
    SocketCanBus,
    read_link,
)
from camp_tender.gatekeeper import Gatekeeper
from camp_tender.models import CommandDenied, NodeDescriptor
from camp_tender.protocol.ids_can_codec import (
    CanFrame,
    FrameNotTransmittableError,
    NodeInventory,
)

from mock_coach import can_nodes
from mock_coach.gateway import MockGateway
from mock_coach.model import Scenario
from tests.helpers.fakes import announce, directed, until
from tests.helpers.gate import entry, request_for
from tests.unit.test_ids_can_driver import LIGHTS, MOTOR, RELAY, BenchEncoder

pytestmark = pytest.mark.vcan


class Peer:
    """Another node on the bus, on its own socket and without the gateway's code."""

    def __init__(self, interface: str) -> None:
        self.bus = can.Bus(interface="socketcan", channel=interface)

    def say(self, *frames: CanFrame) -> None:
        for frame in frames:
            self.bus.send(
                can.Message(
                    arbitration_id=frame.arbitration_id,
                    is_extended_id=frame.is_extended,
                    data=frame.data,
                )
            )

    def heard(self) -> list[can.Message]:
        """Everything on the bus that this node did not send itself."""
        frames = []
        while (message := self.bus.recv(0.05)) is not None:
            frames.append(message)
        return frames


@pytest.fixture
def peer(vcan0: str) -> Iterator[Peer]:
    node = Peer(vcan0)
    yield node
    node.bus.shutdown()


@asynccontextmanager
async def running(
    interface: str, lock: Path, *, listen_only: bool = True
) -> AsyncIterator[tuple[IdsCanDriver, Gatekeeper, NodeInventory]]:
    inventory = NodeInventory(device_classes=LIGHTS)
    gate = Gatekeeper(allowlist=[entry()], inventory=inventory)
    driver = IdsCanDriver(
        bus_factory=lambda: SocketCanBus(interface, listen_only=listen_only),
        inventory=inventory,
        gatekeeper=gate,
        sink=lambda sample: None,
        on_link=lambda source, up: None,
        lock_path=lock,
        listen_only=listen_only,
        encoder=BenchEncoder(),
        settle_s=0.0,  # tested with a fake clock in test_ids_can_driver.py
    )
    task = asyncio.create_task(driver.run())
    try:
        await until(lambda: driver.connected or task.done())
        if task.done():
            task.result()
        yield driver, gate, inventory
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def test_standard_and_extended_frames_arrive_intact(vcan0: str, peer: Peer) -> None:
    sent = [
        CanFrame(0x240, False, bytes(range(8)), 0.0),
        CanFrame(0x7FF, False, b"", 0.0),
        directed(0x80, 0x5C, 17, bytes([0, 43]), source=0x85),
        CanFrame(0x1FFFFFFF, True, b"\xff", 0.0),
        CanFrame(0x240, True, b"\x01", 0.0),  # a small 29-bit ID is still a 29-bit ID
    ]
    bus = SocketCanBus(vcan0)
    try:
        peer.say(*sent)
        got = [bus.recv(1.0) for _ in sent]
        assert [(f.arbitration_id, f.is_extended, f.data) for f in got if f] == [
            (f.arbitration_id, f.is_extended, f.data) for f in sent
        ]
        assert not any(f.is_error or f.is_remote for f in got if f)
    finally:
        bus.shutdown()


def test_listen_only_bus_refuses_to_send(vcan0: str, peer: Peer) -> None:
    bus = SocketCanBus(vcan0)
    try:
        with pytest.raises(ListenOnlyError):
            bus.send(directed(0x82, 0x40, 1))
    finally:
        bus.shutdown()
    assert peer.heard() == []


def test_even_a_transmitting_bus_sends_only_light_shaped_frames(vcan0: str, peer: Peer) -> None:
    bus = SocketCanBus(vcan0, listen_only=False)
    try:
        for frame in (directed(0x80, 0x40, 69), announce(0x40, RELAY, at=0.0)):
            with pytest.raises(FrameNotTransmittableError):
                bus.send(frame)
        assert peer.heard() == []
        bus.send(directed(0x82, 0x40, 1))
        assert [m.arbitration_id for m in peer.heard()] == [directed(0x82, 0x40, 1).arbitration_id]
    finally:
        bus.shutdown()


async def test_the_gateway_puts_nothing_on_the_bus(vcan0: str, peer: Peer, tmp_path: Path) -> None:
    """The M0 promise: start, listen, be asked for commands, stop. The bus sees nothing."""
    async with running(vcan0, tmp_path / "lock") as (driver, gate, inventory):
        assert not driver.can_transmit
        peer.say(announce(0x40, RELAY, at=0.0), announce(0x41, MOTOR, at=0.0))
        await until(lambda: len(inventory.nodes) == 2)
        for _ in range(5):
            command = gate.authorize(request_for(gate))
            with pytest.raises(ListenOnlyError):
                await driver.execute(command)
    assert peer.heard() == []


async def test_authorized_command_is_one_frame_and_a_motor_swap_is_none(
    vcan0: str, peer: Peer, tmp_path: Path
) -> None:
    async with running(vcan0, tmp_path / "lock", listen_only=False) as (driver, gate, inventory):
        peer.say(announce(0x40, RELAY, at=0.0))
        await until(lambda: inventory.nodes)
        command = gate.authorize(request_for(gate))
        await driver.execute(command)
        with pytest.raises(CommandDenied):
            await driver.execute(command)
        assert len(peer.heard()) == 1

        peer.say(announce(0x40, RELAY, at=0.0))
        await until(lambda: inventory.nodes)
        command = gate.authorize(request_for(gate))
        peer.say(announce(0x40, MOTOR, at=0.0))
        with pytest.raises(CommandDenied):
            await driver.execute(command)
    assert peer.heard() == []


async def test_lock_excludes_another_process(vcan0: str, tmp_path: Path) -> None:
    lock = tmp_path / "lock"
    async with running(vcan0, lock):
        attempt = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "camp_tender.cli", "capture", str(tmp_path / "x.log"),
             "--interface", vcan0, "--count", "1", "--lock-path", str(lock)],
            capture_output=True, text=True, timeout=30, check=False,
        )  # fmt: skip
        assert attempt.returncode == cli.EXIT_ERROR
        assert not (tmp_path / "x.log").exists()
        with pytest.raises(LockHeldError):
            InterfaceLock(lock).acquire()
    freed = InterfaceLock(lock)
    freed.acquire()
    freed.release()


def test_missing_interface_is_a_clear_error() -> None:
    if sys.platform != "linux":
        pytest.skip("needs netlink")
    with pytest.raises(CanLinkError, match="nope0"):
        SocketCanBus("nope0")


def test_kernel_reports_vcan(vcan0: str) -> None:
    info = read_link(vcan0)
    assert info is not None
    assert (info.kind, info.up, info.listen_only) == ("vcan", True, None)


def test_capture_command(vcan0: str, peer: Peer, tmp_path: Path) -> None:
    out = tmp_path / "capture.log"
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "camp_tender.cli", "capture", str(out), "--interface", vcan0,
         "--count", "20", "--duration", "20", "--lock-path", str(tmp_path / "lock")]
    )  # fmt: skip
    try:
        # Repeats until the other process is listening and has its 20 frames.
        for _ in range(400):
            peer.say(announce(0x40, RELAY, at=0.0))
            with suppress(subprocess.TimeoutExpired):
                process.wait(0.05)
                break
        assert process.returncode == cli.EXIT_OK
    finally:
        process.kill()
    frames = list(cli.read_log(out))
    assert len(frames) == 20
    assert {f.can_id for f in frames} == {0x240}


def test_real_identity_is_what_arrives(vcan0: str, peer: Peer) -> None:
    inventory = NodeInventory(device_classes=LIGHTS)
    bus = SocketCanBus(vcan0)
    try:
        peer.say(announce(0x40, RELAY, at=0.0, product_id=0xBEEF))
        frame = bus.recv(1.0)
        assert frame is not None
        inventory.observe(frame)
        node: NodeDescriptor = inventory.nodes[0]
        assert (node.address, node.identity.product_id) == (0x40, 0xBEEF)
    finally:
        bus.shutdown()


def test_the_pretend_coach_is_understood_over_a_real_socket(vcan0: str) -> None:
    pretend = can_nodes.open_mock_bus(vcan0)
    inventory = NodeInventory()
    bus = SocketCanBus(vcan0)
    try:
        for can_id, data in can_nodes.announcements(Scenario.NORMAL):
            pretend.send(can.Message(arbitration_id=can_id, is_extended_id=False, data=data))
        while (frame := bus.recv(0.2)) is not None:
            inventory.observe(frame)
    finally:
        bus.shutdown()
        pretend.shutdown()
    assert {n.address for n in inventory.nodes} == {n.address for n in can_nodes.NODES.values()}


async def test_the_mock_gateway_switches_a_pretend_light_over_a_real_socket(
    vcan0: str, peer: Peer, tmp_path: Path
) -> None:
    settings = Settings.from_env(
        {
            "CAMP_TENDER_API_TOKEN": "k7Qm2vXz9LrT4wBn8sYc1dFg",
            "CAMP_TENDER_CAN_ENABLED": "true",
            "CAMP_TENDER_CAN_INTERFACE": vcan0,
            "CAMP_TENDER_CAN_LOCK_PATH": str(tmp_path / "lock"),
        }
    )
    made = MockGateway(settings, ())
    assert made.can is not None
    made.can._settle_s = 0.0
    task = asyncio.create_task(made.can.run())
    try:
        await until(lambda: made.can is not None and made.can.can_transmit)
        for can_id, data in can_nodes.announcements(Scenario.NORMAL):
            peer.say(CanFrame(can_id, False, data, 0.0))
        await until(lambda: len(made.inventory.nodes) == len(can_nodes.NODES))
        gate = made.gatekeeper
        await made.can.execute(gate.authorize(request_for(gate, name="light.interior")))
        (heard,) = peer.heard()
        target = can_nodes.command_target(
            heard.arbitration_id, heard.is_extended_id, bytes(heard.data)
        )
        assert target == ("interior_lights", True)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
