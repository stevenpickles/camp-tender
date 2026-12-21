"""MQTT output: telemetry only, never retained, and deaf to everything."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import aiomqtt
import pytest
from camp_tender.drivers.base import Sample
from camp_tender.models import Source
from camp_tender.mqtt_pub import (
    MqttPublisher,
    TelemetryEntity,
    publish_client_factory,
    state_topic,
    status_topic,
)
from camp_tender.state_store import StateStore

from tests.helpers.fakes import FakeClock, Pacer, until

ENTITIES = (
    TelemetryEntity("power.l1", "L1 power", unit="W", device_class="power"),
    TelemetryEntity("light.kitchen", "Kitchen light", component="binary_sensor"),
)


class FakeClient:
    """Records publishes. Anything that listens is a failure."""

    def __init__(self) -> None:
        self.published: list[tuple[str, Any, int, bool]] = []
        self.error: Exception | None = None

    async def publish(self, topic: str, payload: Any, qos: int = 0, retain: bool = False) -> None:
        if self.error is not None:
            raise self.error
        self.published.append((topic, payload, qos, retain))

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the publisher used client.{name}")

    def last(self, topic: str) -> Any:
        return [payload for sent, payload, _, _ in self.published if sent == topic][-1]


class Bench:
    def __init__(self) -> None:
        self.clock = FakeClock()
        self.pacer = Pacer(self.clock)
        self.store = StateStore(clock=self.clock)
        self.store.register("power.l1", primary=Source.WATCHDOG)
        self.store.register("light.kitchen", primary=Source.IDS_CAN)
        self.clients: list[FakeClient] = []
        self.publisher = MqttPublisher(
            store=self.store,
            client_factory=self._connect,
            entities=ENTITIES,
            clock=self.clock,
            sleep=self.pacer,
        )

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[FakeClient]:
        self.clients.append(FakeClient())
        yield self.clients[-1]

    @asynccontextmanager
    async def running(self) -> AsyncIterator[FakeClient]:
        task = asyncio.create_task(self.publisher.run())
        try:
            await until(lambda: self.pacer.waiting)
            yield self.clients[-1]
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def feed(self, value: float | bool | None, name: str = "power.l1") -> None:
        source = Source.WATCHDOG if name == "power.l1" else Source.IDS_CAN
        self.store.apply(
            Sample(logical_device_id=name, value=value, source=source, rx_monotonic=self.clock.now)
        )


@pytest.fixture
def bench() -> Bench:
    return Bench()


async def test_everything_is_qos_0_and_not_retained(bench: Bench) -> None:
    bench.feed(120.0)
    async with bench.running() as client:
        for step in range(130):
            bench.feed(float(step))
            await bench.pacer.step()
    assert len(client.published) > 100
    assert {(qos, retain) for _, _, qos, retain in client.published} == {(0, False)}


async def test_missing_reading_is_published_as_null_never_zero_or_the_old_value(
    bench: Bench,
) -> None:
    topic = state_topic("camp-tender", "power.l1")
    async with bench.running() as client:
        assert json.loads(client.last(topic))["value"] is None, "before the first sample"
        bench.feed(120.0)
        await bench.pacer.step()
        assert json.loads(client.last(topic)) == {
            "value": 120.0,
            "quality": "valid",
            "source": "watchdog",
        }
        for _ in range(5):  # no more samples: it goes stale after 3 s
            await bench.pacer.step()
        assert json.loads(client.last(topic))["value"] is None
        assert json.loads(client.last(topic))["quality"] == "stale"
        bench.feed(0.0)
        await bench.pacer.step()
        assert json.loads(client.last(topic))["value"] == 0.0, "a real zero is a reading"


async def test_discovery_offers_nothing_to_command(bench: Bench) -> None:
    async with bench.running() as client:
        pass
    configs = [(t, json.loads(p)) for t, p, _, _ in client.published if t.endswith("/config")]
    assert len(configs) == len(ENTITIES)
    for topic, config in configs:
        assert topic.split("/")[1] in {"sensor", "binary_sensor"}
        text = json.dumps(config)
        assert "command" not in text
        assert "cmd_t" not in text
        assert config["expire_after"] > 0, "Home Assistant must notice when we stop"


async def test_discovery_repeats_because_it_is_not_retained(bench: Bench) -> None:
    async with bench.running() as client:
        for _ in range(125):
            await bench.pacer.step()
    configs = [topic for topic, _, _, _ in client.published if topic.endswith("/config")]
    assert len(configs) >= 3 * len(ENTITIES), "at the start and at least once a minute"


async def test_reconnect_repeats_discovery_and_carries_nothing_over(bench: Bench) -> None:
    async with bench.running() as first:
        bench.feed(1.0)
        first.error = aiomqtt.MqttError("connection lost")
        await bench.pacer.step()
        await until(lambda: not bench.publisher.connected)
        sent_before = len(first.published)
        for value in range(50):
            bench.feed(float(value))  # while offline
        await bench.pacer.step()
        await until(lambda: len(bench.clients) == 2 and bench.pacer.waiting)
        second = bench.clients[1]
    topic = state_topic("camp-tender", "power.l1")
    values = [json.loads(p)["value"] for t, p, _, _ in second.published if t == topic]
    assert values == [None], "one message, no backlog, and the last reading is 5 s old by now"
    assert [t for t, _, _, _ in second.published if t.endswith("/config")]
    assert len(first.published) == sent_before


async def test_clean_stop_says_offline(bench: Bench) -> None:
    async with bench.running() as client:
        assert client.last(status_topic("camp-tender")) == "online"
    assert client.last(status_topic("camp-tender")) == "offline"


@pytest.mark.parametrize("name", ["a/b", "a/+/b", "#", "$SYS/x", "../set"])
def test_an_id_cannot_leave_its_topic_level(name: str) -> None:
    topic = state_topic("camp-tender", name)
    assert topic.startswith("camp-tender/state/")
    assert topic.count("/") == 2
    assert not set("+#") & set(topic)


def test_the_real_client_is_clean_and_its_will_is_not_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    build: Callable[..., None] = lambda *args, **kwargs: calls.append(kwargs)  # noqa: E731
    monkeypatch.setattr(aiomqtt, "Client", build)
    publish_client_factory("127.0.0.1", 1883, prefix="camp-tender")()
    (options,) = calls
    assert options["clean_session"] is True
    assert options["will"].retain is False
    assert options["will"].qos == 0
