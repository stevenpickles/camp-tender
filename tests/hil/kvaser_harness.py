"""Kvaser Leaf v3 bench harness: sniffer, trace replayer, fault injector, 3-node check.

Silent Mode is the default. Transmitting needs ``--bench-ack`` with the exact phrase in
``BENCH_ACK``, because a Leaf plugged into a coach is another master on a bus that moves slides.

Hardware facts the operator must know:

* The Leaf v3 has NO internal 120-ohm resistor. The bench bus is terminated by the two HAT
  jumpers, both ON. On the coach both jumpers are OFF and the Leaf adds nothing (about 60 ohm,
  measured with the bus powered off).
* A transmitter needs another node to acknowledge. A silent or listen-only node never does, so
  the 3-node bench is: Leaf transmits, ``can1`` (normal mode) acknowledges, ``can0`` listens.
  Without an acknowledging node the controller keeps retrying the same frame.
* Linux uses the mainline ``kvaser_usb`` SocketCAN driver. Do not install Kvaser's CANlib on the
  same host: both drivers claim the device. Windows uses CANlib.
* On Linux, silent mode is a property of the link, set by root with ``ip link``. A program cannot
  request it per socket, so this harness reads it back and refuses to open a link in normal mode.
* It opens only the Leaf (``kvaser_usb``). A HAT channel has one owner, so read one with
  ``camp-tenderctl capture``, which takes its lock; the three-node test's listener takes it too.
* Bus-off, a cut wire and a bitrate mismatch are done by hand (docs/M1_bench_qualification.md).
  This harness cannot produce them and does not pretend to.

    python -m tests.hil.kvaser_harness sniff --backend kvaser --channel 0 --seconds 60
    python -m tests.hil.kvaser_harness replay trace.log --backend socketcan --channel can2 --dry-run
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import can
from camp_tender.drivers.ids_can import InterfaceLock, LockHeldError

BITRATE = 250_000
BENCH_ACK = "bench-only-no-coach-connected"
KVASER_LINUX_DRIVER = "kvaser_usb"


class HarnessRefused(RuntimeError):
    """The harness declined to do something unsafe."""


class Backend(StrEnum):
    SOCKETCAN = "socketcan"
    KVASER = "kvaser"
    MOCK = "mock"


@dataclass(frozen=True)
class HarnessConfig:
    backend: Backend
    channel: str
    silent: bool = True
    bench_ack: str | None = None
    dry_run: bool = False
    bitrate: int = BITRATE

    @property
    def on_bench(self) -> bool:
        return self.bench_ack == BENCH_ACK


# --- frame classification -------------------------------------------------------------------
# Written from the IDS-CAN notes, not imported from the gateway, so it is an independent check.
# VERIFY_FROM_M3_CAPTURE: the layout comes from a Grand Design coach, not a G3250.

TYPE_REQUEST = 0x80
TYPE_RESPONSE = 0x81
TYPE_COMMAND = 0x82
TYPE_EXT_STATUS = 0x83


def extended_id(kind: int, source: int, destination: int, message_data: int) -> int:
    return (
        (kind & 0x1C) << 24 | source << 18 | (kind & 0x03) << 16 | destination << 8 | message_data
    )


def message_type(arbitration_id: int) -> int:
    """Type of a 29-bit frame. Bit 7 is not on the wire; every directed type has it set."""
    return 0x80 | (arbitration_id >> 24 & 0x1C) | (arbitration_id >> 16 & 0x03)


def may_command(msg: can.Message) -> bool:
    """True if the frame could operate equipment, or open or drive a session that can.

    A relay ON and a motor FORWARD are the same bytes, so nothing here tries to pick out the
    harmless commands. Only directed RESPONSE and EXT_STATUS frames are known not to command.
    """
    if msg.is_error_frame or not msg.is_extended_id:
        return False
    return message_type(msg.arbitration_id) not in (TYPE_RESPONSE, TYPE_EXT_STATUS)


# --- opening a bus --------------------------------------------------------------------------


@dataclass(frozen=True)
class LinkInfo:
    """What the Linux kernel reports for a CAN link."""

    up: bool
    bitrate: int | None
    listen_only: bool
    restart_ms: int | None
    driver: str | None


def parse_link(raw: str, driver: str | None) -> LinkInfo:
    """Parse ``ip -details -json link show <channel>``."""
    link = json.loads(raw)[0]
    info: dict[str, Any] = link.get("linkinfo", {}).get("info_data", {})
    return LinkInfo(
        up="UP" in link.get("flags", []),
        bitrate=info.get("bittiming", {}).get("bitrate"),
        listen_only="LISTEN-ONLY" in {str(mode).upper() for mode in info.get("ctrlmode", [])},
        restart_ms=info.get("restart_ms"),
        driver=driver,
    )


def read_link(channel: str) -> LinkInfo:
    if not channel.isalnum():
        raise HarnessRefused(f"{channel!r} is not a CAN interface name")
    raw = subprocess.run(  # noqa: S603 - fixed argv, channel checked above
        ["ip", "-details", "-json", "link", "show", channel],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    link = Path(f"/sys/class/net/{channel}/device/driver")
    return parse_link(raw, link.resolve().name if link.exists() else None)


def check_link(config: HarnessConfig, link: LinkInfo) -> None:
    """Refuse a link whose real mode is not the one asked for."""
    if not link.up:
        raise HarnessRefused(f"{config.channel} is down")
    if link.bitrate != config.bitrate:
        raise HarnessRefused(
            f"{config.channel} runs at {link.bitrate}, not {config.bitrate}; a wrong bitrate "
            "puts error frames on the bus"
        )
    if config.silent:
        if not link.listen_only:
            raise HarnessRefused(
                f"{config.channel} is not listen-only. Run: ip link set {config.channel} down && "
                f"ip link set {config.channel} type can bitrate {config.bitrate} listen-only on "
                f"&& ip link set {config.channel} up"
            )
        return
    if link.driver != KVASER_LINUX_DRIVER:
        raise HarnessRefused(
            f"{config.channel} is driven by {link.driver}, not {KVASER_LINUX_DRIVER}; "
            "only the Leaf may transmit"
        )
    if link.listen_only:
        raise HarnessRefused(f"{config.channel} is listen-only and cannot transmit")
    if link.restart_ms != 0:
        raise HarnessRefused(
            f"{config.channel} must use restart-ms 0, so bus-off stays off; "
            f"it reports {link.restart_ms}"
        )


LOCK_DIR = Path("/run/camp-tender")
"""Where the gateway and camp-tenderctl take their interface locks."""


@contextmanager
def listener_bus(
    channel: str,
    *,
    lock_dir: Path = LOCK_DIR,
    factory: Callable[..., can.BusABC] = can.Bus,
) -> Iterator[can.BusABC]:
    """Open a HAT channel as a listener, holding the lock that makes one process its owner."""
    path = lock_dir / f"{channel}.lock"
    try:
        present = path.exists()
    except OSError as exc:  # the folder is 2770, so a user outside the group cannot look
        raise HarnessRefused(
            f"cannot look in {lock_dir}: {exc}. Is your user in the camp-tender group, "
            "after a new login? (M1 B0)"
        ) from exc
    if not present:
        # Creating it here would give it the wrong owner and mode. tmpfiles makes it (M1 B0).
        raise HarnessRefused(f"{path} does not exist: install the tmpfiles entry (M1 B0)")
    lock = InterfaceLock(path)
    try:
        lock.acquire()
    except LockHeldError as exc:
        if "another process holds" in str(exc):
            hint = "Stop the gateway first: docker compose --profile can stop camp-tender"
        else:
            hint = "Is your user in the camp-tender group, after a new login? (M1 B0)"
        raise HarnessRefused(f"{exc}. {hint}") from exc
    try:
        bus = factory(interface="socketcan", channel=channel)
        try:
            yield bus
        finally:
            bus.shutdown()
    finally:
        lock.release()


def open_bus(
    config: HarnessConfig,
    *,
    factory: Callable[..., can.BusABC] = can.Bus,
    link_reader: Callable[[str], LinkInfo] = read_link,
    platform: str = sys.platform,
) -> GuardedBus:
    """Open the reference node, or refuse before any device is touched."""
    if not config.silent and not config.on_bench:
        raise HarnessRefused("transmit needs --bench-ack with the documented bench phrase")
    bus: can.BusABC
    if config.backend is Backend.SOCKETCAN:
        found = link_reader(config.channel)
        if found.driver != KVASER_LINUX_DRIVER:
            # A HAT channel has one owner, which takes its lock. Read one with
            # camp-tenderctl capture, which takes the lock too.
            raise HarnessRefused(
                f"{config.channel} is driven by {found.driver or 'no driver'}, not "
                f"{KVASER_LINUX_DRIVER}. "
                "The harness opens only the Leaf; use camp-tenderctl capture for a HAT channel"
            )
        check_link(config, found)
        # python-can's socketcan bus has no listen_only option; the link check above is the guard.
        bus = factory(interface="socketcan", channel=config.channel, receive_own_messages=False)
    elif config.backend is Backend.KVASER:
        if platform.startswith("linux"):
            raise HarnessRefused("use socketcan on Linux; CANlib conflicts with kvaser_usb")
        # python-can 4.7.0 (interfaces/kvaser/canlib.py): listen_only=True selects
        # canDRIVER_SILENT and reads it back. None leaves the channel in whatever mode the last
        # program chose, so always pass a bool. driver_mode is deprecated, and its False means
        # silent. accept_virtual defaults to True and would "pass" with no Leaf attached.
        bus = factory(
            interface="kvaser",
            channel=int(config.channel),
            bitrate=config.bitrate,
            listen_only=config.silent,
            receive_own_messages=False,
            accept_virtual=False,
        )
        if bus.listen_only is not config.silent:
            bus.shutdown()
            raise HarnessRefused("CANlib did not apply the requested silent mode")
    else:
        bus = MOCK_NETWORK.node(config.channel, listen_only=config.silent)
    return GuardedBus(bus, config)


@dataclass
class GuardedBus:
    """The only object in the harness that sends to a device."""

    bus: can.BusABC
    config: HarnessConfig
    planned: list[can.Message] = field(default_factory=list)
    sent: int = 0

    def recv(self, timeout: float | None = None) -> can.Message | None:
        return self.bus.recv(timeout)

    def send(self, msg: can.Message) -> None:
        if self.config.dry_run:
            self.planned.append(msg)
            return
        if self.config.silent:
            raise HarnessRefused("the harness is in Silent Mode")
        if not self.config.on_bench:
            raise HarnessRefused("no bench acknowledgement")
        self.bus.send(msg, timeout=0.1)
        self.sent += 1

    def close(self) -> None:
        self.bus.shutdown()

    def __enter__(self) -> GuardedBus:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# --- mock network ---------------------------------------------------------------------------


class MockNetwork:
    """In-memory CAN segments that model acknowledgement, which python-can's virtual bus does not.

    Channel names are ``segment:node``, e.g. ``bench:leaf``.
    """

    def __init__(self) -> None:
        self.nodes: dict[str, list[MockNode]] = {}

    def node(self, channel: str, *, listen_only: bool = False) -> MockNode:
        node = MockNode(self, channel, listen_only=listen_only)
        self.nodes.setdefault(node.segment, []).append(node)
        return node


class MockNode(can.BusABC):
    def __init__(self, network: MockNetwork, channel: str, *, listen_only: bool = False) -> None:
        self.network = network
        self.segment = channel.partition(":")[0]
        self.channel_info = f"mock {channel}"
        self.queue: list[can.Message] = []
        super().__init__(channel=channel)
        self._listen_only = listen_only

    def send(self, msg: can.Message, timeout: float | None = None) -> None:
        if self._listen_only:
            raise can.CanOperationError("Cannot send in listen-only mode")
        others = [node for node in self.network.nodes[self.segment] if node is not self]
        if all(node.listen_only for node in others):
            raise can.CanOperationError("no acknowledgement: no other node is in normal mode")
        for node in others:
            node.queue.append(msg)

    def recv(self, timeout: float | None = None) -> can.Message | None:
        """Never waits: the base class would spin for the whole timeout on an empty queue."""
        return self.queue.pop(0) if self.queue else None

    def shutdown(self) -> None:
        super().shutdown()
        peers = self.network.nodes.get(self.segment, [])
        if self in peers:
            peers.remove(self)


MOCK_NETWORK = MockNetwork()


# --- operations -----------------------------------------------------------------------------


def sniff(
    bus: GuardedBus, *, seconds: float, clock: Callable[[], float] = time.monotonic
) -> Iterator[can.Message]:
    if not bus.config.silent:
        raise HarnessRefused("the sniffer only runs in Silent Mode")
    deadline = clock() + seconds
    while (left := deadline - clock()) > 0:
        if msg := bus.recv(min(left, 0.5)):
            yield msg


@dataclass(frozen=True)
class ReplayReport:
    total: int
    sent: int
    command_capable: int


def replay(
    bus: GuardedBus,
    trace: Iterable[can.Message],
    *,
    allow_commands: bool = False,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> ReplayReport:
    """Send a trace with its original spacing. The whole trace is checked before the first frame."""
    frames = [msg for msg in trace if not msg.is_error_frame]
    commands = sum(map(may_command, frames))
    if commands and not (bus.config.on_bench and allow_commands) and not bus.config.dry_run:
        raise HarnessRefused(
            f"{commands} frame(s) could command equipment. A light ON and an awning EXTEND are "
            "the same frame, so this needs the bench acknowledgement and --allow-commands"
        )
    start, before = clock(), bus.sent
    for msg in frames:
        delay = (msg.timestamp - frames[0].timestamp) - (clock() - start)
        if delay > 0 and not bus.config.dry_run:
            sleep(delay)
        bus.send(msg)
    return ReplayReport(total=len(frames), sent=bus.sent - before, command_capable=commands)


@dataclass(frozen=True)
class NodeCheck:
    sent: int
    received: int
    mismatched: int

    @property
    def passed(self) -> bool:
        return self.sent > 0 and self.received == self.sent and self.mismatched == 0


def three_node_check(leaf: GuardedBus, listener: can.BusABC, *, count: int = 100) -> NodeCheck:
    """Leaf transmits, ``can1`` acknowledges, ``can0`` (listen-only) must see every frame once.

    ``can1`` needs no code here: being up in normal mode is what makes it acknowledge.
    Alternates 11 and 29 bit IDs.
    """
    received = mismatched = 0
    for index in range(count):
        extended = bool(index % 2)
        msg = can.Message(
            # A RESPONSE frame from an unused address: it cannot command anything.
            arbitration_id=extended_id(TYPE_RESPONSE, 0xFE, 0xFF, 0) if extended else 0x7FE,
            is_extended_id=extended,
            data=index.to_bytes(8, "big"),
        )
        leaf.send(msg)
        got = listener.recv(0.1)
        if got is None:
            continue
        received += 1
        same = (got.arbitration_id, got.is_extended_id, bytes(got.data)) == (
            msg.arbitration_id,
            extended,
            bytes(msg.data),
        )
        mismatched += not same
    return NodeCheck(sent=leaf.sent, received=received, mismatched=mismatched)


# --- fault injection ------------------------------------------------------------------------


class Fault(StrEnum):
    DUPLICATE_ADDRESS = "duplicate-address"
    LIGHT_BECOMES_MOTOR = "light-becomes-motor"
    UNKNOWN_DEVICE = "unknown-device"
    SHORT_ANNOUNCEMENT = "short-announcement"
    NODE_VANISHES = "node-vanishes"
    BURST = "burst"


def announcement(
    address: int,
    device_type: int,
    *,
    product_id: int = 0x1234,
    function_name: int = 0x0001,
    instance: int = 0,
    timestamp: float = 0.0,
) -> can.Message:
    """A synthetic DEVICE_ID broadcast. VERIFY_FROM_M3_CAPTURE: layout from the IDS-CAN notes."""
    data = (
        product_id.to_bytes(2, "big")
        + bytes([0, device_type])
        + function_name.to_bytes(2, "big")
        + bytes([instance, 0])
    )
    return can.Message(
        arbitration_id=0x200 | address, is_extended_id=False, data=data, timestamp=timestamp
    )


def fault_frames(
    fault: Fault, *, address: int, light_type: int, motor_type: int
) -> list[can.Message]:
    """Status frames that recreate a fault. None of them can command a node.

    ``light_type`` and ``motor_type`` are raw device type bytes. TODO(M3): take both from the
    coach's own inventory capture; there is no default because none is verified for a G3250.
    """

    def say(device_type: int, at: float) -> can.Message:
        return announcement(address, device_type, timestamp=at)

    match fault:
        case Fault.DUPLICATE_ADDRESS:
            return [
                announcement(address, light_type, product_id=0x1111 * (1 + n % 2), timestamp=n / 2)
                for n in range(10)
            ]
        case Fault.LIGHT_BECOMES_MOTOR:
            types = [light_type] * 3 + [motor_type] * 3
            return [say(kind, float(n)) for n, kind in enumerate(types)]
        case Fault.UNKNOWN_DEVICE:
            return [say(0xFF, float(n)) for n in range(3)]
        case Fault.SHORT_ANNOUNCEMENT:
            whole = say(light_type, 0.0)
            return [
                can.Message(
                    arbitration_id=whole.arbitration_id,
                    is_extended_id=False,
                    data=whole.data[:length],
                    timestamp=length / 10,
                )
                for length in range(8)
            ]
        case Fault.NODE_VANISHES:
            return [say(light_type, float(n)) for n in range(3)]
        case Fault.BURST:
            # Back to back, to look for receive overruns: an MCP2515 has two receive buffers.
            return [say(light_type, 0.0) for _ in range(500)]


# --- command line ---------------------------------------------------------------------------


def _number(text: str) -> int:
    return int(text, 0)


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--backend", type=Backend, choices=list(Backend), required=True)
    common.add_argument("--channel", required=True, help="0 for CANlib, can2 for SocketCAN")

    sending = argparse.ArgumentParser(add_help=False, parents=[common])
    sending.add_argument("--dry-run", action="store_true", help="print frames, send nothing")
    sending.add_argument("--bench-ack", help=f"must be exactly {BENCH_ACK!r}")

    parser = argparse.ArgumentParser(
        prog="kvaser_harness",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub_sniff = sub.add_parser("sniff", parents=[common], help="capture in Silent Mode")
    sub_sniff.add_argument("--seconds", type=float, default=10.0)
    sub_sniff.add_argument("--out", type=Path, help="python-can log file, e.g. trace.log")
    sub_replay = sub.add_parser("replay", parents=[sending], help="replay a trace on the bench")
    sub_replay.add_argument("trace", type=Path)
    sub_replay.add_argument("--allow-commands", action="store_true")
    sub_inject = sub.add_parser("inject", parents=[sending], help="replay a synthetic fault")
    sub_inject.add_argument("fault", type=Fault, choices=list(Fault))
    sub_inject.add_argument("--address", type=_number, required=True)
    sub_inject.add_argument("--light-type", type=_number, required=True)
    sub_inject.add_argument("--motor-type", type=_number, required=True)
    sub_nodes = sub.add_parser("three-node", parents=[sending], help="Leaf TX, can1 ACK, can0 RX")
    sub_nodes.add_argument("--listener", default="can0", help="listen-only SocketCAN interface")
    sub_nodes.add_argument("--count", type=int, default=100)
    return parser


def _run_sniff(args: argparse.Namespace) -> int:
    with open_bus(HarnessConfig(args.backend, args.channel)) as bus:
        log = can.Logger(str(args.out)) if args.out else None
        try:
            for msg in sniff(bus, seconds=args.seconds):
                print(msg)
                if log:
                    log(msg)
        finally:
            if log:
                log.stop()
    return 0


def _run_three_node(bus: GuardedBus, args: argparse.Namespace) -> int:
    if args.dry_run:
        raise HarnessRefused("three-node has nothing to check without transmitting")
    check_link(HarnessConfig(Backend.SOCKETCAN, args.listener), read_link(args.listener))
    with listener_bus(args.listener) as listener:
        result = three_node_check(bus, listener, count=args.count)
    print(result)
    return 0 if result.passed else 1


def _run(args: argparse.Namespace) -> int:
    if args.command == "sniff":
        return _run_sniff(args)
    # A dry run opens the device silent, so it stays harmless even if a guard is broken.
    config = HarnessConfig(
        args.backend,
        args.channel,
        silent=args.dry_run,
        bench_ack=args.bench_ack,
        dry_run=args.dry_run,
    )
    with open_bus(config) as bus:
        if args.command == "three-node":
            return _run_three_node(bus, args)
        if args.command == "inject":
            frames = fault_frames(
                args.fault,
                address=args.address,
                light_type=args.light_type,
                motor_type=args.motor_type,
            )
            report = replay(bus, frames)
        else:
            with can.LogReader(args.trace) as reader:
                report = replay(bus, list(reader), allow_commands=args.allow_commands)
        for msg in bus.planned:
            print(msg)
        print(report)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return _run(_parser().parse_args(argv))
    except HarnessRefused as refused:
        print(f"refused: {refused}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
