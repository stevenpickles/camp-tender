"""Exhaustive sweep: nothing but an enabled, matching Class B light may reach a driver.

Loops, not parameters: tens of thousands of cases in one test, reported together.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Iterator

import pytest
from camp_tender.gatekeeper import evaluate_target
from camp_tender.models import (
    AllowlistEntry,
    CommandAction,
    CommandDenied,
    DeviceClass,
    NodeDescriptor,
    SafetyClass,
)

from tests.helpers.fakes import FakeClock
from tests.helpers.gate import ALL_ACTIONS, Rig, entry, identity

RELAY, DIMMER = DeviceClass.LATCHING_RELAY, DeviceClass.DIMMABLE_LIGHT


MAYBE_BROADCAST = (0x00, 0xFF)
"""The gatekeeper refuses these on top of the contract: either might mean "every node"."""


@pytest.fixture(autouse=True)
def _quiet() -> Iterator[None]:
    """Tens of thousands of denials would otherwise be captured and printed."""
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


def permitted(
    safety: SafetyClass, device: DeviceClass, action: CommandAction, address: int = 0x40
) -> bool:
    """The rule, restated here on purpose instead of imported."""
    if safety is not SafetyClass.LIGHTING or address in MAYBE_BROADCAST:
        return False
    if action is CommandAction.SET_BRIGHTNESS:
        return device is DIMMER
    return device in (RELAY, DIMMER)


def transmitted(rig: Rig, action: CommandAction) -> list[int]:
    """Addresses a driver would have been told to write, using the redeem-then-send contract."""
    sent: list[int] = []
    try:
        command = rig.gate.authorize(rig.request(action=action))
        sent.append(rig.gate.redeem(command).address)
    except CommandDenied:
        pass
    return sent


def test_every_address_action_and_class() -> None:
    wrong: list[tuple[object, ...]] = []
    count = 0
    for safety, device, action in itertools.product(SafetyClass, DeviceClass, CommandAction):
        target = identity(device)
        for address in range(256):
            rig = Rig([entry(target, safety=safety)], nodes=[])
            rig.inventory.nodes = [rig.node(address, target)]
            sent = transmitted(rig, action)
            count += 1
            if sent != ([address] if permitted(safety, device, action, address) else []):
                wrong.append((safety, device, action, hex(address), sent))
    assert count == 256 * len(SafetyClass) * len(DeviceClass) * len(CommandAction)
    assert not wrong, f"{len(wrong)} of {count} wrong, first: {wrong[:5]}"


def test_254_addresses_pass_and_the_two_possible_broadcasts_do_not() -> None:
    reached = []
    for address in range(256):
        rig = Rig(nodes=[])
        rig.inventory.nodes = [rig.node(address, identity())]
        reached += transmitted(rig, CommandAction.TURN_ON)
    assert reached == list(range(0x01, 0xFF))


def test_disabled_entries_never_transmit() -> None:
    for device, action, address in itertools.product(DeviceClass, CommandAction, range(256)):
        target = identity(device)
        rig = Rig([entry(target, enabled=False)], nodes=[])
        rig.inventory.nodes = [rig.node(address, target)]
        assert transmitted(rig, action) == [], (device, action, address)


def test_actions_not_listed_never_transmit() -> None:
    for listed, action in itertools.product(CommandAction, CommandAction):
        rig = Rig([entry(identity(DIMMER), actions=[listed])])
        assert transmitted(rig, action) == ([0x40] if action is listed else [])


def test_empty_allowlist_denies_every_node() -> None:
    for device, action in itertools.product(DeviceClass, CommandAction):
        rig = Rig([], nodes=[])
        rig.inventory.nodes = [rig.node(0x40, identity(device))]
        assert transmitted(rig, action) == []


@pytest.mark.parametrize(
    "change",
    [
        {"product_id": 0x1235},
        {"product_instance": 1},
        {"device_type_raw": 0x21},
        {"function_name": 0x0043},
        {"device_instance": 1},
        {"function_instance": 2},
        {"device_class": DeviceClass.MOMENTARY_H_BRIDGE},
        {"device_class": DeviceClass.DIMMABLE_LIGHT},
        {"device_class": DeviceClass.UNKNOWN},
    ],
    ids=lambda change: next(iter(change)),
)
def test_any_single_identity_difference_denies(change: dict[str, object]) -> None:
    rig = Rig()
    other = identity().model_copy(update=change)
    rig.inventory.nodes = [rig.node(0x40, other)]
    for action in CommandAction:
        assert transmitted(rig, action) == []


def test_a_documented_dangerous_type_is_refused_even_when_labelled_a_light() -> None:
    """A wrong type map plus a wrong allowlist line must still not move a slide.

    33 is the H-bridge behind slides and awnings, 24 the generator and 40 the leveler.
    """
    for raw, device, action in itertools.product((24, 33, 40), (RELAY, DIMMER), CommandAction):
        rig = Rig([entry(identity(device, device_type_raw=raw))])
        assert transmitted(rig, action) == [], (raw, device, action)


def test_ambiguous_nodes_never_transmit() -> None:
    target = identity()
    motor = identity(DeviceClass.MOMENTARY_H_BRIDGE, device_type_raw=0x21)
    populations = {
        "same identity at two addresses": [(0x40, target), (0x41, target)],
        "light and motor share an address": [(0x40, target), (0x40, motor)],
        "motor listed first": [(0x40, motor), (0x40, target)],
        "two identical announcers at one address": [(0x40, target), (0x40, target)],
    }
    for why, nodes in populations.items():
        for action in CommandAction:
            rig = Rig(nodes=[])
            rig.inventory.nodes = [rig.node(address, ident) for address, ident in nodes]
            assert transmitted(rig, action) == [], why


def test_evaluate_target_does_not_trust_its_caller() -> None:
    """A buggy inventory that returns the wrong candidate must still be refused."""
    clock = FakeClock()

    def node(ident_class: DeviceClass, address: int = 0x40, age: float = 0.0) -> NodeDescriptor:
        return NodeDescriptor(
            address=address,
            identity=identity(ident_class),
            last_seen_monotonic=clock.now - age,
        )

    def allowed(
        candidates: list[NodeDescriptor],
        at_address: list[NodeDescriptor],
        target: AllowlistEntry | None = None,
    ) -> bool:
        try:
            evaluate_target(
                target or entry(),
                CommandAction.TURN_ON,
                candidates,
                at_address,
                now=clock.now,
                max_age_s=3.0,
            )
        except CommandDenied:
            return False
        return True

    relay = node(RELAY)
    motor = node(DeviceClass.MOMENTARY_H_BRIDGE)
    assert allowed([relay], [relay])
    assert not allowed([], [])
    assert not allowed([relay], [])
    assert not allowed([motor], [motor])
    assert not allowed([relay], [motor])
    assert not allowed([relay], [relay, motor])
    assert not allowed([relay, node(RELAY, 0x41)], [relay])
    assert not allowed([relay], [node(RELAY, 0x41)])
    assert not allowed([node(RELAY, age=3.1)], [node(RELAY, age=3.1)])
    assert not allowed([node(RELAY, age=-1.0)], [node(RELAY, age=-1.0)]), "seen in the future"
    motor_entry = entry(identity(DeviceClass.MOMENTARY_H_BRIDGE))
    assert not allowed([motor], [motor], motor_entry)
    assert not allowed([relay], [relay], entry(safety=SafetyClass.RESTRICTED))
    assert not allowed([relay], [relay], entry(enabled=False))
    assert not allowed([relay], [relay], entry(actions=ALL_ACTIONS - {CommandAction.TURN_ON}))
