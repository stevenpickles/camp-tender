"""Frame decoding, the live inventory, and the last wall before the bus."""

from __future__ import annotations

import pytest
from camp_tender.models import WRITABLE_DEVICE_CLASSES, CommandAction, DeviceClass, NodeDescriptor
from camp_tender.protocol.ids_can_codec import (
    CanFrame,
    FrameNotTransmittableError,
    NodeInventory,
    ProtocolUnverifiedError,
    UnverifiedEncoder,
    assert_transmittable,
    decode_device_id,
    decode_directed,
)

from tests.helpers.fakes import FakeClock, announce, directed
from tests.helpers.gate import identity

RELAY, MOTOR = 30, 33
LIGHTS = {RELAY: DeviceClass.LATCHING_RELAY, 20: DeviceClass.DIMMABLE_LIGHT}


@pytest.fixture
def inventory(clock: FakeClock) -> NodeInventory:
    return NodeInventory(clock, device_classes=LIGHTS)


def passes(frame: CanFrame) -> bool:
    try:
        assert_transmittable(frame)
    except FrameNotTransmittableError:
        return False
    return True


# --- the transmit wall ---


def test_every_29_bit_header_shape() -> None:
    """All 32 type codes, every message-data byte, every payload length."""
    wrong = []
    for kind in range(0x80, 0xA0):
        for message_data in range(256):
            for length in range(9):
                frame = directed(kind, 0x40, message_data, bytes(length))
                # A relay carries OFF or ON in the ID with no payload. A dimmer carries eight
                # bytes with no message data. 2 and above would be REVERSE, a latch reset or
                # HOME_RESET on a motor.
                light = kind == 0x82 and (
                    (length == 0 and message_data in (0, 1)) or (length == 8 and message_data == 0)
                )
                if passes(frame) is not light:
                    wrong.append((kind, message_data, length))
    assert not wrong, f"{len(wrong)} wrong, first: {wrong[:5]}"


@pytest.mark.parametrize(
    ("data", "message_data"), [(b"", 0), (b"", 1), (bytes(8), 0)], ids=["off", "on", "dimmer"]
)
def test_only_a_single_other_node_is_ever_a_target(data: bytes, message_data: int) -> None:
    """0x00 and 0xFF may address every node, and a frame to its own source is no command.

    Other tests use target 0x40 only, and the driver checks the target again, so without
    this nothing would notice the wall losing its own check.
    """
    allowed = [
        (source, target)
        for source in range(256)
        for target in range(256)
        if passes(directed(0x82, target, message_data, data, source=source))
    ]
    expected = [
        (source, target)
        for source in range(256)
        for target in range(256)
        if target not in (0x00, 0xFF) and target != source
    ]
    assert allowed == expected


def test_no_11_bit_frame_is_transmittable() -> None:
    allowed = [
        can_id
        for can_id in range(0x800)
        for length in (0, 8)
        if passes(CanFrame(can_id, False, bytes(length), 0.0))
    ]
    assert allowed == []


@pytest.mark.parametrize(
    ("name", "message_data", "data"),
    [
        ("PID read", 17, bytes([0, 43])),
        ("PID write", 17, bytes([0, 43, 0, 0, 0, 1])),
        ("session seed request", 66, bytes([0, 4])),
        ("session key", 67, bytes([0, 4, 1, 2, 3, 4])),
        ("session end", 69, bytes([0, 4])),
    ],
)
def test_requests_are_never_transmittable(name: str, message_data: int, data: bytes) -> None:
    assert not passes(directed(0x80, 0x40, message_data, data)), name


def test_malformed_error_and_remote_frames_are_never_transmittable() -> None:
    good = directed(0x82, 0x40, 1)
    assert passes(good)
    variants = [
        CanFrame(good.arbitration_id, True, b"", 0.0, is_error=True),
        CanFrame(good.arbitration_id, True, b"", 0.0, is_remote=True),
        CanFrame(good.arbitration_id | 1 << 29, True, b"", 0.0),
        CanFrame(-1, True, b"", 0.0),
        CanFrame(good.arbitration_id, True, bytes(9), 0.0),
    ]
    assert not any(passes(frame) for frame in variants)


def test_the_only_shipped_encoder_refuses_everything() -> None:
    node = NodeDescriptor(address=0x40, identity=identity(), last_seen_monotonic=0.0)
    for action in CommandAction:
        with pytest.raises(ProtocolUnverifiedError):
            UnverifiedEncoder().encode(node, action, None)


# --- decoding ---


def test_directed_header_matches_the_documented_frames() -> None:
    # IDS-CAN notes: "0x02145C11 #00:2B -> read PID 43" and its reply 0x01718511.
    request = decode_directed(CanFrame(0x02145C11, True, bytes([0, 0x2B]), 0.0))
    reply = decode_directed(CanFrame(0x01718511, True, b"", 0.0))
    assert request is not None
    assert reply is not None
    assert (request.message_type, request.source, request.target) == (0x80, 0x85, 0x5C)
    assert (reply.message_type, reply.source, reply.target) == (0x81, 0x5C, 0x85)
    assert request.message_data == reply.message_data == 17


def test_announcement_fields() -> None:
    frame = announce(
        0x40,
        RELAY,
        at=0.0,
        product_id=0xABCD,
        product_instance=0x5A,
        function_name=0x0102,
        instances=0x73,
    )
    decoded = decode_device_id(frame, LIGHTS)
    assert decoded is not None
    address, node = decoded
    assert address == 0x40
    assert (node.product_id, node.device_type_raw, node.function_name) == (0xABCD, RELAY, 0x0102)
    assert node.product_instance == 0x5A
    assert (node.device_instance, node.function_instance) == (7, 3)
    assert node.device_class is DeviceClass.LATCHING_RELAY


def test_every_raw_type_is_unwritable_by_default() -> None:
    """No type byte is verified on a G3250, so none may come out writable on its own."""
    for raw in range(256):
        decoded = decode_device_id(announce(0x40, raw, at=0.0))
        assert decoded is not None
        assert decoded[1].device_type_raw == raw
        assert decoded[1].device_class not in WRITABLE_DEVICE_CLASSES, raw


def test_a_documented_motor_cannot_be_mapped_to_a_light(clock: FakeClock) -> None:
    for light in WRITABLE_DEVICE_CLASSES:
        with pytest.raises(ValueError, match="33"):
            NodeInventory(clock, device_classes={MOTOR: light})


# --- inventory ---


def test_epoch_moves_only_when_the_population_changes(
    inventory: NodeInventory, clock: FakeClock
) -> None:
    epochs = [inventory.inventory_epoch]

    def see(address: int, device_type: int) -> bool:
        inventory.observe(announce(address, device_type, at=clock.now))
        epochs.append(inventory.inventory_epoch)
        return epochs[-1] > epochs[-2]

    assert see(0x40, RELAY), "a node appeared"
    clock.advance(1.0)
    assert not see(0x40, RELAY), "the same node again"
    assert see(0x41, RELAY), "the same identity at a second address"
    assert see(0x40, MOTOR), "another identity at a known address"
    clock.advance(60.0)
    assert inventory.inventory_epoch > epochs[-1], "nodes aged out, with no new frame to say so"
    assert inventory.nodes == ()


def test_light_replaced_by_motor_is_ambiguous_not_silently_swapped(
    inventory: NodeInventory, clock: FakeClock
) -> None:
    inventory.observe(announce(0x40, RELAY, at=clock.now))
    clock.advance(1.0)
    inventory.observe(announce(0x40, MOTOR, at=clock.now))
    classes = {node.identity.device_class for node in inventory.at_address(0x40)}
    assert classes == {DeviceClass.LATCHING_RELAY, DeviceClass.MOMENTARY_H_BRIDGE}


def test_duplicate_identity_is_found_at_every_address(
    inventory: NodeInventory, clock: FakeClock
) -> None:
    for address in (0x40, 0x41):
        inventory.observe(announce(address, RELAY, at=clock.now))
    (node, _) = inventory.nodes
    assert {found.address for found in inventory.find(node.identity)} == {0x40, 0x41}


def test_hostile_frames_never_raise_and_never_make_a_node(
    inventory: NodeInventory, clock: FakeClock
) -> None:
    good = announce(0x40, RELAY, at=clock.now)
    bad = [CanFrame(0x240, False, good.data[:length], clock.now) for length in range(8)]
    bad += [
        CanFrame(0x240, False, good.data + b"\0", clock.now),
        CanFrame(0x240, False, good.data, float("nan")),
        CanFrame(0x240, False, good.data, clock.now, is_error=True),
        CanFrame(0x240, False, good.data, clock.now, is_remote=True),
        CanFrame(0x240, True, good.data, clock.now),
        CanFrame(0x1240, False, good.data, clock.now),
        CanFrame(-1, False, good.data, clock.now),
    ]
    epoch = inventory.inventory_epoch
    for frame in bad:
        inventory.observe(frame)
        assert inventory.nodes == (), frame
    assert inventory.inventory_epoch == epoch
    inventory.observe(good)
    assert len(inventory.nodes) == 1
