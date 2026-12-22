"""Read-only Victron GX telemetry over the device's local MQTT broker (dbus-flashmq).

Facts used here are from the README of https://github.com/victronenergy/dbus-flashmq:

- Values arrive as ``N/<portal>/<service>/<instance>/<path>`` with ``{"value": x}``.
  ``null`` means the D-Bus value is invalid. An empty payload means the device left.
- A read of ``R/<portal>/keepalive`` republishes every topic, ending with
  ``N/<portal>/full_publish_completed``. The GX stops after 60 s without one.
- From Venus 3.50 a keepalive can carry an echo token, which comes back in that last
  message, so a client knows its own request completed. Older versions send no echo.
- Nothing is ever published retained, so a retained message here is not live data.

``W/`` topics change settings on the inverter and chargers. This module publishes in
one place only, and that place refuses every topic except the keepalive.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol, cast

import aiomqtt

from camp_tender.drivers.base import LinkSink, Sample, SampleSink
from camp_tender.models import Source

logger = logging.getLogger(__name__)

KEEPALIVE_INTERVAL_S = 30.0
COMPLETION_TIMEOUT_S = 60.0
"""With no completed publish for this long, the broker is up but its data is not live.

Checked at each keepalive, so the link is dropped 60 to 90 s after the last completion.
"""
RECONNECT_DELAY_S = 5.0
MAX_QUEUED_MESSAGES = 10_000
"""A drop is repaired by the full republish that every keepalive requests."""


class GxTopicForbiddenError(ValueError):
    """An attempt to publish anything but the keepalive."""


def assert_gx_topic_allowed(topic: str) -> None:
    if not re.fullmatch(r"R/[A-Za-z0-9_-]+/keepalive", topic):
        raise GxTopicForbiddenError(f"publishing to {topic!r} is not allowed")


@dataclass(frozen=True, slots=True)
class GxField:
    path: str
    logical_device_id: str
    name: str
    unit: str
    device_class: str
    primary: Source = Source.GX
    """The field's first owner. When it is another source, the GX is second (ADR-7)."""


_SYSTEM = "system/0"

# Paths are documented in the Venus OS wiki (dbus.md, com.victronenergy.system) and the
# dbus-systemcalc-py README. ``system`` is always instance 0, so no instance is guessed.
# A ``gx.`` ID is the GX's own view: ADR-7 gives battery state of charge to the shunt.
# TODO(M2): confirm each path with `mosquitto_sub -t 'N/<portal>/system/0/#'` on the coach's
# GX, and that L1/L2 cover the loads of interest (they count only the inverter's AC output).
GX_FIELDS: tuple[GxField, ...] = (
    GxField(
        f"{_SYSTEM}/Dc/Battery/Voltage", "gx.battery.voltage", "GX battery voltage", "V", "voltage"
    ),
    GxField(
        f"{_SYSTEM}/Dc/Battery/Current", "gx.battery.current", "GX battery current", "A", "current"
    ),
    GxField(f"{_SYSTEM}/Dc/Battery/Power", "gx.battery.power", "GX battery power", "W", "power"),
    GxField(f"{_SYSTEM}/Dc/Battery/Soc", "gx.battery.soc", "GX battery charge", "%", "battery"),
    GxField(
        f"{_SYSTEM}/Dc/Pv/Current", "solar.current", "Solar current", "A", "current", Source.MPPT
    ),
    GxField(f"{_SYSTEM}/Dc/Pv/Power", "solar.power", "Solar power", "W", "power", Source.MPPT),
    GxField(
        f"{_SYSTEM}/Ac/ConsumptionOnOutput/L1/Power",
        "gx.ac_out.l1.power",
        "Inverter output L1",
        "W",
        "power",
    ),
    GxField(
        f"{_SYSTEM}/Ac/ConsumptionOnOutput/L2/Power",
        "gx.ac_out.l2.power",
        "Inverter output L2",
        "W",
        "power",
    ),
)


class GxClient(Protocol):
    @property
    def messages(self) -> AsyncIterator[Any]:
        """Yields objects with ``topic``, ``payload`` and ``retain``."""

    async def subscribe(self, topic: str, qos: int = 0) -> Any: ...

    async def publish(
        self, topic: str, payload: str, qos: int = 0, retain: bool = False
    ) -> None: ...


type GxClientFactory = Callable[[], AbstractAsyncContextManager[GxClient]]


def gx_client_factory(host: str, port: int) -> GxClientFactory:
    def connect() -> AbstractAsyncContextManager[GxClient]:
        # A new client per connection, so nothing queued survives a reconnect.
        client = aiomqtt.Client(
            host,
            port,
            clean_session=True,
            keepalive=15,
            max_queued_incoming_messages=MAX_QUEUED_MESSAGES,
        )
        return cast("AbstractAsyncContextManager[GxClient]", client)

    return connect


class VictronGxDriver:
    source = Source.GX

    def __init__(
        self,
        *,
        portal_id: str,
        client_factory: GxClientFactory,
        sink: SampleSink,
        on_link: LinkSink,
        fields: Sequence[GxField] = GX_FIELDS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._prefix = f"N/{portal_id}/"
        self._keepalive_topic = f"R/{portal_id}/keepalive"
        assert_gx_topic_allowed(self._keepalive_topic)  # also refuses wildcards in the ID
        self._client_factory = client_factory
        self._sink = sink
        self._on_link = on_link
        self._fields = {f.path: f for f in fields}
        self._clock = clock
        self._sleep = sleep
        self._begin()

    @property
    def connected(self) -> bool:
        """True only once a full publish has completed on this connection."""
        return self._completed

    async def run(self) -> None:
        while True:
            try:
                await self._session()
            except* (aiomqtt.MqttError, OSError) as group:
                logger.warning("GX connection lost: %s", group.exceptions[0])
            await self._sleep(RECONNECT_DELAY_S)

    async def _session(self) -> None:
        self._begin()
        try:
            async with self._client_factory() as client:
                await client.subscribe(self._prefix + "#", qos=0)
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(self._keep_alive(client))
                    tasks.create_task(self._receive(client))
        finally:
            self._begin()
            self._on_link(Source.GX, False)

    def _begin(self) -> None:
        self._echo = secrets.token_urlsafe(12)
        self._completed = False
        self._last_completed = self._clock()
        self._waiting: dict[str, Sample] = {}

    async def _keep_alive(self, client: GxClient) -> None:
        while True:
            if self._clock() - self._last_completed > COMPLETION_TIMEOUT_S:
                raise ConnectionError("the GX broker answers but completes no full publish")
            await self._publish_keepalive(client, self._keepalive_topic)
            await self._sleep(KEEPALIVE_INTERVAL_S)

    async def _publish_keepalive(self, client: GxClient, topic: str) -> None:
        """The only publish in this module."""
        assert_gx_topic_allowed(topic)
        # No suppress-republish: the GX otherwise reports only changes, and a steady value
        # could not be told from a dead one. A full publish each time lets every field age.
        payload = json.dumps({"keepalive-options": [{"full-publish-completed-echo": self._echo}]})
        await client.publish(topic, payload, qos=0, retain=False)

    async def _receive(self, client: GxClient) -> None:
        async for message in client.messages:
            self.handle_message(str(message.topic), message.payload, retained=bool(message.retain))
        raise ConnectionError("the GX message stream ended")

    def handle_message(self, topic: str, payload: bytes | str | None, *, retained: bool) -> None:
        if retained or not topic.startswith(self._prefix):
            return
        path = topic.removeprefix(self._prefix)
        if path == "full_publish_completed":
            self._handle_completed(payload)
            return
        field = self._fields.get(path)
        if field is None:
            return
        sample = Sample(
            logical_device_id=field.logical_device_id,
            hardware_id=_SYSTEM,
            value=_number(_parse(payload).get("value")),
            source=Source.GX,
            rx_monotonic=self._clock(),
            period_s=KEEPALIVE_INTERVAL_S,
        )
        if self._completed:
            self._sink(sample)
        else:
            self._waiting[path] = sample

    def _handle_completed(self, payload: bytes | str | None) -> None:
        body = _parse(payload)
        if "value" not in body:
            return
        # Another client's echo is not ours. No echo at all is what older versions send, and
        # is safe to accept: every held value arrived live on this connection either way.
        if body.get("full-publish-completed-echo", self._echo) != self._echo:
            return
        self._last_completed = self._clock()
        if self._completed:
            return
        self._completed = True
        self._on_link(Source.GX, True)
        waiting = list(self._waiting.values())
        self._waiting.clear()
        for sample in waiting:
            self._sink(sample)


def _parse(payload: bytes | str | None) -> dict[str, Any]:
    """An empty or malformed payload becomes an empty dict, so its value reads as unavailable."""
    try:
        body = json.loads(payload or b"{}")
    except (ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None
