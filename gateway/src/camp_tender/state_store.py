"""The authoritative in-memory state (ADR-7).

Each field has one primary and at most one secondary owner. Quality is always
derived from the clock when it is read, so a stuck background task cannot leave
old data looking valid.

Conflict rule: when both owners are valid and disagree by more than the field's
tolerance, the record carries the primary's value with quality ``conflict``. That
is not ``valid``, so nothing downstream may treat it as a good reading.

Use the store only from the event loop thread. No method awaits, so every read
and write is atomic with respect to other tasks.
"""

from __future__ import annotations

import asyncio
import logging
import math
import secrets
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from types import TracebackType
from typing import Self
from uuid import UUID

from pydantic import Field

from camp_tender.drivers.base import Sample
from camp_tender.models import Candidate, Frozen, Quality, Source, StateRecord, StateValue

logger = logging.getLogger(__name__)

STALE_AFTER_PERIODS = 3.0
UNAVAILABLE_AFTER_PERIODS = 10.0
MIN_PERIOD_S = 1.0
"""Faster sources still get 3 s and 10 s, so one busy moment does not flap quality."""

SUBSCRIPTION_BUFFER = 256


class Snapshot(Frozen):
    boot_id: str
    revision: int = Field(ge=0)
    connection_epoch: int = Field(ge=0)
    inventory_epoch: int = Field(ge=0)
    records: tuple[StateRecord, ...]


class SourceStatus(Frozen):
    """One source as a whole, so a client can tell a dead source from a dead sensor."""

    connected: bool
    """Its transport is up. That alone does not mean that it is sending anything."""
    quality: Quality | None
    """The best of its readings, or None if it has sent none since it connected."""


class Delta(Frozen):
    """Everything that changed in one step. ``records`` is empty for an epoch change."""

    prev_revision: int = Field(ge=0)
    revision: int = Field(ge=0)
    connection_epoch: int = Field(ge=0)
    inventory_epoch: int = Field(ge=0)
    records: tuple[StateRecord, ...]


class Subscription:
    """A bounded feed of deltas for one consumer.

    ``get`` returns ``None`` when deltas were lost. The consumer must then take a
    new snapshot and skip any delta at or below that snapshot's revision.
    """

    def __init__(self, on_close: Callable[[Subscription], None], max_buffer: int) -> None:
        if max_buffer < 1:
            raise ValueError("max_buffer must be at least 1")
        self._on_close = on_close
        self._max_buffer = max_buffer
        self._buffer: deque[Delta] = deque()
        self._gap = False
        self._ready = asyncio.Event()

    def push(self, delta: Delta) -> None:
        if self._gap:
            return
        if len(self._buffer) >= self._max_buffer:
            self._buffer.clear()
            self._gap = True
        else:
            self._buffer.append(delta)
        self._ready.set()

    async def get(self) -> Delta | None:
        await self._ready.wait()
        if self._gap:
            self._gap = False
            self._ready.clear()
            return None
        delta = self._buffer.popleft()
        if not self._buffer:
            self._ready.clear()
        return delta

    def close(self) -> None:
        self._on_close(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


@dataclass(frozen=True, slots=True)
class _Reading:
    """The last accepted sample from one source."""

    value: StateValue | None
    hardware_id: str | None
    period_s: float
    rx: float
    last_valid_rx: float | None
    connection_epoch: int
    inventory_epoch: int
    vouched: bool


@dataclass(slots=True)
class _Tracked:
    primary: Source
    secondary: Source | None
    period_s: float
    tolerance: float
    record: StateRecord
    readings: dict[Source, _Reading] = field(default_factory=dict)
    reported: bool = False
    restored: tuple[StateValue, float] | None = None
    pending: tuple[UUID, StateValue] | None = None

    def owners(self) -> tuple[Source, ...]:
        return (self.primary,) if self.secondary is None else (self.primary, self.secondary)


def _is_finite(value: StateValue | None) -> bool:
    return not isinstance(value, float) or math.isfinite(value)


def _is_number(value: StateValue | None) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _quality(value: StateValue | None, rx: float, period_s: float, now: float) -> Quality:
    period = max(period_s, MIN_PERIOD_S)
    age = now - rx
    # Written so that a NaN age, or one made negative by the clock stepping back, is refused.
    if value is None or not 0 <= age <= UNAVAILABLE_AFTER_PERIODS * period:
        return Quality.UNAVAILABLE
    return Quality.STALE if age > STALE_AFTER_PERIODS * period else Quality.VALID


def _disagree(a: StateValue | None, b: StateValue | None, tolerance: float) -> bool:
    if isinstance(a, int | float) and isinstance(b, int | float) and _is_number(a) is _is_number(b):
        return abs(a - b) > tolerance
    return type(a) is not type(b) or a != b


class StateStore:
    def __init__(
        self,
        *,
        boot_id: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_deltas: int = 1024,
    ) -> None:
        self._boot_id = boot_id if boot_id is not None else secrets.token_hex(8)
        self._clock = clock
        self._fields: dict[str, _Tracked] = {}
        self._revision = 0
        self._connection_epoch = 0
        self._inventory_epoch = 0
        self._deltas: deque[Delta] = deque(maxlen=max_deltas)
        self._subscriptions: set[Subscription] = set()
        self._down_at: dict[Source, float] = {}
        self._is_down: set[Source] = set()
        self._linked: set[Source] = set()

    @property
    def boot_id(self) -> str:
        return self._boot_id

    @property
    def state_revision(self) -> int:
        return self._revision

    @property
    def connection_epoch(self) -> int:
        return self._connection_epoch

    @property
    def inventory_epoch(self) -> int:
        return self._inventory_epoch

    def register(
        self,
        logical_device_id: str,
        *,
        primary: Source,
        secondary: Source | None = None,
        period_s: float = 1.0,
        tolerance: float = 0.0,
    ) -> None:
        """Declare a field and its owners. It is unavailable until a sample arrives."""
        if logical_device_id in self._fields:
            raise ValueError(f"{logical_device_id} already has owners")
        if primary is secondary or Source.RESTORED in (primary, secondary):
            raise ValueError("owners must be two different live sources")
        if not (math.isfinite(period_s) and period_s > 0):
            raise ValueError("period_s must be finite and positive")
        if not (math.isfinite(tolerance) and tolerance >= 0):
            raise ValueError("tolerance must be finite and not negative")
        initial = StateRecord(
            logical_device_id=logical_device_id,
            source=primary,
            quality=Quality.UNAVAILABLE,
            boot_id=self._boot_id,
            connection_epoch=self._connection_epoch,
            inventory_epoch=self._inventory_epoch,
            seq=0,
            state_revision=self._revision,
        )
        tracked = _Tracked(primary, secondary, period_s, tolerance, initial)
        self._fields[logical_device_id] = tracked
        self._commit([(tracked, initial)])

    def apply(self, sample: Sample) -> StateRecord | None:
        """Take one sample. Returns ``None`` when it is refused, leaving the old value to age."""
        tracked = self._fields.get(sample.logical_device_id)
        if tracked is None or sample.source not in tracked.owners():
            logger.debug("refused %s from %s", sample.logical_device_id, sample.source)
            return None
        # Only an explicit period overrides the registered one.
        period = sample.period_s if "period_s" in sample.model_fields_set else tracked.period_s
        if not (_is_finite(sample.value) and math.isfinite(period) and period > 0):
            return None
        rx = sample.rx_monotonic
        previous = tracked.readings.get(sample.source)
        if (
            sample.source in self._is_down
            or not math.isfinite(rx)
            or rx > self._clock()  # would extend validity past the real age
            or rx < self._down_at.get(sample.source, -math.inf)  # queued before the link was lost
            or (previous is not None and rx < previous.rx)
        ):
            return None
        last_valid = previous.last_valid_rx if previous is not None else None
        tracked.readings[sample.source] = _Reading(
            value=sample.value,
            hardware_id=sample.hardware_id,
            period_s=period,
            rx=rx,
            last_valid_rx=rx if sample.value is not None else last_valid,
            connection_epoch=self._connection_epoch,
            inventory_epoch=self._inventory_epoch,
            vouched=sample.vouched,
        )
        tracked.reported = True
        tracked.restored = None
        self._refresh([tracked])
        return tracked.record

    def set_link(self, source: Source, up: bool) -> None:
        """Losing a link drops its readings at once and refuses samples until it is back."""
        if up:
            self._is_down.discard(source)
            self._linked.add(source)
            return
        self._is_down.add(source)
        self._down_at[source] = self._clock()
        affected = [t for t in self._fields.values() if source in t.owners()]
        for tracked in affected:
            tracked.readings.pop(source, None)
            # Commands travel by the primary source. Another one's link says nothing about them.
            if source is tracked.primary:
                tracked.pending = None
        self._refresh(affected)

    def set_connection_epoch(self, epoch: int) -> None:
        if epoch == self._connection_epoch:
            return
        if epoch < 0:
            raise ValueError("epoch must not be negative")
        self._connection_epoch = epoch
        # A command from an earlier connection can never complete.
        for tracked in self._fields.values():
            tracked.pending = None
        self._commit(self._changed(self._fields.values()))

    def set_inventory_epoch(self, epoch: int) -> None:
        if epoch == self._inventory_epoch:
            return
        if epoch < 0:
            raise ValueError("epoch must not be negative")
        self._inventory_epoch = epoch
        self._commit(self._changed(self._fields.values()))

    def restore(self, logical_device_id: str, value: StateValue) -> None:
        """Offer a remembered value. It is never valid, and any live sample replaces it."""
        tracked = self._fields[logical_device_id]
        if not _is_finite(value):
            raise ValueError("a restored value must be finite")
        if tracked.readings:
            return
        tracked.restored = (value, self._clock())
        self._refresh([tracked])

    def set_pending(self, logical_device_id: str, request_id: UUID, requested: StateValue) -> None:
        """Show a request in flight. The record's ``value`` stays what was last observed."""
        tracked = self._fields[logical_device_id]
        tracked.pending = (request_id, requested)
        self._refresh([tracked])

    def clear_pending(self, logical_device_id: str, request_id: UUID | None = None) -> None:
        """Clear a request. With ``request_id``, only if it is still that one."""
        tracked = self._fields[logical_device_id]
        if tracked.pending is None or request_id not in (None, tracked.pending[0]):
            return
        tracked.pending = None
        self._refresh([tracked])

    def age(self) -> None:
        self._refresh(self._fields.values())

    def get(self, logical_device_id: str) -> StateRecord | None:
        tracked = self._fields.get(logical_device_id)
        if tracked is None:
            return None
        self._refresh([tracked])
        return tracked.record

    def age_s(self, record: StateRecord) -> float | None:
        """How old the value in ``record`` is now, or ``None`` if nobody knows."""
        if record.value is None or record.vouched or record.last_rx_monotonic is None:
            return None
        return max(0.0, self._clock() - record.last_rx_monotonic)

    def sources(self) -> dict[Source, SourceStatus]:
        """Every source that has connected, lost its link or sent something."""
        now = self._clock()
        best: dict[Source, Quality] = {}
        order = (Quality.VALID, Quality.STALE, Quality.UNAVAILABLE)
        for tracked in self._fields.values():
            for source, reading in tracked.readings.items():
                quality = _quality(reading.value, reading.rx, reading.period_s, now)
                best[source] = min(best.get(source, quality), quality, key=order.index)
        known = self._linked | self._is_down | best.keys()
        return {
            source: SourceStatus(connected=source not in self._is_down, quality=best.get(source))
            for source in sorted(known)
        }

    def combined_power(self, l1_id: str, l2_id: str) -> float | None:
        """L1 + L2, or ``None`` unless both legs are valid now. Never half of a total."""
        if l1_id == l2_id:
            raise ValueError("the two legs must be different fields")
        total = 0.0
        for leg in (l1_id, l2_id):
            record = self.get(leg)
            if record is None or record.quality is not Quality.VALID:
                return None
            if not isinstance(record.value, int | float) or isinstance(record.value, bool):
                return None
            total += record.value
        return total

    def snapshot(self) -> Snapshot:
        self.age()
        return Snapshot(
            boot_id=self._boot_id,
            revision=self._revision,
            connection_epoch=self._connection_epoch,
            inventory_epoch=self._inventory_epoch,
            records=tuple(t.record for t in self._fields.values()),
        )

    def deltas_since(self, revision: int) -> list[Delta] | None:
        """Deltas after ``revision``, or ``None`` if some are gone and a snapshot is needed."""
        self.age()
        if revision == self._revision:
            return []
        if revision > self._revision or not self._deltas:
            return None
        if revision < self._deltas[0].prev_revision:
            return None
        return [d for d in self._deltas if d.revision > revision]

    def subscribe(self, max_buffer: int = SUBSCRIPTION_BUFFER) -> Subscription:
        """Subscribe before taking a snapshot, so nothing is lost in between."""
        subscription = Subscription(self._subscriptions.discard, max_buffer)
        self._subscriptions.add(subscription)
        return subscription

    def _refresh(self, tracked: Iterable[_Tracked]) -> None:
        changes = self._changed(tracked)
        if changes:
            self._commit(changes)

    def _changed(self, tracked: Iterable[_Tracked]) -> list[tuple[_Tracked, StateRecord]]:
        now = self._clock()
        built = [(t, self._build(t, now)) for t in tracked]
        return [(t, record) for t, record in built if record != t.record]

    def _build(self, tracked: _Tracked, now: float) -> StateRecord:
        """The record as of ``now``. It keeps the old seq and revision, so equal means unchanged."""
        old = tracked.record
        source, quality = self._resolve(tracked, now)
        reading = tracked.readings.get(source)
        value: StateValue | None = None
        if quality is not Quality.UNAVAILABLE:
            if source is Source.RESTORED and tracked.restored is not None:
                value = tracked.restored[0]
            elif reading is not None:
                value = reading.value
        candidates = (
            tuple(
                Candidate(source=owner, value=tracked.readings[owner].value)
                for owner in tracked.owners()
            )
            if quality is Quality.CONFLICT
            else ()
        )
        changed = type(value) is not type(old.value) or value != old.value
        pending = tracked.pending
        return StateRecord(
            logical_device_id=old.logical_device_id,
            hardware_id=reading.hardware_id if reading else old.hardware_id,
            value=value,
            source=source,
            quality=quality,
            boot_id=self._boot_id,
            connection_epoch=reading.connection_epoch if reading else old.connection_epoch,
            inventory_epoch=reading.inventory_epoch if reading else old.inventory_epoch,
            seq=old.seq,
            state_revision=old.state_revision,
            last_rx_monotonic=reading.rx if reading else old.last_rx_monotonic,
            # A reading made only of nulls since a reconnect keeps the last valid time it had.
            last_valid_sample_monotonic=(
                reading.last_valid_rx
                if reading is not None and reading.last_valid_rx is not None
                else old.last_valid_sample_monotonic
            ),
            last_change_monotonic=now if changed else old.last_change_monotonic,
            pending_command_id=pending[0] if pending else None,
            requested_value=pending[1] if pending else None,
            reported=tracked.reported,
            vouched=value is not None and reading is not None and reading.vouched,
            candidates=candidates,
        )

    def _resolve(self, tracked: _Tracked, now: float) -> tuple[Source, Quality]:
        if tracked.restored is not None:
            value, since = tracked.restored
            quality = _quality(value, since, tracked.period_s, now)
            return Source.RESTORED, (
                Quality.UNAVAILABLE if quality is Quality.UNAVAILABLE else Quality.STALE
            )
        qualities = {
            source: _quality(reading.value, reading.rx, reading.period_s, now)
            for source, reading in tracked.readings.items()
        }
        valid = [s for s in tracked.owners() if qualities.get(s) is Quality.VALID]
        if len(valid) == 2 and _disagree(
            tracked.readings[valid[0]].value, tracked.readings[valid[1]].value, tracked.tolerance
        ):
            return tracked.primary, Quality.CONFLICT
        if valid:
            return valid[0], Quality.VALID
        for source in tracked.owners():
            if qualities.get(source) is Quality.STALE:
                return source, Quality.STALE
        return tracked.primary, Quality.UNAVAILABLE

    def _commit(self, changes: list[tuple[_Tracked, StateRecord]]) -> None:
        """Publish one step. All its records share one revision, so clients see it whole."""
        previous = self._revision
        self._revision += 1
        records = []
        for tracked, record in changes:
            tracked.record = record.model_copy(
                update={"seq": tracked.record.seq + 1, "state_revision": self._revision}
            )
            records.append(tracked.record)
        delta = Delta(
            prev_revision=previous,
            revision=self._revision,
            connection_epoch=self._connection_epoch,
            inventory_epoch=self._inventory_epoch,
            records=tuple(records),
        )
        self._deltas.append(delta)
        for subscription in self._subscriptions:
            subscription.push(delta)
