"""IDS-CAN frame headers and the DEVICE_ID inventory. Receive side only.

Everything here about the wire comes from IDS-CAN.md and discover.yaml in
github.com/andrewcfitz/esphome-onecontrol, commit b3dc0b14231d99ba119b275ffcac3d770db00e74.
That work was done on a Grand Design coach, not a Brinkley G3250, so each use carries a
VERIFY_FROM_M3_CAPTURE marker until our own capture confirms it.

Commands need an authenticated session, which is not implemented here on purpose. It is
an M5 design item with its own review. No encoder ships: ``UnverifiedEncoder`` refuses
every request, and ``assert_transmittable`` is a second wall that does not depend on the
encoder or on the gatekeeper being right.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import IntEnum
from types import MappingProxyType
from typing import Protocol

from camp_tender.models import CommandAction, DeviceClass, NodeDescriptor, NodeIdentity

MAX_STANDARD_ID = 0x7FF
MAX_EXTENDED_ID = 0x1FFF_FFFF


class MessageType(IntEnum):
    """IDS-CAN.md, "Frame layout". # VERIFY_FROM_M3_CAPTURE"""

    NETWORK = 0
    CIRCUIT_ID = 1
    DEVICE_ID = 2
    DEVICE_STATUS = 3
    PRODUCT_STATUS = 6
    TIME = 7
    REQUEST = 128
    RESPONSE = 129
    COMMAND = 130
    EXT_STATUS = 131


DOCUMENTED_DEVICE_CLASSES: Mapping[int, DeviceClass] = MappingProxyType(
    {
        10: DeviceClass.TANK_SENSOR,  # discover.yaml, TANK_SENSOR  # VERIFY_FROM_M3_CAPTURE
        24: DeviceClass.GENERATOR,  # discover.yaml, GENERATOR_GENIE  # VERIFY_FROM_M3_CAPTURE
        # IDS-CAN.md, "Motors", MOMENTARY_H_BRIDGE_TYPE_2  # VERIFY_FROM_M3_CAPTURE
        33: DeviceClass.MOMENTARY_H_BRIDGE,
        40: DeviceClass.LEVELER,  # discover.yaml, LEVELER_TYPE_4  # VERIFY_FROM_M3_CAPTURE
    }
)
"""The default raw DEVICE_TYPE map. It names no writable type, so nothing decoded with it
can be commanded.

TODO(M3): discover.yaml gives 3 LATCHING_RELAY, 30 LATCHING_RELAY_TYPE_2 and
20 DIMMABLE_LIGHT. Confirm them on the G3250 by toggling one light at a time during a
capture, then pass them to ``NodeInventory(device_classes=...)`` in a reviewed change.
"""


@dataclass(frozen=True, slots=True)
class CanFrame:
    """One classical CAN frame. For an error frame the ID holds the SocketCAN error class."""

    arbitration_id: int
    is_extended: bool
    data: bytes
    rx_monotonic: float
    is_error: bool = False
    is_remote: bool = False
    host_timestamp: float | None = None
    """Wall clock, for capture files only. Never use it to decide anything."""


@dataclass(frozen=True, slots=True)
class BroadcastHeader:
    """11-bit header: ``(type << 8) | source``."""

    message_type: int
    source: int


@dataclass(frozen=True, slots=True)
class DirectedHeader:
    """29-bit header."""

    message_type: int
    source: int
    target: int
    message_data: int


def is_well_formed(frame: CanFrame) -> bool:
    limit = MAX_EXTENDED_ID if frame.is_extended else MAX_STANDARD_ID
    return 0 <= frame.arbitration_id <= limit and len(frame.data) <= 8


def decode_broadcast(frame: CanFrame) -> BroadcastHeader | None:
    """IDS-CAN.md, "Frame layout". # VERIFY_FROM_M3_CAPTURE"""
    if frame.is_extended or frame.is_error or not is_well_formed(frame):
        return None
    return BroadcastHeader(frame.arbitration_id >> 8, frame.arbitration_id & 0xFF)


def decode_directed(frame: CanFrame) -> DirectedHeader | None:
    """Inverse of the ID formula in IDS-CAN.md, "Frame layout". # VERIFY_FROM_M3_CAPTURE

    ``(type & 0x1C) << 24 | src << 18 | (type & 3) << 16 | dst << 8 | message_data``.
    Every directed type is 128 or above and the formula drops that bit, so it is put back.
    """
    if not frame.is_extended or frame.is_error or not is_well_formed(frame):
        return None
    can_id = frame.arbitration_id
    return DirectedHeader(
        message_type=0x80 | (can_id >> 24 & 0x1C) | (can_id >> 16 & 0x03),
        source=can_id >> 18 & 0xFF,
        target=can_id >> 8 & 0xFF,
        message_data=can_id & 0xFF,
    )


def decode_device_id(
    frame: CanFrame, device_classes: Mapping[int, DeviceClass] = DOCUMENTED_DEVICE_CLASSES
) -> tuple[int, NodeIdentity] | None:
    """Decode a DEVICE_ID announcement to (address, identity), or None if it is not one.

    IDS-CAN.md, "Self-discovery": product ID (0-1), product instance (2), device type (3),
    function name (4-5), device instance and function instance nibbles (6), capabilities
    (7), big-endian. # VERIFY_FROM_M3_CAPTURE

    TODO(M3): capabilities are not part of the identity. If a capture shows that byte 7 never
    changes for a node, including across power cycles and while it operates, add it: two
    nodes that differ only there and share an address look like one node until then.
    """
    header = decode_broadcast(frame)
    if header is None or header.message_type != MessageType.DEVICE_ID:
        return None
    data = frame.data
    if frame.is_remote or len(data) != 8:
        return None
    return header.source, NodeIdentity(
        product_id=int.from_bytes(data[0:2], "big"),
        product_instance=data[2],
        device_type_raw=data[3],
        device_class=device_classes.get(data[3], DeviceClass.UNKNOWN),
        function_name=int.from_bytes(data[4:6], "big"),
        device_instance=data[6] >> 4,
        function_instance=data[6] & 0x0F,
    )


_MAX_IDENTITIES_PER_ADDRESS = 8


class NodeInventory:
    """Which identity has been announced at which address. Implements ``InventoryView``.

    An address keeps every identity announced there until each has been silent for
    ``retention_s``. That is longer than the gatekeeper's freshness limit on purpose: when
    a motor takes over a light's address, or the two alternate, both stay listed and the
    address is ambiguous, which the gatekeeper refuses.

    Thread-safe: one lock, never held while calling out except to the clock.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        *,
        device_classes: Mapping[int, DeviceClass] | None = None,
        retention_s: float = 10.0,
    ) -> None:
        extra = dict(device_classes or {})
        for raw, device_class in extra.items():
            if not 0 <= raw <= 0xFF:
                raise ValueError(f"device type {raw} does not fit in a byte")
            documented = DOCUMENTED_DEVICE_CLASSES.get(raw)
            if documented is not None and device_class is not documented:
                raise ValueError(f"device type {raw} is documented as {documented.value}")
        self._device_classes = {**DOCUMENTED_DEVICE_CLASSES, **extra}
        self._clock = clock
        self._retention_s = retention_s
        self._lock = threading.Lock()
        self._epoch = 0
        self._seen: dict[int, dict[NodeIdentity, float]] = {}
        self._malformed = 0

    @property
    def inventory_epoch(self) -> int:
        with self._lock:
            self._expire()
            return self._epoch

    @property
    def malformed_frames(self) -> int:
        """Frames that broke the format this module knows. They change nothing else."""
        with self._lock:
            return self._malformed

    @property
    def nodes(self) -> tuple[NodeDescriptor, ...]:
        with self._lock:
            self._expire()
            return tuple(
                _descriptor(address, identity, seen)
                for address, identities in sorted(self._seen.items())
                for identity, seen in identities.items()
            )

    def find(self, identity: NodeIdentity) -> tuple[NodeDescriptor, ...]:
        with self._lock:
            self._expire()
            return tuple(
                _descriptor(address, identity, identities[identity])
                for address, identities in sorted(self._seen.items())
                if identity in identities
            )

    def at_address(self, address: int) -> tuple[NodeDescriptor, ...]:
        with self._lock:
            self._expire()
            return tuple(
                _descriptor(address, identity, seen)
                for identity, seen in self._seen.get(address, {}).items()
            )

    def observe(self, frame: CanFrame) -> None:
        """Feed one received frame. Never raises on frame content."""
        if frame.is_error or frame.is_remote:
            return
        with self._lock:
            self._expire()
            if not is_well_formed(frame) or not math.isfinite(frame.rx_monotonic):
                self._malformed += 1
                return
            header = decode_broadcast(frame)
            if header is None or header.message_type != MessageType.DEVICE_ID:
                return
            decoded = decode_device_id(frame, self._device_classes)
            if decoded is None:
                self._malformed += 1
                return
            self._record(*decoded, frame.rx_monotonic)

    def reset(self) -> None:
        """Forget every node, for example when the link comes back after a gap."""
        with self._lock:
            if self._seen:
                self._seen.clear()
                self._epoch += 1

    def _record(self, address: int, identity: NodeIdentity, seen: float) -> None:
        identities = self._seen.setdefault(address, {})
        if identity in identities:
            identities[identity] = max(seen, identities[identity])
            return
        if len(identities) >= _MAX_IDENTITIES_PER_ADDRESS:
            # Already hopelessly ambiguous, and stays so. This only bounds the memory.
            del identities[min(identities, key=identities.__getitem__)]
        identities[identity] = seen
        self._epoch += 1

    def _expire(self) -> None:
        now = self._clock()
        changed = False
        for address, identities in list(self._seen.items()):
            for identity, seen in list(identities.items()):
                if now - seen > self._retention_s:
                    del identities[identity]
                    changed = True
            if not identities:
                del self._seen[address]
        if changed:
            self._epoch += 1


def _descriptor(address: int, identity: NodeIdentity, seen: float) -> NodeDescriptor:
    return NodeDescriptor(address=address, identity=identity, last_seen_monotonic=seen)


class ProtocolUnverifiedError(Exception):
    """No verified way to encode this command exists yet."""


class FrameNotTransmittableError(Exception):
    """The frame is of a kind this gateway must never send."""


class CommandEncoder(Protocol):
    def encode(
        self, node: NodeDescriptor, action: CommandAction, brightness: int | None
    ) -> CanFrame:
        """Build the frame for ``node.address``. Pure and fast: runs just before the send."""


class UnverifiedEncoder:
    """The default, and the only encoder in this package. Refuses everything.

    TODO(M3): capture the wall panel switching one light on and off. TODO(M5): design and
    review the session exchange that devices demand before they accept a command.
    """

    def encode(
        self, node: NodeDescriptor, action: CommandAction, brightness: int | None
    ) -> CanFrame:
        raise ProtocolUnverifiedError(
            "IDS-CAN commands are not verified on this coach (TODO M3) and the session "
            "they need is not designed (TODO M5)"
        )


def assert_transmittable(frame: CanFrame) -> None:
    """Refuse every frame that is not shaped like a single light command.

    This lists what may pass and refuses the rest: diagnostics, sessions and PID access
    (all REQUEST frames), responses, every 11-bit broadcast, remote and error frames.
    The two shapes are from IDS-CAN.md, "Commands". # VERIFY_FROM_M3_CAPTURE

    It cannot tell a light from a motor, because the frames are identical. Only the
    gatekeeper's identity check does that.
    """
    if frame.is_error or frame.is_remote:
        raise FrameNotTransmittableError("error and remote frames are never sent")
    if not frame.is_extended:
        raise FrameNotTransmittableError("11-bit broadcasts are never sent")
    header = decode_directed(frame)
    if header is None:
        raise FrameNotTransmittableError("malformed frame")
    if header.message_type != MessageType.COMMAND:
        raise FrameNotTransmittableError(f"message type {header.message_type} is never sent")
    # A precaution: 0xFF addresses every node in J1939, which this layout borrows from, and
    # 0x00 is the other usual reserved value. IDS-CAN.md does not document either.
    # VERIFY_FROM_M3_CAPTURE: see NON_UNICAST_ADDRESSES in gatekeeper.py.
    if header.target in (0x00, 0xFF) or header.target == header.source:
        raise FrameNotTransmittableError(f"target 0x{header.target:02X} is not a single node")
    # Relay: the command is in the ID (0 off, 1 on) and the payload is empty. Anything
    # above 1 would be REVERSE or a latch reset on some node.
    relay = len(frame.data) == 0 and header.message_data in (0, 1)
    dimmer = len(frame.data) == 8 and header.message_data == 0
    if not (relay or dimmer):
        raise FrameNotTransmittableError("not a known light command")
