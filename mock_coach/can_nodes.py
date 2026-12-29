"""Pretend OneControl nodes on a virtual CAN bus.

They announce themselves (DEVICE_ID), because that is all the gateway decodes, and the
lights obey a relay command. Both frame layouts are from the same upstream notes as the
gateway's codec, taken on a Grand Design coach. # VERIFY_FROM_M3_CAPTURE

Real devices demand a login exchange before they obey (upstream). These do not, so a
command that works here says nothing about the coach. TODO(M5)

TODO(M3): replace these with frames replayed from a capture of this coach. The addresses,
product IDs and function names are made up. The types a G3250 uses for its lights are not
known, so the lights here have a made-up type. The real gateway must report it as unknown;
only the mock's own gateway (mock_coach/gateway.py) is told what it means.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from camp_tender.drivers.ids_can import LinkInfo, read_link

from mock_coach.model import AWNINGS, LIGHTS, SLIDES, Scenario

MADE_UP_PRODUCT = 0xFF00
LIGHT_TYPE = 0xF0


@dataclass(frozen=True, slots=True)
class Node:
    address: int
    device_type: int
    function: int


NODES = {
    "fresh_tank": Node(0x51, 10, 0xFF01),
    "grey_tank_1": Node(0x52, 10, 0xFF02),
    "grey_tank_2": Node(0x53, 10, 0xFF03),
    "black_tank": Node(0x54, 10, 0xFF04),
    "generator": Node(0x55, 24, 0xFF05),
    "leveler": Node(0x58, 40, 0xFF08),
    "fuel_tank": Node(0x59, 10, 0xFF09),
    **{name: Node(0x60 + i, 33, 0xFF10 + i) for i, name in enumerate(SLIDES + AWNINGS)},
    **{name: Node(0x70 + i, LIGHT_TYPE, 0xFF20 + i) for i, name in enumerate(LIGHTS)},
}


SWAPPED_LIGHT = "light_front_awning"
SWAPPED_MOTOR = "front_awning"
"""In ``can-address-swap`` the motor takes the light's address. The coach has both, by one name."""


class NotAMockBusError(RuntimeError):
    """The interface is not a virtual one, so the mock must not send on it."""


def announcement(node: Node) -> tuple[int, bytes]:
    """The 11-bit ID and payload of one DEVICE_ID broadcast."""
    payload = (
        MADE_UP_PRODUCT.to_bytes(2, "big")
        + bytes([0, node.device_type])
        + node.function.to_bytes(2, "big")
        + bytes([0x01, 0])
    )
    return 0x200 | node.address, payload


def announcements(scenario: Scenario) -> list[tuple[int, bytes]]:
    if scenario in (Scenario.CAN_SILENT, Scenario.ONECONTROL_GONE):
        return []
    frames = [announcement(node) for node in NODES.values()]
    if scenario is Scenario.CAN_ADDRESS_SWAP:
        # The hazard the gatekeeper exists for: a motor turns up at a light's address.
        light, motor = NODES[SWAPPED_LIGHT], NODES[SWAPPED_MOTOR]
        frames.append(announcement(Node(light.address, motor.device_type, motor.function)))
    return frames


def command_target(can_id: int, extended: bool, data: bytes) -> tuple[str, bool] | None:
    """Which pretend node a relay command is for, and whether it says on. Else None.

    Written from the notes and not with the gateway's codec, so that the two check each other.
    """
    if not extended or data:
        return None
    message_type = 0x80 | (can_id >> 24 & 0x1C) | (can_id >> 16 & 0x03)
    target, message_data = can_id >> 8 & 0xFF, can_id & 0xFF
    if message_type != 130 or message_data not in (0, 1):
        return None
    name = next((name for name, node in NODES.items() if node.address == target), None)
    return None if name is None else (name, message_data == 1)


def require_virtual(interface: str, read: Callable[[str], LinkInfo | None] = read_link) -> None:
    """Raise unless the kernel says that ``interface`` is a virtual bus.

    The mock's own lock. The gateway blocks real interfaces too, but M5 is meant to relax
    that one. This one must never be relaxed.
    """
    info = read(interface)
    if info is None or info.kind != "vcan":
        kind = "unknown" if info is None else info.kind
        raise NotAMockBusError(f"{interface} is {kind}, not vcan: the mock never sends on it")


def open_mock_bus(
    interface: str,
    *,
    read: Callable[[str], LinkInfo | None] = read_link,
    opener: Callable[[str], Any] | None = None,
) -> Any:
    """Open ``interface`` for sending, but only if the kernel says it is a virtual bus."""
    require_virtual(interface, read)
    if opener is None:
        import can

        return can.Bus(interface="socketcan", channel=interface)
    return opener(interface)
