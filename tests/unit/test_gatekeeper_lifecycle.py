"""Tickets, epochs, time and faults: when a command that was fine stops being fine."""

from __future__ import annotations

import time
from collections import Counter
from uuid import uuid4

import pytest
from camp_tender.gatekeeper import AuthorizedCommand, Gatekeeper
from camp_tender.models import (
    CommandAction,
    CommandDenied,
    CommandRequest,
    DenyReason,
    DeviceClass,
    NodeDescriptor,
)

from tests.helpers.gate import Rig, entry, identity


@pytest.fixture
def rig() -> Rig:
    return Rig()


def reason_of(call: object, *args: object) -> DenyReason:
    with pytest.raises(CommandDenied) as caught:
        call(*args)  # type: ignore[operator]
    return caught.value.reason


def test_the_happy_path_works(rig: Rig) -> None:
    """Without this, every denial below could pass because nothing works at all."""
    command = rig.gate.authorize(rig.request())
    assert rig.gate.redeem(command).address == 0x40


def test_only_enabled_entries_are_offered_with_their_own_actions() -> None:
    off = [CommandAction.TURN_OFF]
    gate = Rig(
        [entry(name="light.a", actions=off), entry(name="light.b", enabled=False)], nodes=[]
    ).gate
    assert gate.controls == {"light.a": (CommandAction.TURN_OFF,)}


# --- things that change between authorize and the frame ---


def test_light_becomes_motor_at_the_same_address(rig: Rig) -> None:
    motor = identity(DeviceClass.MOMENTARY_H_BRIDGE, device_type_raw=0x21)
    command = rig.gate.authorize(rig.request())
    rig.inventory.nodes = [rig.node(0x40, motor)]  # epoch deliberately not bumped
    reason_of(rig.gate.redeem, command)


def test_motor_appears_beside_the_light(rig: Rig) -> None:
    motor = identity(DeviceClass.MOMENTARY_H_BRIDGE, device_type_raw=0x21)
    command = rig.gate.authorize(rig.request())
    rig.inventory.nodes.append(rig.node(0x40, motor))
    assert reason_of(rig.gate.redeem, command) is DenyReason.NODE_AMBIGUOUS


def test_light_moves_to_another_address(rig: Rig) -> None:
    command = rig.gate.authorize(rig.request())
    rig.inventory.nodes = [rig.node(0x55, identity())]
    reason_of(rig.gate.redeem, command)


def test_node_vanishes(rig: Rig) -> None:
    command = rig.gate.authorize(rig.request())
    rig.inventory.nodes = []
    assert reason_of(rig.gate.redeem, command) is DenyReason.NODE_MISSING


def test_inventory_epoch_change_voids_the_authorization(rig: Rig) -> None:
    command = rig.gate.authorize(rig.request())
    rig.inventory.inventory_epoch += 1
    assert reason_of(rig.gate.redeem, command) is DenyReason.STALE_INVENTORY_EPOCH


@pytest.mark.parametrize("step", ["authorize", "redeem"])
def test_inventory_change_between_the_two_lookups(rig: Rig, step: str) -> None:
    """Each lookup looks right on its own, but they describe two different moments."""
    request = rig.request()
    command = rig.gate.authorize(request) if step == "redeem" else None
    lookup = rig.inventory.at_address

    def changes_afterwards(address: int) -> tuple[NodeDescriptor, ...]:
        found = lookup(address)
        rig.inventory.inventory_epoch += 1
        return found

    rig.inventory.at_address = changes_afterwards  # type: ignore[method-assign]
    if command is None:
        reason = reason_of(rig.gate.authorize, request)
    else:
        reason = reason_of(rig.gate.redeem, command)
    assert reason is DenyReason.STALE_INVENTORY_EPOCH


def test_node_goes_stale_between_authorize_and_redeem(rig: Rig) -> None:
    rig.clock.advance(2.5)  # the node was last seen 2.5 s ago: still fine
    command = rig.gate.authorize(rig.request())
    rig.clock.advance(1.0)  # 3.5 s: too old, though the ticket has a second left
    assert reason_of(rig.gate.redeem, command) is DenyReason.NODE_STALE


def test_redeem_is_one_use_even_after_a_failure(rig: Rig) -> None:
    command = rig.gate.authorize(rig.request())
    nodes, rig.inventory.nodes = rig.inventory.nodes, []
    reason_of(rig.gate.redeem, command)
    rig.inventory.nodes = nodes
    reason_of(rig.gate.redeem, command)

    second = rig.gate.authorize(rig.request())
    rig.gate.redeem(second)
    reason_of(rig.gate.redeem, second)


# --- time ---


@pytest.mark.parametrize(("age", "ok"), [(0.0, True), (1.999, True), (2.0, False), (2.001, False)])
def test_ttl_boundary_at_authorize_and_redeem(age: float, ok: bool) -> None:
    for wait_before_authorize in (True, False):
        rig = Rig()
        rig.clock.now = 1024.0  # exact in binary, so 2.0 s is exactly 2.0 s
        rig.inventory.nodes = [rig.node(0x40, identity())]
        request = rig.request()

        def keep_alive(rig: Rig = rig) -> None:
            rig.inventory.nodes = [rig.node(0x40, identity())]

        if wait_before_authorize:
            rig.clock.advance(age)
            keep_alive()
            if ok:
                rig.gate.redeem(rig.gate.authorize(request))
            else:
                assert reason_of(rig.gate.authorize, request) is DenyReason.EXPIRED
        else:
            command = rig.gate.authorize(request)
            rig.clock.advance(age)
            keep_alive()
            if ok:
                rig.gate.redeem(command)
            else:
                assert reason_of(rig.gate.redeem, command) is DenyReason.EXPIRED


def test_ttl_counts_from_ticket_issue_not_from_authorize(rig: Rig) -> None:
    request = rig.request()
    rig.clock.advance(1.5)
    command = rig.gate.authorize(request)
    rig.clock.advance(0.6)
    rig.inventory.nodes = [rig.node(0x40, identity())]
    assert reason_of(rig.gate.redeem, command) is DenyReason.EXPIRED


@pytest.mark.parametrize("jump", [86_400.0, -86_400.0])
def test_wall_clock_jumps_change_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, jump: float
) -> None:
    real_time, real_ns = time.time, time.time_ns
    request = rig.request()
    monkeypatch.setattr(time, "time", lambda: real_time() + jump)
    monkeypatch.setattr(time, "time_ns", lambda: real_ns() + int(jump * 1e9))
    command = rig.gate.authorize(request)
    monkeypatch.setattr(time, "time", lambda: real_time() - jump)
    assert rig.gate.redeem(command).address == 0x40

    late = rig.request()
    rig.clock.advance(2.0)
    assert reason_of(rig.gate.authorize, late) is DenyReason.EXPIRED


def test_monotonic_going_backwards_denies(rig: Rig) -> None:
    """It cannot happen on Linux; if it does, the clock is broken and age means nothing."""
    request = rig.request()
    rig.clock.advance(-1.0)
    reason_of(rig.gate.authorize, request)

    fresh = Rig()
    command = fresh.gate.authorize(fresh.request())
    fresh.clock.advance(-1.0)
    reason_of(fresh.gate.redeem, command)


def test_a_small_step_back_does_not_make_an_old_ticket_young_again(rig: Rig) -> None:
    """After the step the age reads 0.1 s, though the ticket is far older."""
    request, command = rig.request(), rig.gate.authorize(rig.request())
    rig.clock.advance(1.9)
    rig.gate.issue_ticket()  # the gate has now seen the later time
    rig.clock.advance(-1.8)
    reason_of(rig.gate.redeem, command)
    reason_of(rig.gate.authorize, request)


# --- tickets, nonces, duplicates ---


def test_reboot_invalidates_the_nonce(rig: Rig) -> None:
    before = rig.request()
    rebooted = Rig(clock=rig.clock)
    assert rebooted.gate.boot_nonce != rig.gate.boot_nonce
    assert reason_of(rebooted.gate.authorize, before) is DenyReason.BAD_NONCE


def test_forged_ticket_and_nonce(rig: Rig) -> None:
    forged = rig.request().model_copy(update={"ticket": "guess"})
    assert rig.denied(forged) is DenyReason.BAD_TICKET
    assert rig.denied(rig.request(boot_nonce="guess")) is DenyReason.BAD_NONCE


def test_ticket_is_single_use(rig: Rig) -> None:
    ticket = rig.gate.issue_ticket()
    rig.gate.authorize(rig.request(ticket))
    assert rig.denied(rig.request(ticket)) is DenyReason.BAD_TICKET


def test_failed_authorize_burns_the_ticket_and_the_id(rig: Rig) -> None:
    ticket, request_id = rig.gate.issue_ticket(), uuid4()
    bad = rig.request(ticket, request_id=request_id, name="light.unknown")
    assert rig.denied(bad) is DenyReason.NOT_ALLOWLISTED
    assert rig.denied(rig.request(ticket)) is DenyReason.BAD_TICKET
    assert rig.denied(rig.request(request_id=request_id)) is DenyReason.DUPLICATE_REQUEST


def test_duplicate_request_id_is_refused_for_the_life_of_the_process(rig: Rig) -> None:
    request_id = uuid4()
    rig.gate.redeem(rig.gate.authorize(rig.request(request_id=request_id)))
    for _ in range(3):
        rig.clock.advance(100_000.0)
        rig.gate.link_down("test")
        rig.gate.link_up()
        rig.inventory.nodes = [rig.node(0x40, identity())]
        again = rig.request(request_id=request_id)
        assert rig.denied(again) is DenyReason.DUPLICATE_REQUEST


def test_a_full_request_id_memory_refuses_and_forgets_nothing() -> None:
    """Forgetting an old ID to make room would let its command run a second time."""
    rig = Rig(max_request_ids=3)
    used = [uuid4() for _ in range(3)]
    for request_id in used:
        rig.gate.redeem(rig.gate.authorize(rig.request(request_id=request_id)))
    refused = [uuid4() for _ in range(5)]
    for _ in range(3):
        rig.clock.advance(100_000.0)  # so the rate limit cannot be what refuses
        rig.gate.link_down("test")
        rig.gate.link_up()
        rig.inventory.nodes = [rig.node(0x40, identity())]
        for request_id in refused:
            # Never DUPLICATE_REQUEST on a later round: a refused ID was not stored.
            again = rig.request(request_id=request_id)
            assert rig.denied(again) is DenyReason.RATE_LIMITED
        for request_id in used:
            again = rig.request(request_id=request_id)
            assert rig.denied(again) is DenyReason.DUPLICATE_REQUEST


@pytest.mark.parametrize("state", ["inhibited", "stale_nonce", "forged_ticket"])
def test_requests_without_an_issued_ticket_cannot_fill_the_request_id_memory(state: str) -> None:
    """Such requests need no ticket to send, so neither the ticket limit nor the gate slows them."""
    rig = Rig(max_request_ids=3)
    template = rig.request().model_copy(update={"ticket": "guess"})
    if state == "inhibited":
        rig.gate.link_down("test")
    elif state == "stale_nonce":
        template = template.model_copy(update={"boot_nonce": "from-before-a-restart"})
    for _ in range(10):
        rig.denied(template.model_copy(update={"request_id": uuid4()}))
    if state == "inhibited":
        rig.gate.link_up()
    rig.clock.advance(1.0)  # so the rate limit cannot be what refuses
    rig.inventory.nodes = [rig.node(0x40, identity())]
    # With a memory of 3, ten stored IDs would refuse these as RATE_LIMITED.
    for _ in range(3):
        rig.gate.redeem(rig.gate.authorize(rig.request()))


def test_ticketed_requests_fill_the_request_id_memory_no_faster_than_the_rate_limit() -> None:
    """A token holder can get a ticket per request. Refused by the rate limit, its ID isn't kept."""
    rig = Rig(max_request_ids=10, rate_limit=5)
    outcomes: Counter[str] = Counter()
    for _ in range(100):  # all at one instant
        try:
            rig.gate.redeem(rig.gate.authorize(rig.request()))
            outcomes["sent"] += 1
        except CommandDenied as denied:
            outcomes[denied.reason.value] += 1
    assert outcomes == {"sent": 5, "rate_limited": 95}
    for _ in range(5):  # the memory still has room for 5: only the 5 sent were kept
        rig.clock.advance(1.0)
        rig.inventory.nodes = [rig.node(0x40, identity())]
        rig.gate.redeem(rig.gate.authorize(rig.request()))
    rig.clock.advance(1.0)
    rig.inventory.nodes = [rig.node(0x40, identity())]
    with pytest.raises(CommandDenied, match="memory is full"):
        rig.gate.authorize(rig.request())


@pytest.mark.parametrize("refusal", ["inhibited", "bad_nonce", "rate_limited"])
def test_an_id_refused_before_it_could_be_granted_still_works_once(refusal: str) -> None:
    """Its ticket is gone, but no grant was ever possible, so the ID replays nothing."""
    rig = Rig(rate_limit=1)
    request_id = uuid4()
    first = rig.request(request_id=request_id)
    if refusal == "inhibited":
        # The one way a live ticket meets an inhibit: the clock steps back inside authorize,
        # after the ticket is taken. Calling inhibit() here would void the ticket first.
        rig.clock.now -= 1.0
    elif refusal == "bad_nonce":
        first = first.model_copy(update={"boot_nonce": "from-before-a-restart"})
    else:
        rig.gate.redeem(rig.gate.authorize(rig.request()))  # uses up the one slot
    assert rig.denied(first).value == refusal
    if refusal == "inhibited":
        rig.gate.reset_fault()
    rig.clock.advance(1.0)
    rig.inventory.nodes = [rig.node(0x40, identity())]
    rig.gate.redeem(rig.gate.authorize(rig.request(request_id=request_id)))
    rig.clock.advance(1.0)
    assert rig.denied(rig.request(request_id=request_id)) is DenyReason.DUPLICATE_REQUEST


def test_an_id_first_seen_without_a_ticket_still_works_once(rig: Rig) -> None:
    """Nothing was ever authorized under it, so using it later replays nothing."""
    request_id = uuid4()
    forged = rig.request(request_id=request_id).model_copy(update={"ticket": "guess"})
    assert rig.denied(forged) is DenyReason.BAD_TICKET
    rig.clock.advance(1.0)
    rig.gate.redeem(rig.gate.authorize(rig.request(request_id=request_id)))
    rig.clock.advance(1.0)
    assert rig.denied(rig.request(request_id=request_id)) is DenyReason.DUPLICATE_REQUEST


def test_epochs_in_the_request_must_be_current(rig: Rig) -> None:
    connection, inventory = rig.gate.connection_epoch, rig.inventory.inventory_epoch
    for wrong in (connection - 1, connection + 1):
        denied = rig.denied(rig.request(connection_epoch=max(wrong, 0)))
        assert denied is DenyReason.STALE_CONNECTION_EPOCH
    rig.clock.advance(1.5)  # past the rate window
    for wrong in (inventory - 1, inventory + 1):
        denied = rig.denied(rig.request(inventory_epoch=wrong))
        assert denied is DenyReason.STALE_INVENTORY_EPOCH


def test_ticket_from_before_an_inventory_change_cannot_be_updated_by_hand(rig: Rig) -> None:
    ticket = rig.gate.issue_ticket()
    rig.inventory.inventory_epoch += 1
    current = rig.inventory.inventory_epoch
    rig.denied(rig.request(ticket, inventory_epoch=current))


def test_rate_limit(rig: Rig) -> None:
    for _ in range(5):
        rig.gate.redeem(rig.gate.authorize(rig.request()))
    assert rig.denied(rig.request()) is DenyReason.RATE_LIMITED
    rig.clock.advance(1.01)
    rig.inventory.nodes = [rig.node(0x40, identity())]
    rig.gate.redeem(rig.gate.authorize(rig.request()))


def test_unredeemed_tickets_are_bounded(rig: Rig) -> None:
    """A client that hoards tickets is refused, or its oldest are dropped; memory stays bounded."""
    first = rig.gate.issue_ticket()
    refused = False
    for _ in range(20_000):
        try:
            rig.gate.issue_ticket()
        except CommandDenied:
            refused = True
            break
    if not refused:
        assert rig.denied(rig.request(first)) is DenyReason.BAD_TICKET


# --- link loss and faults ---


def test_starts_inhibited_until_the_link_is_up() -> None:
    rig = Rig(link=False)
    assert rig.gate.inhibited
    assert reason_of(rig.gate.issue_ticket) is DenyReason.INHIBITED
    rig.gate.link_up()
    assert not rig.gate.inhibited
    rig.gate.issue_ticket()


def test_link_down_voids_everything_and_nothing_replays(rig: Rig) -> None:
    ticket = rig.gate.issue_ticket()
    unused = rig.request(ticket)
    command = rig.gate.authorize(rig.request())
    epoch = rig.gate.connection_epoch

    rig.gate.link_down("cable pulled")
    assert rig.gate.inhibited
    assert "cable pulled" in (rig.gate.inhibit_reason or "")
    reason_of(rig.gate.redeem, command)
    reason_of(rig.gate.authorize, unused)
    reason_of(rig.gate.issue_ticket)

    rig.gate.link_up()
    assert rig.gate.connection_epoch == epoch + 1
    assert not rig.gate.inhibited
    reason_of(rig.gate.redeem, command)
    reason_of(rig.gate.authorize, unused)


def test_outstanding_authorization_dies_even_without_a_failed_redeem(rig: Rig) -> None:
    """Redeem is first tried after the reconnect, so one-use cannot be what stops it."""
    command = rig.gate.authorize(rig.request())
    stale = rig.request()
    rig.gate.link_down("lost")
    rig.gate.link_up()
    reason_of(rig.gate.redeem, command)
    relabelled = stale.model_copy(update={"connection_epoch": rig.gate.connection_epoch})
    reason_of(rig.gate.authorize, relabelled)


def test_a_revoked_command_is_refused_at_redeem(rig: Rig) -> None:
    command = rig.gate.authorize(rig.request())
    assert rig.gate.revoke(command)
    assert reason_of(rig.gate.redeem, command) is DenyReason.NOT_AUTHORIZED
    assert not rig.gate.revoke(command), "a second revoke has nothing to take back"


def test_revoke_after_redeem_says_the_command_may_have_gone(rig: Rig) -> None:
    command = rig.gate.authorize(rig.request())
    rig.gate.redeem(command)
    assert not rig.gate.revoke(command)


def test_revoking_one_command_leaves_the_others(rig: Rig) -> None:
    first = rig.gate.authorize(rig.request())
    second = rig.gate.authorize(rig.request())
    assert rig.gate.revoke(first)
    assert rig.gate.redeem(second).address == 0x40


def test_bus_off_latch_survives_reconnect(rig: Rig) -> None:
    command = rig.gate.authorize(rig.request())
    rig.gate.inhibit("bus-off")
    for _ in range(3):
        rig.gate.link_down("lost")
        rig.gate.link_up()
        assert rig.gate.inhibited
        assert reason_of(rig.gate.issue_ticket) is DenyReason.INHIBITED
    rig.gate.reset_fault()
    assert not rig.gate.inhibited
    reason_of(rig.gate.redeem, command)


def test_reset_fault_does_not_hide_a_dead_link(rig: Rig) -> None:
    rig.gate.inhibit("bus-off")
    rig.gate.link_down("lost")
    rig.gate.reset_fault()
    assert rig.gate.inhibited


def test_reset_fault_does_not_unlock_a_gate_that_never_linked() -> None:
    rig = Rig(link=False)
    rig.gate.reset_fault()
    assert rig.gate.inhibited


# --- the authorization object ---


def test_authorized_command_cannot_be_forged_or_borrowed(rig: Rig) -> None:
    with pytest.raises((TypeError, ValueError, PermissionError, RuntimeError, CommandDenied)):
        AuthorizedCommand(
            request_id=uuid4(),
            entry=entry(),
            address=0x40,
            action=CommandAction.TURN_ON,
            brightness=None,
        )
    other = Rig(clock=rig.clock)
    borrowed = other.gate.authorize(other.request())
    assert reason_of(rig.gate.redeem, borrowed) is DenyReason.NOT_AUTHORIZED


def test_authorized_command_cannot_be_edited(rig: Rig) -> None:
    command = rig.gate.authorize(rig.request())
    for name, value in {"address": 0x41, "action": CommandAction.TURN_OFF}.items():
        with pytest.raises((AttributeError, TypeError)):
            setattr(command, name, value)


def test_unknown_target_is_denied_without_naming_the_allowlist(rig: Rig) -> None:
    with pytest.raises(CommandDenied) as caught:
        rig.gate.authorize(rig.request(name="slide.main"))
    assert caught.value.reason is DenyReason.NOT_ALLOWLISTED
    assert "light.test" not in str(caught.value)


def test_request_model_has_no_way_to_name_a_raw_frame() -> None:
    assert set(CommandAction) == {"turn_on", "turn_off", "set_brightness"}
    assert not {"address", "frame", "data", "arbitration_id"} & set(CommandRequest.model_fields)


def test_two_gatekeepers_have_different_nonces() -> None:
    nonces = {Gatekeeper(allowlist=(), inventory=Rig().inventory).boot_nonce for _ in range(50)}
    assert len(nonces) == 50
