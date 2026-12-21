"""The single owner of the coach CAN interface.

Receiving feeds the node inventory. Transmitting is refused in this release: see
``TRANSMIT_BLOCKER``. The code after that refusal exists so that its ordering rules can be
tested on fake buses and on vcan before any hardware depends on them.

Threading: once ``run`` starts, one worker thread does everything that touches the bus, so
receiving never blocks the event loop. A transmit is a job on that same thread. It empties
the receive queue into the inventory, redeems the command and sends, with no ``await`` and
no other bus work in between. A frame that arrives after the queue was found empty can
still be missed; the window is microseconds and userspace cannot close it.

What userspace cannot do: ``flush_tx`` and closing the socket do not recall a frame the
kernel has accepted. The Linux mcp251x driver offers no single-attempt mode, so the MCP2515
retries an unacknowledged frame without limit. A light command sent while the bus tap is
loose could go out on reconnection, long after its 2 s lifetime. Only taking the link down
stops it. That needs NET_ADMIN on the host, which this process does not have. It is an open
M5 blocker, and nothing here may assume the controller will try only once.

``restart-ms 0`` is required so that after a bus-off a person or a host unit restarts the
interface, never the kernel on its own.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import socket
import struct
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from camp_tender.drivers.base import LinkSink, SampleSink
from camp_tender.gatekeeper import AuthorizedCommand, Gatekeeper
from camp_tender.models import CommandDenied, DenyReason, Source
from camp_tender.protocol.ids_can_codec import (
    CanFrame,
    CommandEncoder,
    FrameNotTransmittableError,
    NodeInventory,
    UnverifiedEncoder,
    assert_transmittable,
    decode_directed,
)

log = logging.getLogger(__name__)

BITRATE = 250_000
"""IDS-CAN.md, "The system". # VERIFY_FROM_M3_CAPTURE"""

TRANSMIT_BLOCKER = (
    "transmit on a real CAN interface is blocked by two open M5 items, and both must be "
    "solved: (1) the mcp251x driver cannot limit a frame to one attempt, so an "
    "unacknowledged command is retried without limit and could reach the coach long after "
    "its 2 s lifetime, and only taking the link down on the host stops it; (2) any process "
    "in the same network namespace can send on the interface, past the gatekeeper"
)
"""Why listen-only is the only mode allowed on real hardware. Fixing one item is not enough.

Item 2: a raw CAN socket needs no capability, and the lock file stops only programs that
take it. Containers on the host network, Home Assistant included, share the interface.
Today the controller's listen-only mode stops them all. TODO(M5): before can0 ever leaves
listen-only, move it into a network namespace that only the gateway has, and prove on the
bench that a process outside it cannot open can0.
"""

RECV_TIMEOUT_S = 0.05
LOG_REMINDER_S = 600.0
"""An unchanged link failure is logged again only this often, to spare the SD card."""

_BATCH_FRAMES = 256
_DRAIN_LIMIT = 4096
_RX_BUFFER_BYTES = 1 << 20

# linux/can/error.h
_ERR_CONTROLLER = 0x004
_ERR_BUS_OFF = 0x040
_ERR_RESTARTED = 0x100
_ERR_CONTROLLER_RX_OVERFLOW = 0x01


class CanLinkError(Exception):
    """The interface is missing, down or failing. Receiving may retry later."""


class BusOffError(CanLinkError):
    """The controller left the bus. Latches a fault that only an operator clears."""


class LinkModeError(Exception):
    """The interface is set up wrongly, and retrying cannot help.

    The CAN driver stops for good and latches the inhibit. The rest of the gateway stays
    up, because restarting the process would clear the latch.
    """


class TransmitBlockedError(LinkModeError):
    """Something asked for transmit on a real interface. See ``TRANSMIT_BLOCKER``."""


class ListenOnlyError(Exception):
    """A command reached a driver that is not allowed to transmit."""


class LockHeldError(Exception):
    """Another process owns this CAN interface."""


class CanState(StrEnum):
    ACTIVE = "active"
    PASSIVE = "passive"
    BUS_OFF = "bus_off"
    STOPPED = "stopped"


class CanBus(Protocol):
    """What the driver needs from a CAN library. Used from one thread at a time.

    An implementation that buffers frames also has an ``rx_dropped`` attribute: how many
    were lost between the controller and this process since it was opened, or None if that
    is unknown. Leaving the attribute out states that there is no such buffer.
    """

    def recv(self, timeout: float) -> CanFrame | None: ...
    def send(self, frame: CanFrame) -> None: ...
    def flush_tx(self) -> None: ...
    def shutdown(self) -> None: ...
    @property
    def state(self) -> CanState: ...


# --- Link settings, read from the kernel over netlink ---------------------------------
# Netlink rather than the ``ip`` command: slim images do not have it, and reading needs no
# privilege. Numbers are from linux/netlink.h, linux/rtnetlink.h, linux/if_link.h and
# linux/can/netlink.h.

_NLMSG_ERROR = 2
_RTM_NEWLINK = 16
_RTM_GETLINK = 18
_NLM_F_REQUEST = 1
_IFF_UP = 1
_IFLA_IFNAME = 3
_IFLA_LINKINFO = 18
_IFLA_INFO_KIND = 1
_IFLA_INFO_DATA = 2
_IFLA_CAN_BITTIMING = 1
_IFLA_CAN_STATE = 4
_IFLA_CAN_CTRLMODE = 5
_IFLA_CAN_RESTART_MS = 6
_CTRLMODE_LISTENONLY = 0x02
_CAN_STATES = {
    0: CanState.ACTIVE,
    1: CanState.ACTIVE,  # error-warning
    2: CanState.PASSIVE,
    3: CanState.BUS_OFF,
    4: CanState.STOPPED,
    5: CanState.STOPPED,  # sleeping
}
_NLMSGHDR = struct.Struct("=IHHII")
_IFINFOMSG = struct.Struct("=BxHiII")


@dataclass(frozen=True, slots=True)
class LinkInfo:
    """What the kernel says about an interface. None means it did not say."""

    kind: str | None
    up: bool
    listen_only: bool | None = None
    bitrate: int | None = None
    restart_ms: int | None = None
    state: CanState | None = None


def _attributes(data: bytes) -> Iterator[tuple[int, bytes]]:
    offset = 0
    while offset + 4 <= len(data):
        length, kind = struct.unpack_from("=HH", data, offset)
        if length < 4 or offset + length > len(data):
            raise ValueError("malformed netlink attribute")
        yield kind & 0x3FFF, data[offset + 4 : offset + length]
        offset += (length + 3) & ~3


def _u32(data: bytes | None, index: int = 0) -> int | None:
    if data is None or len(data) < 4 * (index + 1):
        return None
    value: int = struct.unpack_from("=I", data, 4 * index)[0]
    return value


def parse_link_message(message: bytes) -> LinkInfo:
    """Parse one RTM_NEWLINK message. Raises ValueError on anything else."""
    header = _NLMSGHDR.size + _IFINFOMSG.size
    if len(message) < header:
        raise ValueError("short netlink message")
    length, kind, *_ = _NLMSGHDR.unpack_from(message)
    if kind != _RTM_NEWLINK or not header <= length <= len(message):
        raise ValueError("not a link message")
    flags = _IFINFOMSG.unpack_from(message, _NLMSGHDR.size)[3]
    link = dict(_attributes(message[header:length]))
    info = dict(_attributes(link.get(_IFLA_LINKINFO, b"")))
    can = dict(_attributes(info.get(_IFLA_INFO_DATA, b"")))
    name = info.get(_IFLA_INFO_KIND)
    mode = _u32(can.get(_IFLA_CAN_CTRLMODE), 1)  # struct can_ctrlmode {mask, flags}
    state = _u32(can.get(_IFLA_CAN_STATE))
    return LinkInfo(
        kind=name.rstrip(b"\0").decode("ascii", "replace") if name else None,
        up=bool(flags & _IFF_UP),
        listen_only=None if mode is None else bool(mode & _CTRLMODE_LISTENONLY),
        bitrate=_u32(can.get(_IFLA_CAN_BITTIMING)),
        restart_ms=_u32(can.get(_IFLA_CAN_RESTART_MS)),
        state=None if state is None else _CAN_STATES.get(state),
    )


def read_link(interface: str) -> LinkInfo | None:
    """Ask the kernel about an interface. None only on a platform without netlink.

    Raises ``CanLinkError`` if the interface does not exist or the kernel gave no usable
    answer. That may pass, so the caller can retry; it must not use the interface meanwhile.
    """
    family: Any = getattr(socket, "AF_NETLINK", None)
    if family is None:
        return None
    name = interface.encode() + b"\0"
    attribute = struct.pack("=HH", 4 + len(name), _IFLA_IFNAME) + name
    body = _IFINFOMSG.pack(0, 0, 0, 0, 0) + attribute + b"\0" * (-len(attribute) % 4)
    request = _NLMSGHDR.pack(_NLMSGHDR.size + len(body), _RTM_GETLINK, _NLM_F_REQUEST, 1, 0)
    try:
        with socket.socket(family, socket.SOCK_RAW, 0) as netlink:
            netlink.settimeout(1.0)
            netlink.send(request + body)
            message = netlink.recv(1 << 16)
        if len(message) >= 20 and _NLMSGHDR.unpack_from(message)[1] == _NLMSG_ERROR:
            code = -struct.unpack_from("=i", message, _NLMSGHDR.size)[0]
            if code == errno.ENODEV:
                raise CanLinkError(f"no interface named {interface}")
            raise OSError(code, os.strerror(code))
        return parse_link_message(message)
    except (OSError, ValueError) as exc:
        raise CanLinkError(f"cannot read the link settings of {interface}: {exc}") from exc


def check_link(
    info: LinkInfo | None, interface: str, *, listen_only: bool, kernel_listen_only: bool
) -> None:
    """Refuse to use an interface unless the kernel confirms how it is set up.

    vcan has no controller and so no mode to check. For anything else, not knowing is a
    failure: listening without listen-only acknowledges frames on the coach bus.
    """
    if info is None or info.kind != "vcan":
        if not listen_only:
            raise TransmitBlockedError(f"{interface}: {TRANSMIT_BLOCKER}")
        if info is None or info.kind != "can":
            raise LinkModeError(f"{interface}: cannot confirm that this is a CAN interface")
    if not info.up:
        raise CanLinkError(f"{interface} is down")
    if info.kind == "vcan":
        return
    if info.listen_only is None:
        raise LinkModeError(f"{interface}: the kernel did not report the listen-only mode")
    if info.listen_only is not kernel_listen_only:
        want, have = ("on", "off") if kernel_listen_only else ("off", "on")
        raise LinkModeError(
            f"{interface}: listen-only is {have} but must be {want}; fix the host interface setup"
        )
    if info.bitrate != BITRATE:
        raise LinkModeError(f"{interface}: bitrate is {info.bitrate}, expected {BITRATE}")
    if info.restart_ms != 0:
        raise LinkModeError(f"{interface}: restart-ms is {info.restart_ms}, must be 0")
    if info.state in (None, CanState.BUS_OFF, CanState.STOPPED):
        raise CanLinkError(f"{interface}: controller state is {info.state}")


class SocketCanBus:
    """``CanBus`` on a Linux SocketCAN interface, through python-can.

    The socket is opened before the mode is checked. Changing the mode needs the link to
    go down first, which makes the next ``recv`` fail, so the check cannot go stale.

    SocketCAN has no receive-only socket. With ``listen_only`` this class refuses to send,
    and on real hardware the controller's own listen-only mode is what makes sending
    impossible for every program on the host.
    """

    def __init__(
        self,
        interface: str,
        *,
        listen_only: bool = True,
        kernel_listen_only: bool | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``kernel_listen_only`` is the controller mode to insist on. It defaults to
        ``listen_only``; only a bench capture has a reason to set it to False."""
        expected = listen_only if kernel_listen_only is None else kernel_listen_only
        self._interface = interface
        self._listen_only = listen_only
        self._clock = clock
        self._queue_empty_at = clock()
        if not sys.platform.startswith("linux"):
            check_link(None, interface, listen_only=listen_only, kernel_listen_only=expected)
        read_link(interface)  # A missing interface gets a clear error before python-can's.

        # Imported here so that this module loads without a CAN stack.
        import can
        from can.interfaces.socketcan import SocketcanBus

        self._can = can
        try:
            self._bus = SocketcanBus(channel=interface)
        except (OSError, can.CanError) as exc:
            raise CanLinkError(f"cannot open {interface}: {exc}") from exc
        try:
            check_link(
                read_link(interface),
                interface,
                listen_only=listen_only,
                kernel_listen_only=expected,
            )
            self._bus.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, _RX_BUFFER_BYTES)
        except BaseException:
            self._bus.shutdown()
            raise

    def recv(self, timeout: float) -> CanFrame | None:
        """Return the next frame, or None if there was none for ``timeout`` seconds.

        ``rx_monotonic`` is when the queue was last known to be empty, the earliest moment
        the frame can have arrived. If this process stalls, frames that waited in the
        kernel therefore count as old instead of looking fresh.
        """
        started = self._clock()
        try:
            message = self._bus.recv(timeout)
        except (OSError, self._can.CanError) as exc:
            raise CanLinkError(f"{self._interface}: {exc}") from exc
        if message is None:
            self._queue_empty_at = started
            return None
        return CanFrame(
            arbitration_id=message.arbitration_id,
            is_extended=message.is_extended_id,
            data=bytes(message.data),
            rx_monotonic=self._queue_empty_at,
            is_error=message.is_error_frame,
            is_remote=message.is_remote_frame,
            host_timestamp=message.timestamp,
        )

    def send(self, frame: CanFrame) -> None:
        if self._listen_only:
            raise ListenOnlyError(f"{self._interface} is open for receiving only")
        assert_transmittable(frame)
        message = self._can.Message(
            arbitration_id=frame.arbitration_id, is_extended_id=True, data=frame.data
        )
        try:
            self._bus.send(message, timeout=0)
        except (OSError, self._can.CanError) as exc:
            raise CanLinkError(f"{self._interface}: {exc}") from exc

    def flush_tx(self) -> None:
        """Does nothing, because nothing here can.

        This class queues nothing itself. A frame the kernel has accepted stays in the
        interface queue or in the controller, which retries it without limit until some
        node acknowledges it. Only taking the link down on the host stops that.
        """

    def shutdown(self) -> None:
        self._bus.shutdown()

    @property
    def state(self) -> CanState:
        info = read_link(self._interface)
        if info is None:
            raise CanLinkError(f"cannot read the state of {self._interface}")
        if not info.up:
            return CanState.STOPPED
        if info.kind == "vcan":
            return CanState.ACTIVE
        return info.state or CanState.STOPPED

    @property
    def rx_dropped(self) -> int | None:
        """Frames the kernel dropped because this socket's buffer was full.

        None if the kernel does not say, which is not the same as no loss.
        """
        so_meminfo, drops_index = 55, 8  # asm-generic/socket.h, linux/sock_diag.h
        try:
            raw = self._bus.socket.getsockopt(socket.SOL_SOCKET, so_meminfo, 9 * 4)
        except OSError:
            return None
        return _u32(raw, drops_index)


class InterfaceLock:
    """An exclusive OS lock on a file. The OS releases it if the process dies.

    It only excludes programs that use the same file, so the gateway container and
    anything run on the host must see one shared path. Any other program can still open the
    interface and send: see ``TRANSMIT_BLOCKER``. The file is never deleted: removing
    it would let two processes hold locks on two different files with one name.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            raise LockHeldError(f"{self._path} is already locked by this object")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            raise LockHeldError(f"cannot open the lock file {self._path}: {exc}") from exc
        try:
            _lock_fd(fd)
        except OSError as exc:
            os.close(fd)
            raise LockHeldError(f"another process holds {self._path}") from exc
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


if sys.platform == "win32":
    import msvcrt

    def _lock_fd(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
else:
    import fcntl

    def _lock_fd(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


class IdsCanDriver:
    """Owns the bus for the life of ``run``. Implements both driver protocols.

    M0 decodes announcements only, so ``sink`` receives no samples yet. TODO(M3): decode
    DEVICE_STATUS once a capture confirms its layout.

    ``settle_s`` is how long the bus must have been heard without a gap before anything is
    sent. Straight after a connect or a lost frame, a light's announcement may have been
    seen while that of a motor claiming the same address has not.
    """

    source: Source = Source.IDS_CAN

    def __init__(
        self,
        *,
        bus_factory: Callable[[], CanBus],
        inventory: NodeInventory,
        gatekeeper: Gatekeeper,
        sink: SampleSink,
        on_link: LinkSink,
        lock_path: Path,
        listen_only: bool = True,
        encoder: CommandEncoder | None = None,
        clock: Callable[[], float] = time.monotonic,
        reconnect_delay_s: float = 1.0,
        settle_s: float = 3.0,
    ) -> None:
        self._bus_factory = bus_factory
        self._inventory = inventory
        self._gatekeeper = gatekeeper
        self._sink = sink
        self._on_link = on_link
        self._lock = InterfaceLock(lock_path)
        self._listen_only = listen_only
        self._encoder: CommandEncoder = encoder or UnverifiedEncoder()
        self._clock = clock
        self._reconnect_delay_s = reconnect_delay_s
        self._settle_s = settle_s

        self._worker: ThreadPoolExecutor | None = None
        self._bus: CanBus | None = None
        self._heard_since = 0.0
        self._error_overruns = 0
        self._dropped_before = 0
        self._dropped_now = 0
        self._drops_unknown = False
        self._error_frames = 0
        self._logged_failure: tuple[str, float] | None = None

    @property
    def connected(self) -> bool:
        return self._bus is not None

    @property
    def can_transmit(self) -> bool:
        return (
            not self._listen_only
            and self.connected
            and not self._gatekeeper.inhibited
            and not isinstance(self._encoder, UnverifiedEncoder)
        )

    @property
    def rx_overruns(self) -> int | None:
        """Overrun reports from the controller plus frames dropped at the socket.

        None once the socket count has been unavailable, since the total is then unknown.
        """
        if self._drops_unknown:
            return None
        return self._error_overruns + self._dropped_before + self._dropped_now

    @property
    def error_frames(self) -> int:
        return self._error_frames

    async def run(self) -> None:
        """Receive until cancelled, reopening the bus after a loss. Never resends.

        Raises ``LockHeldError`` or ``LinkModeError`` when using the bus would be unsafe.
        ``LinkModeError`` also latches the inhibit first. The caller must not run it again.
        """
        if self._worker is not None:
            raise RuntimeError("already running")
        self._lock.acquire()
        worker = self._worker = ThreadPoolExecutor(1, thread_name_prefix="can")
        loop = asyncio.get_running_loop()
        try:
            while True:
                try:
                    await loop.run_in_executor(worker, self._open)
                except LinkModeError as exc:
                    self._gatekeeper.inhibit(f"CAN driver stopped: {exc}")
                    raise
                except Exception as exc:
                    self._log_unavailable(str(exc))
                else:
                    self._logged_failure = None
                    log.info("CAN link up")
                    self._on_link(self.source, True)
                    try:
                        while True:
                            await loop.run_in_executor(worker, self._receive_batch)
                    except Exception as exc:
                        log.warning("CAN link lost: %s", exc)
                    finally:
                        self._on_link(self.source, False)
                await asyncio.sleep(self._reconnect_delay_s)
        finally:
            self._worker = None
            # Queued on the worker so that it runs after any job in progress, and
            # shielded so that a second cancellation cannot skip it.
            closing = loop.run_in_executor(worker, self._stop)
            worker.shutdown(wait=False)
            await asyncio.shield(closing)

    async def execute(self, command: AuthorizedCommand) -> None:
        """Redeem and transmit once, or raise. Cancelling cannot recall a sent frame."""
        if self._listen_only:
            raise ListenOnlyError("the CAN driver is listen-only")
        worker = self._worker
        if worker is None or self._bus is None:
            raise CanLinkError("the CAN link is down")
        await asyncio.get_running_loop().run_in_executor(worker, self._transmit, command)

    def _log_unavailable(self, reason: str) -> None:
        """Log a failed open when its reason changes, and otherwise only as a reminder."""
        now = self._clock()
        if self._logged_failure is not None:
            logged_reason, logged_at = self._logged_failure
            if reason == logged_reason and now - logged_at < LOG_REMINDER_S:
                return
        self._logged_failure = (reason, now)
        log.warning("CAN link unavailable, still retrying: %s", reason)

    # Everything below runs on the worker thread.

    def _open(self) -> None:
        bus = self._bus_factory()
        # What was at an address before the gap says nothing about what is there now.
        self._inventory.reset()
        self._heard_since = self._clock()
        self._bus = bus
        self._gatekeeper.link_up()

    def _stop(self) -> None:
        try:
            self._close("gateway stopping")
        finally:
            self._lock.release()

    def _close(self, reason: str) -> None:
        self._gatekeeper.link_down(reason)
        bus, self._bus = self._bus, None
        if bus is None:
            return
        self._dropped_before += self._dropped_now
        self._dropped_now = 0
        for step in (bus.flush_tx, bus.shutdown):
            try:
                step()
            except Exception:
                log.exception("closing the CAN bus")

    def _fail(self, exc: Exception) -> None:
        """Stop using the bus. A bus-off also latches a fault that reconnecting keeps."""
        if isinstance(exc, BusOffError):
            self._gatekeeper.inhibit(str(exc))
        self._close(str(exc) or type(exc).__name__)

    def _receive_batch(self) -> None:
        bus = self._bus
        if bus is None:
            raise CanLinkError("closed after a transmit failure")
        try:
            self._check_state(bus)
            frame = bus.recv(RECV_TIMEOUT_S)
            if frame is not None:
                self._dispatch(frame)
                self._drain(bus, _BATCH_FRAMES)
            self._count_dropped(bus)
        except Exception as exc:
            self._fail(exc)
            raise

    def _transmit(self, command: AuthorizedCommand) -> None:
        bus = self._bus
        if bus is None:
            raise CanLinkError("the CAN link is down")
        try:
            self._check_state(bus)
            drained = self._drain(bus, _DRAIN_LIMIT)
            self._count_dropped(bus)
        except Exception as exc:
            self._fail(exc)
            raise CanLinkError(f"nothing sent: {exc}") from exc
        if not drained:
            raise CommandDenied(DenyReason.INHIBITED, "received frames are still waiting")
        if self._clock() - self._heard_since < self._settle_s:
            raise CommandDenied(
                DenyReason.INHIBITED, "bus not heard for long enough since a connect or loss"
            )

        # From here to the send: no await, no other bus work.
        node = self._gatekeeper.redeem(command)
        frame = self._encoder.encode(node, command.action, command.brightness)
        try:
            assert_transmittable(frame)
            header = decode_directed(frame)
            if header is None or header.target != node.address:
                raise FrameNotTransmittableError("the frame is not addressed to the redeemed node")
        except FrameNotTransmittableError as exc:
            self._gatekeeper.inhibit(f"the encoder produced a forbidden frame: {exc}")
            raise
        try:
            bus.send(frame)
        except Exception as exc:
            # The frame may or may not have gone out, so a person has to look.
            self._gatekeeper.inhibit(f"transmit failed: {exc}")
            self._fail(exc)
            raise CanLinkError(f"transmit failed, outcome unknown: {exc}") from exc

    def _drain(self, bus: CanBus, limit: int) -> bool:
        """Dispatch waiting frames. True only if the queue was seen empty."""
        for _ in range(limit):
            frame = bus.recv(0.0)
            if frame is None:
                return True
            self._dispatch(frame)
        return False

    def _dispatch(self, frame: CanFrame) -> None:
        if not frame.is_error:
            self._inventory.observe(frame)
            return
        self._error_frames += 1
        error = frame.arbitration_id
        if error & (_ERR_BUS_OFF | _ERR_RESTARTED):
            raise BusOffError("CAN controller went bus-off")
        if (
            error & _ERR_CONTROLLER
            and len(frame.data) > 1
            and frame.data[1] & _ERR_CONTROLLER_RX_OVERFLOW
        ):
            self._error_overruns += 1
            self._note_loss("controller receive overrun")

    def _count_dropped(self, bus: CanBus) -> None:
        dropped: int | None = getattr(bus, "rx_dropped", 0)
        if dropped is None:
            # Loss can no longer be ruled out, so this also keeps transmit refused.
            self._heard_since = self._clock()
            if not self._drops_unknown:
                self._drops_unknown = True
                log.warning("the kernel does not report dropped CAN frames")
            return
        if dropped != self._dropped_now:
            self._dropped_now = dropped
            self._note_loss("socket receive buffer overflow")

    def _note_loss(self, what: str) -> None:
        self._heard_since = self._clock()
        log.warning("CAN frames lost: %s (total %s)", what, self.rx_overruns)

    @staticmethod
    def _check_state(bus: CanBus) -> None:
        state = bus.state
        if state == CanState.BUS_OFF:
            raise BusOffError("CAN controller is bus-off")
        if state == CanState.STOPPED:
            raise CanLinkError("CAN interface is down")
