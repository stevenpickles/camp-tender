"""Quality, aging, ownership and the delta stream."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from uuid import uuid4

import pytest
from camp_tender.drivers.base import Sample
from camp_tender.models import Quality, Source, StateRecord
from camp_tender.state_store import Delta, Snapshot, StateStore

from tests.helpers.fakes import FakeClock

L1, L2, VOLTS = "power.l1_watts", "power.l2_watts", "battery.volts"


class Bench:
    """A store, its clock, and short ways to feed and read it."""

    def __init__(self) -> None:
        self.clock = FakeClock(1024.0)  # exact in binary, so the boundaries below are exact
        self.store = StateStore(clock=self.clock)
        self.store.register(L1, primary=Source.WATCHDOG)
        self.store.register(L2, primary=Source.WATCHDOG)
        self.store.register(VOLTS, primary=Source.SHUNT, secondary=Source.BMS)

    def feed(
        self,
        name: str,
        value: float | None,
        source: Source = Source.WATCHDOG,
        *,
        age: float = 0.0,
        period_s: float = 1.0,
    ) -> StateRecord | None:
        return self.store.apply(
            Sample(
                logical_device_id=name,
                value=value,
                source=source,
                rx_monotonic=self.clock.now - age,
                period_s=period_s,
            )
        )

    def record(self, name: str) -> StateRecord:
        found = self.store.get(name)
        assert found is not None
        return found

    def read(self, name: str) -> tuple[Quality, object]:
        record = self.record(name)
        return record.quality, record.value


GONE = (Quality.UNAVAILABLE, None)


@pytest.fixture
def bench() -> Bench:
    return Bench()


# --- aging ---


@pytest.mark.parametrize(
    ("age", "quality"),
    [
        (0.0, Quality.VALID),
        (3.0, Quality.VALID),
        (3.001, Quality.STALE),
        (10.0, Quality.STALE),
        (10.001, Quality.UNAVAILABLE),
        (86_400.0, Quality.UNAVAILABLE),
    ],
)
@pytest.mark.parametrize("period", [0.1, 1.0])
def test_fast_field_boundaries(bench: Bench, age: float, quality: Quality, period: float) -> None:
    bench.feed(L1, 120.0, period_s=period)
    bench.clock.advance(age)
    assert bench.read(L1) == (quality, None if quality is Quality.UNAVAILABLE else 120.0)


@pytest.mark.parametrize(
    ("missed", "quality"),
    [
        (3.0, Quality.VALID),
        (3.01, Quality.STALE),
        (10.0, Quality.STALE),
        (10.01, Quality.UNAVAILABLE),
    ],
)
def test_slow_field_ages_in_missed_periods(bench: Bench, missed: float, quality: Quality) -> None:
    bench.store.register("tank.fresh", primary=Source.BLE, period_s=60.0)
    bench.feed("tank.fresh", 33, Source.BLE, period_s=60.0)
    bench.clock.advance(60.0 * missed)
    assert bench.read("tank.fresh")[0] is quality


def test_l1_and_l2_age_independently(bench: Bench) -> None:
    power = bench.store.combined_power
    bench.feed(L1, 100.0)
    bench.feed(L2, 200.0)
    assert power(L1, L2) == 300.0
    bench.clock.advance(3.5)
    bench.feed(L2, 210.0)
    assert bench.read(L1) == (Quality.STALE, 100.0)
    assert bench.read(L2) == (Quality.VALID, 210.0)
    assert power(L1, L2) is None
    bench.clock.advance(7.0)
    bench.feed(L2, 220.0)
    assert bench.read(L1) == GONE
    assert bench.read(L2) == (Quality.VALID, 220.0)
    assert power(L1, L2) is None, "one leg must never pass for the total"


def test_a_snapshot_ages_without_any_background_task(bench: Bench) -> None:
    bench.feed(L1, 100.0)
    bench.clock.advance(11.0)
    record = next(r for r in bench.store.snapshot().records if r.logical_device_id == L1)
    assert (record.quality, record.value) == GONE


# --- missing is never zero ---


def test_null_is_unavailable_and_zero_is_zero(bench: Bench) -> None:
    assert bench.read(L1) == GONE, "before any sample"
    bench.feed(L1, 0.0)
    assert bench.read(L1) == (Quality.VALID, 0.0)
    bench.feed(L1, None)
    assert bench.read(L1) == GONE
    bench.feed(L2, 50.0)
    assert bench.store.combined_power(L1, L2) is None


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_is_never_valid(bench: Bench, bad: float) -> None:
    bench.feed(L1, bad)
    assert bench.read(L1)[0] is not Quality.VALID


def test_restored_value_is_never_valid(bench: Bench) -> None:
    bench.store.restore(L1, 42.0)
    record = bench.record(L1)
    assert (record.quality, record.source) == (Quality.STALE, Source.RESTORED)
    bench.clock.advance(11.0)
    assert bench.read(L1) == GONE


def test_live_replaces_restored_but_not_the_reverse(bench: Bench) -> None:
    bench.store.restore(L1, 42.0)
    bench.feed(L1, 7.0)
    assert bench.read(L1) == (Quality.VALID, 7.0)
    bench.store.restore(L1, 42.0)
    assert bench.read(L1) == (Quality.VALID, 7.0)


def test_backlogged_sample_is_not_fresh(bench: Bench) -> None:
    bench.feed(L1, 5.0, age=5.0)
    assert bench.read(L1)[0] is not Quality.VALID


def test_sample_from_the_future_cannot_extend_validity(bench: Bench) -> None:
    bench.feed(L1, 5.0, age=-3600.0)
    bench.clock.advance(11.0)
    assert bench.read(L1)[0] is Quality.UNAVAILABLE


# --- ownership ---


def test_unowned_source_is_refused(bench: Bench) -> None:
    revision = bench.store.state_revision
    assert bench.feed(L1, 9.0, Source.INVERTER) is None
    assert bench.feed("never.registered", 9.0) is None
    assert bench.store.state_revision == revision
    assert bench.store.get("never.registered") is None


def test_secondary_only_when_primary_is_not_valid(bench: Bench) -> None:
    bench.feed(VOLTS, 13.0, Source.SHUNT)
    bench.feed(VOLTS, 13.0, Source.BMS)
    record = bench.record(VOLTS)
    assert (record.source, record.quality) == (Source.SHUNT, Quality.VALID)
    bench.clock.advance(4.0)
    bench.feed(VOLTS, 12.5, Source.BMS)
    record = bench.record(VOLTS)
    assert (record.source, record.value, record.quality) == (Source.BMS, 12.5, Quality.VALID)
    bench.feed(VOLTS, None, Source.SHUNT)
    assert bench.read(VOLTS) == (Quality.VALID, 12.5)


def test_two_valid_owners_that_disagree_conflict(bench: Bench) -> None:
    bench.feed(VOLTS, 13.0, Source.SHUNT)
    bench.feed(VOLTS, 11.0, Source.BMS)
    assert bench.read(VOLTS)[0] is Quality.CONFLICT
    bench.clock.advance(4.0)
    bench.feed(VOLTS, 13.0, Source.SHUNT)
    assert bench.read(VOLTS) == (Quality.VALID, 13.0)


def test_a_conflict_names_both_readings_and_nothing_else_does(bench: Bench) -> None:
    bench.feed(VOLTS, 13.0, Source.SHUNT)
    assert bench.record(VOLTS).candidates == ()
    bench.feed(VOLTS, 11.0, Source.BMS)
    named = [(c.source, c.value) for c in bench.record(VOLTS).candidates]
    assert named == [(Source.SHUNT, 13.0), (Source.BMS, 11.0)]
    bench.clock.advance(4.0)
    bench.feed(VOLTS, 13.0, Source.SHUNT)
    assert bench.record(VOLTS).candidates == ()


def test_age_is_the_age_of_the_value_shown(bench: Bench) -> None:
    assert bench.store.age_s(bench.record(L1)) is None
    bench.feed(L1, 100.0, age=1.5)
    bench.clock.advance(2.0)
    assert bench.store.age_s(bench.record(L1)) == 3.5
    bench.feed(L1, None)
    assert bench.store.age_s(bench.record(L1)) is None


def test_reported_tells_a_field_nobody_mentions_from_one_that_is_missing(bench: Bench) -> None:
    assert bench.record(L1).reported is False
    bench.feed(L1, None)
    assert (bench.read(L1), bench.record(L1).reported) == (GONE, True)
    bench.store.set_link(Source.WATCHDOG, False)
    assert bench.record(L1).reported is True, "it did exist"
    assert bench.record(L2).reported is False


def test_source_health_tells_a_dead_source_from_a_dead_sensor(bench: Bench) -> None:
    def watchdog() -> tuple[bool, Quality | None]:
        status = bench.store.sources()[Source.WATCHDOG]
        return status.connected, status.quality

    assert bench.store.sources() == {}, "a source that never connected is not a fault"
    bench.store.set_link(Source.WATCHDOG, True)
    assert watchdog() == (True, None)
    bench.feed(L1, 100.0)
    bench.feed(L2, None)
    assert watchdog() == (True, Quality.VALID), "one dead sensor"
    bench.clock.advance(4.0)
    assert watchdog() == (True, Quality.STALE)
    bench.clock.advance(10.0)
    assert watchdog() == (True, Quality.UNAVAILABLE)
    bench.store.set_link(Source.WATCHDOG, False)
    assert watchdog() == (False, None)


def test_conflict_is_not_usable_as_power(bench: Bench) -> None:
    bench.feed(L1, 100.0)
    bench.feed(VOLTS, 100.0, Source.SHUNT)
    bench.feed(VOLTS, 900.0, Source.BMS)
    assert bench.store.combined_power(L1, VOLTS) is None


# --- link loss ---


def test_link_loss_is_immediate_and_only_affects_its_source(bench: Bench) -> None:
    bench.feed(L1, 1.0)
    bench.feed(VOLTS, 13.0, Source.SHUNT)
    bench.store.set_link(Source.WATCHDOG, False)
    assert bench.read(L1) == GONE
    assert bench.read(VOLTS) == (Quality.VALID, 13.0)


def test_samples_are_refused_while_the_link_is_down(bench: Bench) -> None:
    """Newer than the loss, so only the state of the link says not to believe it."""
    bench.store.set_link(Source.WATCHDOG, False)
    bench.clock.advance(1.0)
    assert bench.feed(L1, 100.0) is None
    assert bench.read(L1) == GONE
    bench.feed(VOLTS, 13.0, Source.SHUNT)
    assert bench.read(VOLTS) == (Quality.VALID, 13.0), "another source is not affected"
    bench.store.set_link(Source.WATCHDOG, True)
    assert bench.read(L1) == GONE, "and it was not kept for later"
    bench.feed(L1, 101.0)
    assert bench.read(L1) == (Quality.VALID, 101.0)


def test_reconnect_does_not_revive_old_values(bench: Bench) -> None:
    bench.feed(L1, 100.0)
    bench.clock.advance(0.5)
    bench.store.set_link(Source.WATCHDOG, False)
    bench.clock.advance(0.5)
    bench.store.set_link(Source.WATCHDOG, True)
    assert bench.read(L1) == GONE
    bench.feed(L1, 101.0, age=0.75)  # queued before the loss, delivered after it
    assert bench.read(L1) == GONE
    bench.feed(L1, 102.0)
    assert bench.read(L1) == (Quality.VALID, 102.0)


@pytest.mark.parametrize("step", [-5.0, math.nan])
def test_a_clock_that_steps_back_or_breaks_makes_values_unavailable(
    bench: Bench, step: float
) -> None:
    """A negative age must not count as fresh, so this fails closed, as the gatekeeper does."""
    bench.feed(L1, 100.0)
    bench.clock.now = bench.clock.now + step
    assert bench.read(L1) == GONE


def test_the_last_valid_time_survives_a_reconnect_that_brings_only_nulls(bench: Bench) -> None:
    bench.feed(L1, 100.0)
    valid_at = bench.clock.now
    bench.clock.advance(1.0)
    bench.store.set_link(Source.WATCHDOG, False)
    bench.store.set_link(Source.WATCHDOG, True)
    bench.clock.advance(1.0)
    bench.feed(L1, None)
    record = bench.record(L1)
    assert (record.quality, record.value) == GONE
    assert record.last_valid_sample_monotonic == valid_at
    assert record.last_rx_monotonic == bench.clock.now


def test_pending_is_shown_beside_the_value_and_never_as_the_value(bench: Bench) -> None:
    bench.feed(L1, 1.0)
    request = uuid4()
    bench.store.set_pending(L1, request, 0.0)
    record = bench.record(L1)
    assert (record.value, record.pending_command_id, record.requested_value) == (1.0, request, 0.0)
    bench.store.clear_pending(L1)
    record = bench.record(L1)
    assert (record.pending_command_id, record.requested_value) == (None, None)


def test_link_loss_clears_pending(bench: Bench) -> None:
    bench.feed(L1, 1.0)
    bench.store.set_pending(L1, uuid4(), 0.0)
    bench.store.set_link(Source.WATCHDOG, False)
    assert bench.record(L1).pending_command_id is None


# --- revisions and deltas ---


def test_losing_the_second_source_keeps_a_request_in_flight(bench: Bench) -> None:
    request = uuid4()
    bench.store.set_pending(VOLTS, request, 12.0)
    bench.store.set_link(Source.BMS, False)
    assert bench.record(VOLTS).pending_command_id == request
    bench.store.set_link(Source.SHUNT, False)
    assert bench.record(VOLTS).pending_command_id is None


def test_revision_and_seq_only_go_up(bench: Bench) -> None:
    revisions, seqs = [bench.store.state_revision], []
    for step in range(200):
        bench.feed(L1 if step % 3 else L2, None if step % 7 == 0 else float(step))
        bench.clock.advance(0.0 if step % 5 else 4.0)
        bench.store.age()
        record = bench.record(L1)
        assert record.state_revision <= bench.store.state_revision
        revisions.append(bench.store.state_revision)
        seqs.append(record.seq)
    assert revisions == sorted(revisions)
    assert seqs == sorted(seqs)
    assert seqs[-1] > seqs[0]


def test_two_boots_have_different_ids() -> None:
    assert Bench().store.boot_id != Bench().store.boot_id


def follow(start: Snapshot, deltas: Sequence[Delta]) -> tuple[int, dict[str, StateRecord]]:
    """What a client that follows the protocol would hold."""
    state = {r.logical_device_id: r for r in start.records}
    revision = start.revision
    for delta in deltas:
        if delta.revision <= revision:
            continue
        assert delta.prev_revision == revision, "gap"
        revision = delta.revision
        state |= {r.logical_device_id: r for r in delta.records}
    return revision, state


def test_snapshot_plus_deltas_equals_the_store(bench: Bench) -> None:
    bench.feed(L1, 1.0)
    start = bench.store.snapshot()
    for step in range(100):
        bench.feed(L1 if step % 2 else L2, float(step))
        bench.clock.advance(0.7)
        if step == 50:
            bench.store.set_link(Source.WATCHDOG, False)
            bench.store.set_link(Source.WATCHDOG, True)
    deltas = bench.store.deltas_since(start.revision)
    assert deltas is not None
    end = bench.store.snapshot()
    assert follow(start, deltas) == (end.revision, {r.logical_device_id: r for r in end.records})
    assert bench.store.deltas_since(end.revision) == []


def test_aging_is_visible_to_delta_clients(bench: Bench) -> None:
    bench.feed(L1, 1.0)
    revision = bench.store.state_revision
    bench.clock.advance(3.5)
    bench.store.age()
    deltas = bench.store.deltas_since(revision)
    assert deltas
    assert deltas[-1].records[0].quality is Quality.STALE


def test_dropped_history_and_unknown_revisions_are_gaps(clock: FakeClock) -> None:
    store = StateStore(clock=clock, max_deltas=4)
    store.register("x", primary=Source.BLE)
    start = store.state_revision
    for value in range(10):
        clock.advance(0.01)
        store.apply(
            Sample(logical_device_id="x", value=value, source=Source.BLE, rx_monotonic=clock.now)
        )
    assert store.deltas_since(start) is None
    assert store.deltas_since(store.state_revision + 1) is None, "a revision from another boot"
    recent = store.deltas_since(store.state_revision - 4)
    assert recent is not None
    assert len(recent) == 4


async def test_slow_subscriber_is_told_about_the_gap(bench: Bench) -> None:
    subscription = bench.store.subscribe()
    for value in range(5000):
        bench.feed(L1, float(value))
    seen = 0
    while await asyncio.wait_for(subscription.get(), 1) is not None:
        seen += 1
        assert seen < 5000, "every delta was buffered: the queue is not bounded"
    start = bench.store.snapshot()
    bench.feed(L1, -1.0)
    after = await asyncio.wait_for(subscription.get(), 1)
    assert after is not None
    assert after.prev_revision == start.revision
