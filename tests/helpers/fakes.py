"""Clock, bus and frame fakes."""

from __future__ import annotations

import asyncio
import queue
from collections.abc import Callable
from typing import Any

from camp_tender.drivers.ids_can import CanState
from camp_tender.protocol.ids_can_codec import CanFrame


class FakeClock:
    """A monotonic clock a test moves by hand."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeBus:
    """A ``CanBus`` that records everything done to it. Safe to use from the driver's thread."""

    def __init__(self) -> None:
        self.incoming: queue.Queue[CanFrame | Exception] = queue.Queue()
        self.log: list[str] = []
        self.sent: list[CanFrame] = []
        self.send_error: Exception | None = None
        self.state = CanState.ACTIVE
        self.rx_dropped: int | None = 0

    def recv(self, timeout: float) -> CanFrame | None:
        try:
            # Waits like a real bus would, but briefly: no test depends on how long.
            item = self.incoming.get(block=timeout > 0, timeout=min(timeout, 0.002) or None)
        except queue.Empty:
            return None
        if isinstance(item, Exception):
            raise item
        return item

    def send(self, frame: CanFrame) -> None:
        self.log.append("send")
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(frame)

    def flush_tx(self) -> None:
        self.log.append("flush")

    def shutdown(self) -> None:
        self.log.append("shutdown")


async def until(condition: Callable[[], Any], what: str = "condition") -> None:
    """Let other tasks and the driver thread run until something is true."""
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 - half of what is awaited runs in a thread
            # A pause, not 0: a condition that takes a lock can keep that thread waiting for
            # seconds if it is asked without end (measured with 31 nodes on vcan0).
            await asyncio.sleep(0.001)
    assert condition(), what


class Pacer:
    """An injected ``sleep`` that the test releases, moving the clock as it does."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.waiting: list[tuple[float, asyncio.Future[None]]] = []
        self.asked: list[float] = []

    async def __call__(self, seconds: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.asked.append(seconds)
        self.waiting.append((seconds, future))
        await future

    async def step(self) -> float:
        """Finish the oldest sleep and return how long it was."""
        await until(lambda: any(not f.done() for _, f in self.waiting), "something is sleeping")
        self.waiting = [(s, f) for s, f in self.waiting if not f.done()]
        seconds, future = self.waiting.pop(0)
        self.clock.advance(seconds)
        future.set_result(None)
        await asyncio.sleep(0)
        return seconds


# --- frames, built from the IDS-CAN notes and not with the codec under test ---
# VERIFY_FROM_M3_CAPTURE: the layout comes from a Grand Design coach, not a G3250.


def announce(
    address: int,
    device_type: int,
    *,
    at: float,
    product_id: int = 0x1234,
    product_instance: int = 0,
    function_name: int = 0x0042,
    instances: int = 0x01,
) -> CanFrame:
    """A DEVICE_ID broadcast."""
    data = (
        product_id.to_bytes(2, "big")
        + bytes([product_instance, device_type])
        + function_name.to_bytes(2, "big")
        + bytes([instances, 0])
    )
    return CanFrame(arbitration_id=0x200 | address, is_extended=False, data=data, rx_monotonic=at)


def directed(
    kind: int, target: int, message_data: int = 0, data: bytes = b"", source: int = 0x01
) -> CanFrame:
    """A 29-bit frame of message type ``kind`` (128 to 159)."""
    can_id = (kind & 0x1C) << 24 | source << 18 | (kind & 3) << 16 | target << 8 | message_data
    return CanFrame(arbitration_id=can_id, is_extended=True, data=data, rx_monotonic=0.0)
