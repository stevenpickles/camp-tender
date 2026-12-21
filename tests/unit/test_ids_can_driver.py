"""The single CAN owner: what reaches the bus, what never does, and what faults do."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import pytest
from camp_tender.drivers.ids_can import (
    LOG_REMINDER_S,
    CanLinkError,
    CanState,
    IdsCanDriver,
    LinkModeError,
    ListenOnlyError,
    LockHeldError,
)
from camp_tender.gatekeeper import Gatekeeper
from camp_tender.models import (
    AllowlistEntry,
    CommandAction,
    CommandDenied,
    CommandRequest,
    DenyReason,
    DeviceClass,
    NodeDescriptor,
    Source,
)
from camp_tender.protocol.ids_can_codec import (
    CanFrame,
    CommandEncoder,
    FrameNotTransmittableError,
    NodeInventory,
    ProtocolUnverifiedError,
)

from tests.helpers.fakes import FakeBus, FakeClock, announce, directed, until
from tests.helpers.gate import entry, identity, request_for

RELAY, DIMMER, MOTOR = 30, 20, 33
LIGHTS = {RELAY: DeviceClass.LATCHING_RELAY, DIMMER: DeviceClass.DIMMABLE_LIGHT}


OVERFLOW = CanFrame(0x004, True, bytes([0, 1, 0, 0, 0, 0, 0, 0]), 0.0, is_error=True)
"""linux/can/error.h: CAN_ERR_CRTL with CAN_ERR_CRTL_RX_OVERFLOW."""


class BenchEncoder:
    """Test only. Builds the documented light frames so the driver has something to send."""

    def encode(
        self, node: NodeDescriptor, action: CommandAction, brightness: int | None
    ) -> CanFrame:
        if node.identity.device_class is DeviceClass.DIMMABLE_LIGHT:
            level = brightness or 0
            return directed(0x82, node.address, 0, bytes([1, level, 0, 0, 0, 0, 0, 0]))
        return directed(0x82, node.address, int(action is CommandAction.TURN_ON))


class FixedEncoder:
    def __init__(self, frame: CanFrame) -> None:
        self.frame = frame

    def encode(self, *_: object) -> CanFrame:
        return self.frame


class Rig:
    def __init__(
        self,
        tmp_path: Path,
        *,
        entries: Sequence[AllowlistEntry] | None = None,
        encoder: CommandEncoder | None = None,
        **options: Any,
    ) -> None:
        self.clock = FakeClock()
        self.buses: list[FakeBus] = []
        self.links: list[bool] = []
        self.attempts = 0
        self.unavailable: str | None = None  # why opening the bus fails, if it does
        self.inventory = NodeInventory(self.clock, device_classes=LIGHTS)
        self.gate = Gatekeeper(
            allowlist=[entry()] if entries is None else entries,
            inventory=self.inventory,
            clock=self.clock,
            rate_limit=100_000,
        )
        self.driver = IdsCanDriver(
            bus_factory=self._open,
            inventory=self.inventory,
            gatekeeper=self.gate,
            sink=lambda sample: None,
            on_link=self._on_link,
            lock_path=tmp_path / "can0.lock",
            encoder=encoder or BenchEncoder(),
            clock=self.clock,
            **({"listen_only": False, "reconnect_delay_s": 0.0} | options),
        )

    def _open(self) -> FakeBus:
        self.attempts += 1
        if self.unavailable is not None:
            raise CanLinkError(self.unavailable)
        self.buses.append(FakeBus())
        return self.buses[-1]

    def _on_link(self, source: Source, up: bool) -> None:
        assert source is Source.IDS_CAN
        self.links.append(up)

    @property
    def bus(self) -> FakeBus:
        return self.buses[-1]

    @property
    def sent(self) -> list[CanFrame]:
        return [frame for bus in self.buses for frame in bus.sent]

    @asynccontextmanager
    async def running(self) -> AsyncIterator[Rig]:
        task = asyncio.create_task(self.driver.run())
        try:
            await until(lambda: self.links or task.done() or (self.unavailable and self.attempts))
            if task.done():
                task.result()
            yield self
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def hear(self, *frames: CanFrame) -> None:
        """Put announcements on the bus and wait until the last one is in the inventory."""
        for frame in frames:
            self.bus.incoming.put(frame)
        last = frames[-1]
        await until(
            lambda: any(
                node.identity.device_type_raw == last.data[3]
                and node.last_seen_monotonic == last.rx_monotonic
                for node in self.inventory.at_address(last.arbitration_id & 0xFF)
            )
        )

    async def ready(self, address: int = 0x40, device_type: int = RELAY) -> None:
        self.clock.advance(3.0)  # past the settling time after a connect
        await self.hear(announce(address, device_type, at=self.clock.now))

    def request(self, **changes: Any) -> CommandRequest:
        return request_for(self.gate, **changes)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


async def refused(rig: Rig, call: Callable[[], Any], *errors: type[Exception]) -> Exception:
    """Run a command that must fail, and prove that nothing reached any bus."""
    before = len(rig.sent)
    with pytest.raises(errors) as caught:
        await call()
    assert len(rig.sent) == before
    return caught.value


# --- transmitting ---


async def test_one_authorized_command_is_one_frame(rig: Rig) -> None:
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
        await rig.driver.execute(command)
        assert [f.arbitration_id for f in rig.sent] == [directed(0x82, 0x40, 1).arbitration_id]
        await refused(rig, lambda: rig.driver.execute(command), CommandDenied)
    assert len(rig.sent) == 1


async def test_listen_only_is_the_default_and_never_touches_the_bus(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.driver = IdsCanDriver(
        bus_factory=rig._open,
        inventory=rig.inventory,
        gatekeeper=rig.gate,
        sink=lambda sample: None,
        on_link=rig._on_link,
        lock_path=tmp_path / "can0.lock",
        encoder=BenchEncoder(),
        clock=rig.clock,
    )
    async with rig.running():
        await rig.ready()
        assert not rig.driver.can_transmit
        command = rig.gate.authorize(rig.request())
        await refused(rig, lambda: rig.driver.execute(command), ListenOnlyError)
    assert "send" not in rig.bus.log


async def test_the_shipped_encoder_sends_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.driver = IdsCanDriver(
        bus_factory=rig._open,
        inventory=rig.inventory,
        gatekeeper=rig.gate,
        sink=lambda sample: None,
        on_link=rig._on_link,
        lock_path=tmp_path / "can0.lock",
        listen_only=False,
        clock=rig.clock,
    )
    async with rig.running():
        await rig.ready()
        assert not rig.driver.can_transmit
        command = rig.gate.authorize(rig.request())
        await refused(rig, lambda: rig.driver.execute(command), ProtocolUnverifiedError)
    assert "send" not in rig.bus.log


async def test_every_address_and_every_raw_type_on_a_full_bus(tmp_path: Path) -> None:
    """256 nodes, each allowlisted as a light with its exact raw type. Only real lights move."""
    logging.disable(logging.WARNING)
    try:
        for shift in (0, 0x80):
            types = {address: (address + shift) % 256 for address in range(256)}
            entries = [
                entry(
                    identity(
                        LIGHTS.get(raw, DeviceClass.LATCHING_RELAY),
                        device_type_raw=raw,
                        function_name=address,
                    ),
                    name=f"node.{address}",
                )
                for address, raw in types.items()
            ]
            folder = tmp_path / str(shift)
            folder.mkdir()
            rig = Rig(folder, entries=entries)
            async with rig.running():
                rig.clock.advance(3.0)
                await rig.hear(
                    *(
                        announce(address, raw, at=rig.clock.now, function_name=address)
                        for address, raw in types.items()
                    )
                )
                await until(lambda rig=rig: len(rig.inventory.nodes) == 256)
                for address in types:
                    for action in CommandAction:
                        request = rig.request(name=f"node.{address}", action=action)
                        with suppress(CommandDenied):
                            await rig.driver.execute(rig.gate.authorize(request))
            reached = sorted(frame.arbitration_id >> 8 & 0xFF for frame in rig.sent)
            relay, dimmer = ((raw - shift) % 256 for raw in (RELAY, DIMMER))
            assert reached == sorted([relay] * 2 + [dimmer] * 3)
    finally:
        logging.disable(logging.NOTSET)


# --- the inventory changes under a command ---


async def test_motor_announcement_waiting_in_the_queue_stops_the_frame(rig: Rig) -> None:
    """The mutation has arrived but nobody has read it yet. The driver must read first."""
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
        rig.bus.incoming.put(announce(0x40, MOTOR, at=rig.clock.now))
        await refused(rig, lambda: rig.driver.execute(command), CommandDenied)


async def test_frames_that_keep_coming_stop_the_frame(rig: Rig) -> None:
    """The queue never runs empty, so what is in it is unknown: any of it could be a motor."""
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
        again = announce(0x40, RELAY, at=rig.clock.now)  # changes nothing in the inventory
        rig.bus.recv = lambda timeout: again  # type: ignore[method-assign]
        error = await refused(rig, lambda: rig.driver.execute(command), CommandDenied)
        assert "still waiting" in str(error)
        del rig.bus.recv
        await rig.driver.execute(command)
        assert len(rig.sent) == 1, "nothing else was wrong with the command"


async def test_nodes_that_differ_only_in_product_instance_are_ambiguous(rig: Rig) -> None:
    """Two boards of one kind at one address. Taken for one node, both would act."""
    async with rig.running():
        await rig.ready()
        await rig.driver.execute(rig.gate.authorize(rig.request()))
        for turn in range(6):
            rig.clock.advance(1.0)
            frame = announce(0x40, RELAY, at=rig.clock.now, product_instance=(turn + 1) % 2)
            await rig.hear(frame)
            nodes = rig.inventory.at_address(0x40)
            assert {node.identity.product_instance for node in nodes} == {0, 1}
            with pytest.raises(CommandDenied) as caught:
                rig.gate.authorize(rig.request())
            assert caught.value.reason is DenyReason.NODE_AMBIGUOUS
    assert len(rig.sent) == 1


async def test_light_moved_and_motor_took_its_address(rig: Rig) -> None:
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
        await rig.hear(announce(0x40, MOTOR, at=rig.clock.now))
        await rig.hear(announce(0x55, RELAY, at=rig.clock.now))
        await refused(rig, lambda: rig.driver.execute(command), CommandDenied)
        fresh = rig.request()
        with pytest.raises(CommandDenied):
            rig.gate.authorize(fresh)


@pytest.mark.parametrize("restart", ["connect", "overrun", "socket drop"])
async def test_settling_time_after_a_connect_or_a_lost_frame(rig: Rig, restart: str) -> None:
    """A missed frame may have been the motor announcing itself at the light's address."""

    async def attempt() -> bool:
        await rig.hear(announce(0x40, RELAY, at=rig.clock.now))
        before = len(rig.sent)
        with suppress(CommandDenied):
            await rig.driver.execute(rig.gate.authorize(rig.request()))
        return len(rig.sent) > before

    async with rig.running():
        if restart != "connect":
            rig.clock.advance(3.0)
            assert await attempt()
        if restart == "overrun":
            rig.bus.incoming.put(OVERFLOW)
        elif restart == "socket drop":
            rig.bus.rx_dropped = 1
        if restart != "connect":
            await until(lambda: rig.driver.rx_overruns)
        assert not await attempt()
        rig.clock.advance(2.9)
        assert not await attempt()
        rig.clock.advance(0.2)
        assert await attempt()


async def test_unknown_drop_count_keeps_receiving_but_never_transmits(rig: Rig) -> None:
    async with rig.running():
        await rig.ready()
        rig.bus.rx_dropped = None
        await until(lambda: rig.driver.rx_overruns is None)
        for _ in range(3):
            rig.clock.advance(4.0)
            await rig.hear(announce(0x40, RELAY, at=rig.clock.now))
            command = rig.gate.authorize(rig.request())
            await refused(rig, lambda command=command: rig.driver.execute(command), CommandDenied)
        assert rig.driver.connected
        assert rig.links == [True]
        rig.bus.rx_dropped = 0
        await rig.hear(announce(0x41, MOTOR, at=rig.clock.now))
        assert rig.driver.rx_overruns is None, "frames may be missing from before"


# --- a broken encoder is contained ---


@pytest.mark.parametrize(
    "frame",
    [
        directed(0x80, 0x40, 69, bytes([0, 4])),
        directed(0x80, 0x40, 17, bytes([0, 43, 0, 1])),
        directed(0x82, 0x40, 2),
        directed(0x82, 0x41, 1),
        directed(0x82, 0xFF, 1),
        CanFrame(0x240, False, bytes(8), 0.0),
    ],
    ids=["session", "pid-write", "motor-reverse", "wrong-node", "broadcast", "11-bit"],
)
async def test_forbidden_frame_is_not_sent_and_latches(tmp_path: Path, frame: CanFrame) -> None:
    rig = Rig(tmp_path, encoder=FixedEncoder(frame))
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
        await refused(rig, lambda: rig.driver.execute(command), FrameNotTransmittableError)
        assert rig.gate.inhibited


# --- faults ---


async def test_bus_off_latches_through_reconnects(rig: Rig) -> None:
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
        failed = rig.bus
        failed.state = CanState.BUS_OFF
        await until(lambda: len(rig.buses) >= 2 and rig.links[-1])
        assert failed.log == ["flush", "shutdown"]
        assert rig.links[:3] == [True, False, True]
        assert rig.gate.inhibited, "the link came back, but a person has not looked yet"
        with pytest.raises(CommandDenied) as caught:
            rig.gate.issue_ticket()
        assert caught.value.reason is DenyReason.INHIBITED
        await refused(rig, lambda: rig.driver.execute(command), CommandDenied, CanLinkError)


@pytest.mark.parametrize("kind", [0x040, 0x100], ids=["bus-off", "restarted"])
async def test_a_bus_off_error_frame_latches_too(rig: Rig, kind: int) -> None:
    """linux/can/error.h: CAN_ERR_BUSOFF, CAN_ERR_RESTARTED. By the time anyone asks for the
    state, a restarted controller reads as active again, so the frame is the only witness."""
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
        rig.bus.incoming.put(CanFrame(kind, True, bytes(8), 0.0, is_error=True))
        await until(lambda: rig.links == [True, False, True])
        assert rig.gate.fault_latched
        await rig.ready()
        await refused(rig, lambda: rig.driver.execute(command), CommandDenied)


async def test_nothing_is_replayed_after_a_link_loss(rig: Rig) -> None:
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
        unused = rig.request()
        rig.bus.incoming.put(OSError("network is down"))
        await until(lambda: len(rig.buses) == 2 and rig.links == [True, False, True])
        await rig.ready()
        assert not rig.gate.inhibited, "a plain link loss clears itself"
        await refused(rig, lambda: rig.driver.execute(command), CommandDenied)
        with pytest.raises(CommandDenied):
            rig.gate.authorize(unused)
        assert rig.sent == []
        await rig.driver.execute(rig.gate.authorize(rig.request()))
    assert [len(bus.sent) for bus in rig.buses] == [0, 1]


async def test_inventory_from_before_a_link_loss_is_forgotten(rig: Rig) -> None:
    """The coach may have been power cycled, so old addresses mean nothing."""
    async with rig.running():
        await rig.ready()
        rig.bus.incoming.put(OSError("network is down"))
        await until(lambda: len(rig.buses) == 2 and rig.links[-1])
        assert rig.inventory.nodes == ()


async def test_failed_send_is_never_retried(rig: Rig) -> None:
    async with rig.running():
        await rig.ready()
        rig.bus.send_error = OSError("no buffer space")
        first = rig.bus
        command = rig.gate.authorize(rig.request())
        await refused(rig, lambda: rig.driver.execute(command), CanLinkError)
        assert first.log == ["send", "flush", "shutdown"]
        assert rig.gate.inhibited
        await until(lambda: len(rig.buses) == 2 and rig.links[-1])
        assert rig.gate.inhibited
    assert rig.sent == []
    assert "send" not in rig.bus.log


async def test_overruns_are_counted(rig: Rig) -> None:
    async with rig.running():
        await rig.ready()
        rig.bus.incoming.put(OVERFLOW)
        await until(lambda: rig.driver.rx_overruns == 1)
        rig.bus.rx_dropped = 7
        await until(lambda: rig.driver.rx_overruns == 8)


async def test_stopping_inhibits_and_refuses(rig: Rig) -> None:
    async with rig.running():
        await rig.ready()
        command = rig.gate.authorize(rig.request())
    assert rig.gate.inhibited
    assert not rig.driver.connected
    await refused(rig, lambda: rig.driver.execute(command), CanLinkError, CommandDenied)
    assert rig.bus.log[-1] == "shutdown"


# --- the lock ---


async def test_second_owner_is_refused_before_it_opens_the_bus(tmp_path: Path) -> None:
    first, second = Rig(tmp_path), Rig(tmp_path)
    async with first.running():
        with pytest.raises(LockHeldError):
            await asyncio.wait_for(second.driver.run(), 5)
        assert second.buses == []
        assert second.gate.inhibited
    async with second.running():
        assert len(second.buses) == 1


async def test_wrong_mode_stops_the_driver_instead_of_retrying(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    def refuse() -> FakeBus:
        raise LinkModeError("listen-only is off")

    rig.driver._bus_factory = refuse  # type: ignore[assignment]
    with pytest.raises(LinkModeError):
        await asyncio.wait_for(rig.driver.run(), 5)
    assert rig.gate.fault_latched
    rig.gate.link_up()
    assert rig.gate.inhibited, "a later connection must not clear it"


async def test_an_absent_interface_does_not_flood_the_log(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """Before the HAT arrives can0 is missing for days, and the driver retries every second."""
    logger = "camp_tender.drivers.ids_can"
    caplog.set_level(logging.INFO, logger=logger)

    async def lines_after_more_attempts() -> int:
        goal = rig.attempts + 20
        await until(lambda: rig.attempts >= goal)
        return sum(record.name == logger for record in caplog.records)

    rig.unavailable = "no such interface"
    async with rig.running():
        assert await lines_after_more_attempts() == 1
        rig.clock.advance(LOG_REMINDER_S - 1)
        assert await lines_after_more_attempts() == 1
        rig.clock.advance(1)
        assert await lines_after_more_attempts() == 2, "a reminder is due"
        rig.unavailable = "interface is down"
        assert await lines_after_more_attempts() == 3, "a new reason is news"

        rig.unavailable = None
        await until(lambda: rig.links == [True])
        rig.unavailable = "interface is down"
        rig.bus.incoming.put(OSError("gone"))
        # Up, lost, unavailable: the same reason is news again after a working link.
        assert await lines_after_more_attempts() == 6
