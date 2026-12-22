"""The interface must be proven safe before it is used: kernel settings, mode and lock.

``parse_link_message`` is fed messages built here from the kernel headers, so a wrong
constant in the module does not also make the test wrong.
"""

from __future__ import annotations

import asyncio
import errno
import struct
import sys
import time
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import can
import pytest
from camp_tender.drivers import ids_can
from camp_tender.drivers.ids_can import (
    CanLinkError,
    CanState,
    IdsCanDriver,
    InterfaceLock,
    LinkInfo,
    LinkModeError,
    LockHeldError,
    SocketCanBus,
    TransmitBlockedError,
    check_link,
    parse_link_message,
)
from camp_tender.protocol.ids_can_codec import NodeInventory

from tests.helpers.fakes import FakeClock, until
from tests.helpers.gate import Rig


def attribute(kind: int, payload: bytes) -> bytes:
    length = 4 + len(payload)
    return struct.pack("=HH", length, kind) + payload + bytes(-length % 4)


def link_message(
    *,
    kind: bytes | None = b"can",
    up: bool = True,
    bitrate: int | None = 250_000,
    ctrlmode: int | None = 0x02,  # CAN_CTRLMODE_LISTENONLY
    restart_ms: int | None = 0,
    state: int | None = 0,  # CAN_STATE_ERROR_ACTIVE
) -> bytes:
    """An RTM_NEWLINK message as the kernel writes one. None leaves an attribute out."""
    data = b""
    if bitrate is not None:
        data += attribute(1, struct.pack("=8I", bitrate, *[0] * 7))  # IFLA_CAN_BITTIMING
    if state is not None:
        data += attribute(4, struct.pack("=I", state))  # IFLA_CAN_STATE
    if ctrlmode is not None:
        data += attribute(5, struct.pack("=II", 0xFFFF, ctrlmode))  # {mask, flags}
    if restart_ms is not None:
        data += attribute(6, struct.pack("=I", restart_ms))  # IFLA_CAN_RESTART_MS
    info = b"" if kind is None else attribute(1, kind + b"\0") + attribute(2, data)
    body = struct.pack("=BxHiII", 0, 280, 3, int(up), 0)  # ARPHRD_CAN, IFF_UP
    body += attribute(3, b"can0\0") + attribute(18, info)  # IFLA_IFNAME, IFLA_LINKINFO
    return struct.pack("=IHHII", 16 + len(body), 16, 0, 1, 0) + body


def check(link: LinkInfo | None, *, listen_only: bool = True) -> None:
    check_link(link, "can0", listen_only=listen_only, kernel_listen_only=listen_only)


# --- what the kernel says ---


def test_a_correctly_configured_link_is_accepted() -> None:
    info = parse_link_message(link_message())
    assert info == LinkInfo("can", True, True, 250_000, 0, CanState.ACTIVE)
    check(info)


@pytest.mark.parametrize(
    "message",
    [
        {"ctrlmode": 0},
        {"ctrlmode": 0x01},  # loopback, which is a different bit
        {"ctrlmode": None},
        {"bitrate": 500_000},
        {"bitrate": None},
        {"restart_ms": 100},
        {"restart_ms": None},
        {"kind": b"slcan"},
        {"kind": None},
    ],
    ids=str,
)
def test_wrong_or_unknown_settings_are_refused(message: dict[str, Any]) -> None:
    with pytest.raises(LinkModeError):
        check(parse_link_message(link_message(**message)))


@pytest.mark.parametrize("message", [{"up": False}, {"state": 3}, {"state": 4}, {"state": None}])
def test_a_link_that_is_down_or_bus_off_is_refused(message: dict[str, Any]) -> None:
    with pytest.raises(CanLinkError):
        check(parse_link_message(link_message(**message)))


def test_a_link_that_cannot_be_read_is_refused() -> None:
    with pytest.raises(LinkModeError):
        check(None)


def test_damaged_messages_never_look_like_a_safe_link() -> None:
    whole = link_message()
    not_a_link = struct.pack("=IHHII", len(whole), 2, 0, 1, 0) + whole[16:]
    for message in [whole[:length] for length in range(len(whole))] + [not_a_link]:
        with pytest.raises((ValueError, LinkModeError, CanLinkError)):
            check(parse_link_message(message))


# --- transmit on real hardware ---


@pytest.mark.parametrize(
    "link",
    [
        parse_link_message(link_message()),
        parse_link_message(link_message(ctrlmode=0)),
        parse_link_message(link_message(kind=b"slcan")),
        parse_link_message(link_message(kind=None)),
        None,
    ],
    ids=["listen-only", "normal", "slcan", "unknown", "unreadable"],
)
def test_transmit_is_blocked_on_anything_but_vcan_and_says_why(link: LinkInfo | None) -> None:
    """The mcp251x driver has no one-shot mode, so an un-ACKed frame is retried for ever."""
    with pytest.raises(TransmitBlockedError) as caught:
        check(link, listen_only=False)
    said = str(caught.value).lower()
    assert "unacknowledged" in said
    assert "retried" in said
    assert "one attempt" in said


def test_vcan_has_no_controller_and_so_nothing_to_check() -> None:
    vcan = parse_link_message(
        link_message(kind=b"vcan", bitrate=None, ctrlmode=None, restart_ms=None, state=None)
    )
    check(vcan)
    check(vcan, listen_only=False)


async def test_an_encoder_does_not_unblock_a_real_interface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Everything is wired for transmit, on a normal-mode can0. The driver must still refuse."""
    import can.interfaces.socketcan as socketcan

    class Socket:
        closed = 0

        def __init__(self, **_: object) -> None:
            self.socket = self

        def setsockopt(self, *_: object) -> None: ...

        def send(self, *_: object, **__: object) -> None:
            raise AssertionError("transmitted")

        def shutdown(self) -> None:
            Socket.closed += 1

    class Encoder:
        def encode(self, *_: object) -> Any:
            raise AssertionError("asked for a frame")

    normal_mode = parse_link_message(link_message(ctrlmode=0))
    monkeypatch.setattr(ids_can, "read_link", lambda interface: normal_mode)
    monkeypatch.setattr(socketcan, "SocketcanBus", Socket)
    monkeypatch.setattr(sys, "platform", "linux")

    rig = Rig(link=False)
    links: list[bool] = []
    driver = IdsCanDriver(
        bus_factory=lambda: SocketCanBus("can0", listen_only=False),
        inventory=rig.inventory,  # type: ignore[arg-type]
        gatekeeper=rig.gate,
        sink=lambda sample: None,
        on_link=lambda source, up: links.append(up),
        lock_path=tmp_path / "can0.lock",
        listen_only=False,
        encoder=Encoder(),
    )
    with pytest.raises(TransmitBlockedError):
        await asyncio.wait_for(driver.run(), 5)
    assert Socket.closed == 1
    assert links == []
    assert not driver.can_transmit
    assert rig.gate.fault_latched
    rig.gate.link_up()
    assert rig.gate.inhibited, "a later connection must not clear it"


# --- the SocketCAN adapter, on a kernel that this file plays ---


class Kernel:
    """Answers netlink requests, and stands in for python-can's socketcan bus."""

    def __init__(self) -> None:
        self.answers: list[bytes | Exception] = []
        """What to say to the next reads. After that, a correctly configured can0."""
        self.reads = 0
        self.received: list[can.Message | None] = []
        self.on_recv = lambda timeout: time.sleep(0.001)

    # The netlink socket.
    def __call__(self, *_: object) -> Kernel:
        return self

    def __enter__(self) -> Kernel:
        return self

    def __exit__(self, *_: object) -> None: ...
    def settimeout(self, _: float) -> None: ...

    def send(self, data: bytes) -> int:
        return len(data)

    def recv(self, size_or_timeout: float) -> Any:
        if size_or_timeout > 1000:
            self.reads += 1
            answer = self.answers.pop(0) if self.answers else link_message()
            if isinstance(answer, Exception):
                raise answer
            return answer
        self.on_recv(size_or_timeout)
        return self.received.pop(0) if self.received else None

    # The CAN bus.
    @property
    def socket(self) -> Kernel:
        return self

    def setsockopt(self, *_: object) -> None: ...

    def getsockopt(self, *_: object) -> bytes:
        return bytes(36)

    def shutdown(self) -> None: ...


@pytest.fixture
def kernel(monkeypatch: pytest.MonkeyPatch) -> Kernel:
    import can.interfaces.socketcan as socketcan

    kernel = Kernel()
    monkeypatch.setattr(
        ids_can,
        "socket",
        SimpleNamespace(AF_NETLINK=16, SOCK_RAW=3, SOL_SOCKET=1, SO_RCVBUF=8, socket=kernel),
    )
    monkeypatch.setattr(socketcan, "SocketcanBus", lambda **_: kernel)
    monkeypatch.setattr(sys, "platform", "linux")
    return kernel


def test_frames_that_waited_in_the_kernel_count_as_old(kernel: Kernel, clock: FakeClock) -> None:
    """After a stall, a node that has since gone must not look as if it had just spoken."""
    opened = clock.now
    bus = SocketCanBus("can0", clock=clock)
    frame = can.Message(arbitration_id=0x240, is_extended_id=False, data=bytes(8))

    def receive(waiting: can.Message | None) -> float | None:
        kernel.received = [waiting]
        found = bus.recv(0.0)
        return None if found is None else found.rx_monotonic

    clock.advance(5.0)
    assert receive(frame) == opened, "never seen empty, so it may be as old as the socket"

    clock.advance(1.0)
    empty = clock.now
    kernel.on_recv = lambda timeout: clock.advance(0.5)  # recv itself takes time
    assert receive(None) is None
    clock.advance(60.0)  # this process stalls
    assert receive(frame) == empty
    assert receive(frame) == empty, "the rest of the backlog is no fresher"
    empty = clock.now
    assert receive(None) is None
    assert receive(frame) == empty


REFUSAL = struct.pack("=IHHII", 36, 2, 0, 1, 0) + struct.pack("=i", -errno.EBUSY) + bytes(16)


@pytest.mark.parametrize("nth_read", [1, 2, 3], ids=["first", "after opening", "while running"])
@pytest.mark.parametrize(
    "failure",
    [TimeoutError("timed out"), OSError(errno.ENOBUFS, "no buffer"), REFUSAL, b"", b"nonsense"],
    ids=["timeout", "no buffer", "kernel error", "empty", "garbage"],
)
async def test_one_failed_read_of_the_link_is_retried(
    kernel: Kernel, tmp_path: Path, nth_read: int, failure: bytes | Exception
) -> None:
    """Latching here would leave the gateway inhibited until someone came to look."""
    kernel.answers = [*[link_message()] * (nth_read - 1), failure]
    rig = Rig(link=False)
    links: list[bool] = []
    driver = IdsCanDriver(
        bus_factory=lambda: SocketCanBus("can0"),
        inventory=NodeInventory(),
        gatekeeper=rig.gate,
        sink=lambda sample: None,
        on_link=lambda source, up: links.append(up),
        lock_path=tmp_path / "can0.lock",
        reconnect_delay_s=0.0,
    )
    task = asyncio.create_task(driver.run())
    try:
        wanted = [True] if nth_read < 3 else [True, False, True]
        await until(lambda: task.done() or (kernel.reads > nth_read + 3 and links == wanted))
        assert not task.done()
        assert driver.connected
        assert not rig.gate.inhibited
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


# --- the lock ---


def test_lock_excludes_and_is_reusable(tmp_path: Path) -> None:
    first, second = (InterfaceLock(tmp_path / "can0.lock") for _ in range(2))
    first.acquire()
    with pytest.raises(LockHeldError):
        second.acquire()
    first.release()
    second.acquire()
    second.release()
