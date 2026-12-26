"""Telemetry out to MQTT, for Home Assistant. Nothing comes back in.

There is no subscription here, not even to Home Assistant's birth message, and no
discovery payload names a command topic. Nothing is retained, so a broker can never
replay an old reading: discovery and availability are repeated on a timer instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast
from urllib.parse import quote

import aiomqtt

from camp_tender.models import Quality, StateRecord, StateValue
from camp_tender.state_store import StateStore

logger = logging.getLogger(__name__)

TICK_S = 1.0
REPEAT_S = 5.0
"""Current values repeat this often, which is what keeps expire_after from firing."""
EXPIRE_AFTER_S = 15
DISCOVERY_REPEAT_S = 60.0
RECONNECT_DELAY_S = 5.0
DISCOVERY_PREFIX = "homeassistant"


@dataclass(frozen=True, slots=True)
class TelemetryEntity:
    """How Home Assistant should show one field. There is no writable component type."""

    logical_device_id: str
    name: str
    component: Literal["sensor", "binary_sensor"] = "sensor"
    unit: str | None = None
    device_class: str | None = None


class PublishClient(Protocol):
    async def publish(
        self, topic: str, payload: str, qos: int = 0, retain: bool = False
    ) -> None: ...


type PublishClientFactory = Callable[[], AbstractAsyncContextManager[PublishClient]]


def status_topic(prefix: str) -> str:
    return f"{prefix}/status"


def state_topic(prefix: str, logical_device_id: str) -> str:
    # Quoting removes "/", "+" and "#", so an ID can never leave its own topic level.
    return f"{prefix}/state/{quote(logical_device_id, safe='')}"


def publish_client_factory(
    host: str, port: int, *, prefix: str, username: str | None = None, password: str | None = None
) -> PublishClientFactory:
    def connect() -> AbstractAsyncContextManager[PublishClient]:
        # A new client per connection, so nothing queued survives a reconnect.
        client = aiomqtt.Client(
            host,
            port,
            username=username,
            password=password,
            clean_session=True,
            keepalive=15,
            will=aiomqtt.Will(status_topic(prefix), "offline", qos=0, retain=False),
        )
        return cast("AbstractAsyncContextManager[PublishClient]", client)

    return connect


def discovery_message(prefix: str, entity: TelemetryEntity) -> tuple[str, dict[str, Any]]:
    object_id = re.sub(r"[^A-Za-z0-9_-]", "_", entity.logical_device_id)
    topic = state_topic(prefix, entity.logical_device_id)
    config: dict[str, Any] = {
        "name": entity.name,
        "unique_id": f"camp_tender_{object_id}",
        "state_topic": topic,
        "value_template": "{{ value_json.value }}",
        "expire_after": EXPIRE_AFTER_S,
        # Both must hold: the gateway is up, and this one reading is valid.
        "availability_mode": "all",
        "availability": [
            {"topic": status_topic(prefix)},
            {
                "topic": topic,
                "value_template": "{{ 'online' if value_json.quality == 'valid' else 'offline' }}",
            },
        ],
        "device": {"identifiers": ["camp_tender"], "name": "camp-tender"},
    }
    if entity.device_class is not None:
        config["device_class"] = entity.device_class
    if entity.component == "binary_sensor":
        # Anything but a real boolean renders None, which Home Assistant shows as unknown.
        config["value_template"] = "{{ {true: 'ON', false: 'OFF'}.get(value_json.value) }}"
    elif entity.unit is not None:
        config["unit_of_measurement"] = entity.unit
        config["state_class"] = "measurement"
    return f"{DISCOVERY_PREFIX}/{entity.component}/camp_tender/{object_id}/config", config


class MqttPublisher:
    def __init__(
        self,
        *,
        store: StateStore,
        client_factory: PublishClientFactory,
        prefix: str = "camp-tender",
        entities: Sequence[TelemetryEntity] = (),
        skip: Collection[str] = (),
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """``skip`` lists the fields that came from Home Assistant, which needs no copy back."""
        self._store = store
        self._skip = frozenset(skip)
        self._client_factory = client_factory
        self._prefix = prefix
        self._discovery = [discovery_message(prefix, entity) for entity in entities]
        if len({topic for topic, _ in self._discovery}) != len(self._discovery):
            raise ValueError("two entities would share one discovery topic")
        self._clock = clock
        self._sleep = sleep
        self._connected = False
        self._begin()

    @property
    def connected(self) -> bool:
        return self._connected

    async def run(self) -> None:
        """Publish until cancelled, reconnecting as needed."""
        while True:
            try:
                await self._session()
            except (aiomqtt.MqttError, OSError) as exc:
                logger.warning("MQTT connection lost: %s", exc)
            await self._sleep(RECONNECT_DELAY_S)

    async def _session(self) -> None:
        self._begin()
        async with self._client_factory() as client:
            self._connected = True
            try:
                while True:
                    await self.publish_tick(client)
                    await self._sleep(TICK_S)
            except asyncio.CancelledError:
                # A clean disconnect suppresses the broker's will message, so say it here.
                with contextlib.suppress(aiomqtt.MqttError, OSError):
                    async with asyncio.timeout(1.0):
                        await self._publish(client, status_topic(self._prefix), "offline")
                raise
            finally:
                self._connected = False

    def _begin(self) -> None:
        self._sent: dict[str, tuple[StateValue | None, Quality, float]] = {}
        self._status_at: float | None = None
        self._discovery_at: float | None = None

    async def publish_tick(self, client: PublishClient) -> None:
        """Send what is due: discovery, availability, then new or repeated readings."""
        now = self._clock()
        if self._discovery_at is None or now - self._discovery_at >= DISCOVERY_REPEAT_S:
            self._discovery_at = now
            for topic, config in self._discovery:
                await self._publish(client, topic, json.dumps(config))
        if self._status_at is None or now - self._status_at >= REPEAT_S:
            self._status_at = now
            await self._publish(client, status_topic(self._prefix), "online")
        for record in self._store.snapshot().records:
            if record.logical_device_id in self._skip:
                continue
            await self._publish_record(client, record, now)

    async def _publish_record(self, client: PublishClient, record: StateRecord, now: float) -> None:
        # A reading that is not valid goes out as null. It is never 0 and never the old value.
        value = record.value if record.quality is Quality.VALID else None
        sent = self._sent.get(record.logical_device_id)
        if sent is not None:
            same = type(sent[0]) is type(value) and sent[:2] == (value, record.quality)
            if same and now - sent[2] < REPEAT_S:
                return
        self._sent[record.logical_device_id] = (value, record.quality, now)
        payload = json.dumps(
            {"value": value, "quality": record.quality.value, "source": record.source.value},
            allow_nan=False,
        )
        await self._publish(client, state_topic(self._prefix, record.logical_device_id), payload)

    async def _publish(self, client: PublishClient, topic: str, payload: str) -> None:
        """The only publish in this module: QoS 0 and never retained."""
        await client.publish(topic, payload, qos=0, retain=False)
