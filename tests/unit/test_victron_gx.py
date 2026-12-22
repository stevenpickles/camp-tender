"""Victron GX input: read-only, kept alive, and silent until a full publish has completed."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace
from typing import Any

import aiomqtt
import pytest
from camp_tender.drivers.base import Sample
from camp_tender.drivers.victron_gx import (
    GX_FIELDS,
    GxField,
    VictronGxDriver,
    assert_gx_topic_allowed,
)
from camp_tender.models import Quality, Source
from camp_tender.state_store import StateStore

from tests.helpers.fakes import FakeClock, Pacer, until

PORTAL = "c0619ab00000"  # made up
VOLTS = GxField("system/0/Dc/Battery/Voltage", "gx.volts", "Volts", "V", "voltage")
POWER = GxField("system/0/Dc/Pv/Power", "gx.pv", "PV", "W", "power")


class FakeGx:
    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.published: list[tuple[str, Any, int, bool]] = []
        self.queue: asyncio.Queue[Any] = asyncio.Queue()

    async def subscribe(self, topic: str, qos: int = 0) -> None:
        self.subscribed.append(topic)

    async def publish(self, topic: str, payload: Any, qos: int = 0, retain: bool = False) -> None:
        self.published.append((topic, payload, qos, retain))

    @property
    def messages(self) -> AsyncIterator[Any]:
        return self._messages()

    async def _messages(self) -> AsyncIterator[Any]:
        while True:
            item = await self.queue.get()
            if isinstance(item, Exception):
                raise item
            yield item

    def say(
        self, path: str, value: object = None, *, raw: bytes | None = None, **extra: Any
    ) -> None:
        """Publish as the GX does. ``raw`` replaces the JSON body."""
        retain = extra.pop("retain", False)
        payload = json.dumps({"value": value} | extra).encode() if raw is None else raw
        self.queue.put_nowait(
            SimpleNamespace(topic=f"N/{PORTAL}/{path}", payload=payload, retain=retain, qos=0)
        )

    def complete(self, **extra: Any) -> None:
        self.say("full_publish_completed", 1_700_000_000, **extra)


class Bench:
    def __init__(self) -> None:
        self.clock = FakeClock()
        self.pacer = Pacer(self.clock)
        self.clients: list[FakeGx] = []
        self.samples: list[Sample] = []
        self.links: list[bool] = []
        self.store = StateStore(clock=self.clock)
        for field in (VOLTS, POWER):
            self.store.register(field.logical_device_id, primary=Source.GX, period_s=30.0)
        self.driver = VictronGxDriver(
            portal_id=PORTAL,
            client_factory=self._connect,
            sink=self._on_sample,
            on_link=self._on_link,
            fields=(VOLTS, POWER),
            clock=self.clock,
            sleep=self.pacer,
        )

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[FakeGx]:
        self.clients.append(FakeGx())
        yield self.clients[-1]

    def _on_sample(self, sample: Sample) -> None:
        self.samples.append(sample)
        self.store.apply(sample)

    def _on_link(self, source: Source, up: bool) -> None:
        assert source is Source.GX
        self.links.append(up)
        self.store.set_link(source, up)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[FakeGx]:
        task = asyncio.create_task(self.driver.run())
        try:
            await until(lambda: self.pacer.waiting)
            yield self.clients[-1]
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def settle(self) -> None:
        """Let the driver take in everything that was said."""
        await until(self.clients[-1].queue.empty)
        for _ in range(5):
            await asyncio.sleep(0)

    def read(self, field: GxField = VOLTS) -> tuple[Quality, object]:
        record = self.store.get(field.logical_device_id)
        assert record is not None
        return record.quality, record.value


GONE = (Quality.UNAVAILABLE, None)


@pytest.fixture
def bench() -> Bench:
    return Bench()


# --- what may be published ---


@pytest.mark.parametrize(
    "topic",
    [
        f"W/{PORTAL}/system/0/Dc/Battery/Voltage",
        f"W/{PORTAL}/keepalive",
        f"w/{PORTAL}/keepalive",
        f"R/{PORTAL}/system/0/Serial",
        f"R/{PORTAL}/keepalive/x",
        f"x/R/{PORTAL}/keepalive",
        f"R/{PORTAL}/keepalive\n",
        f"R/{PORTAL}/../W/{PORTAL}/keepalive",
        "R/+/keepalive",
        "R/#",
        "R//keepalive",
        f"N/{PORTAL}/keepalive",
        "",
    ],
)
def test_only_the_keepalive_topic_is_allowed(topic: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - any refusal will do
        assert_gx_topic_allowed(topic)


def test_the_keepalive_topic_is_allowed() -> None:
    assert_gx_topic_allowed(f"R/{PORTAL}/keepalive")


@pytest.mark.parametrize("portal", ["+", "#", "", "a/b", "x/keepalive\nW"])
def test_a_portal_id_cannot_widen_the_topics(portal: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        VictronGxDriver(
            portal_id=portal,
            client_factory=lambda: None,  # type: ignore[arg-type, return-value]
            sink=lambda sample: None,
            on_link=lambda source, up: None,
        )


async def test_a_long_session_publishes_only_keepalives(bench: Bench) -> None:
    async with bench.running() as gx:
        for _ in range(20):
            gx.say(VOLTS.path, 13.2)
            gx.complete()
            await bench.settle()
            assert await bench.pacer.step() == 30.0
    assert gx.subscribed == [f"N/{PORTAL}/#"]
    assert len(gx.published) == 21
    assert {(t, q, r) for t, _, q, r in gx.published} == {(f"R/{PORTAL}/keepalive", 0, False)}


# --- the completion gate ---


async def test_nothing_is_reported_before_the_full_publish_completes(bench: Bench) -> None:
    async with bench.running() as gx:
        gx.say(VOLTS.path, 13.2)
        gx.say(POWER.path, 400)
        await bench.settle()
        assert not bench.driver.connected
        assert bench.samples == []
        assert bench.read() == GONE
        gx.complete()
        await bench.settle()
        assert bench.driver.connected
        assert bench.read() == (Quality.VALID, 13.2)
        assert bench.read(POWER) == (Quality.VALID, 400.0)
        gx.say(VOLTS.path, 13.3)
        await bench.settle()
        assert bench.read() == (Quality.VALID, 13.3)


async def test_someone_elses_completion_does_not_open_the_gate(bench: Bench) -> None:
    async with bench.running() as gx:
        gx.say(VOLTS.path, 13.2)
        gx.complete(**{"full-publish-completed-echo": "another client"})
        await bench.settle()
        assert not bench.driver.connected
        assert bench.samples == []


async def test_a_held_value_is_as_old_as_when_it_arrived(bench: Bench) -> None:
    async with bench.running() as gx:
        gx.say(VOLTS.path, 13.2)
        await bench.settle()
        arrived = bench.clock.now
        bench.clock.advance(20.0)
        gx.complete()
        await bench.settle()
    assert bench.samples[0].rx_monotonic == arrived


async def test_reconnect_starts_from_nothing(bench: Bench) -> None:
    async with bench.running() as gx:
        gx.say(VOLTS.path, 13.2)
        gx.complete()
        await bench.settle()
        gx.queue.put_nowait(aiomqtt.MqttError("lost"))
        await until(lambda: not bench.driver.connected)
        assert bench.read() == GONE, "unavailable at once, not when it has aged"
        while len(bench.clients) == 1:
            await bench.pacer.step()
        await until(lambda: bench.clients[1].published)
        again = bench.clients[1]
        assert again.subscribed == [f"N/{PORTAL}/#"]
        assert again.published[0][0] == f"R/{PORTAL}/keepalive", "asks for a full publish"
        again.say(VOLTS.path, 12.9)
        await bench.settle()
        assert bench.read() == GONE
        again.complete()
        await bench.settle()
        assert bench.read() == (Quality.VALID, 12.9)
        assert bench.read(POWER) == GONE, "not republished, so not known"
    assert bench.links[-1] is False


# --- values ---


@pytest.mark.parametrize(
    "raw",
    [b'{"value": null}', b"", b"{}", b"not json", b"[]", b'{"value": "13.2"}', b'{"value": NaN}',
     b'{"value": true}', b'{"value": []}'],
)  # fmt: skip
async def test_null_and_nonsense_are_unavailable_and_never_zero(bench: Bench, raw: bytes) -> None:
    async with bench.running() as gx:
        gx.say(VOLTS.path, 13.2)
        gx.complete()
        gx.say(VOLTS.path, raw=raw)
        await bench.settle()
        assert bench.samples[-1].value is None
        assert bench.read() == GONE


async def test_zero_is_a_reading(bench: Bench) -> None:
    async with bench.running() as gx:
        gx.complete()
        gx.say(POWER.path, 0)
        await bench.settle()
        assert bench.read(POWER) == (Quality.VALID, 0.0)


async def test_retained_and_foreign_messages_are_ignored(bench: Bench) -> None:
    """A GX publishes nothing retained, so a retained message is not live data."""
    async with bench.running() as gx:
        gx.complete()
        gx.say(VOLTS.path, 99.0, retain=True)
        gx.say("vebus/276/Mode", 3)
        gx.queue.put_nowait(
            SimpleNamespace(
                topic=f"N/other/{VOLTS.path}", payload=b'{"value": 99}', retain=False, qos=0
            )
        )
        await bench.settle()
        assert bench.samples == []


async def test_retained_completion_does_not_open_the_gate(bench: Bench) -> None:
    async with bench.running() as gx:
        gx.complete(retain=True)
        await bench.settle()
        assert not bench.driver.connected


async def test_a_gx_that_goes_quiet_ages_out(bench: Bench) -> None:
    async with bench.running() as gx:
        gx.say(VOLTS.path, 13.2)
        gx.complete()
        await bench.settle()
        bench.clock.advance(91.0)
        assert bench.read()[0] is Quality.STALE
        bench.clock.advance(210.0)
        assert bench.read() == GONE


@pytest.mark.parametrize("completed_once", [True, False])
async def test_a_gx_that_stops_completing_is_dropped(bench: Bench, completed_once: bool) -> None:
    """Values still arrive, but nothing shows that they are the whole and current picture."""
    async with bench.running() as gx:
        if completed_once:
            gx.complete()
        for _ in range(2):
            gx.say(VOLTS.path, 13.2)
            await bench.settle()
            await bench.pacer.step()
        gx.say(VOLTS.path, 13.2)
        await bench.settle()
        assert bench.driver.connected is completed_once, "60 s is not yet too long"
        assert len(bench.clients) == 1
        await bench.pacer.step()
        await until(lambda: bench.links and not bench.links[-1])
        assert not bench.driver.connected
        assert bench.read() == GONE
        await bench.pacer.step()
        await until(lambda: len(bench.clients) == 2, "it reconnects")


def test_shipped_fields_guess_no_device_instance() -> None:
    assert GX_FIELDS
    assert all(field.path.startswith("system/0/") for field in GX_FIELDS)
    assert len({field.logical_device_id for field in GX_FIELDS}) == len(GX_FIELDS)
