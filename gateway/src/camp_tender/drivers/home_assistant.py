"""Readings that Home Assistant passes on from its Bluetooth integrations. Receive only.

Home Assistant publishes one message every ``PERIOD_S`` to ``READINGS_TOPIC``:
``{"<logical ID>": {"value": x, "age": seconds}, ...}``. The template that builds it is in
configs/homeassistant/configuration.yaml. ``age`` is how long ago any value of that source
last changed, so a frozen source ages here even though the messages keep coming.

OneControl values are ``vouched``: they change too rarely for an age to mean anything, so
Home Assistant sends them only while the integration says that its data is healthy. After
the link dies that takes up to about 30 s (upstream, v1.0.62). Clients are told that such a
value has no age.

This module subscribes to that one topic and publishes nothing. A message can only offer
values for the fields listed here. It cannot name a new one, and there is no command in it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol, cast

import aiomqtt

from camp_tender.drivers.base import LinkSink, Sample, SampleSink
from camp_tender.models import Source, StateValue

logger = logging.getLogger(__name__)

READINGS_TOPIC = "camp-tender-ha/readings"
PERIOD_S = 2.0
RECONNECT_DELAY_S = 5.0
MAX_PAYLOAD_BYTES = 16_384
MAX_QUEUED_MESSAGES = 10


class Kind(Enum):
    NUMBER = "number"
    FLAG = "flag"
    WORD = "word"


@dataclass(frozen=True, slots=True)
class HaField:
    logical_device_id: str
    kind: Kind
    source: Source
    """Where the reading comes from: Home Assistant only passes it on."""
    primary: Source | None = None
    """The field's first owner if that is another source (ADR-7)."""
    words: frozenset[str] | None = None
    """The only words it may say, if they are known. Any other makes it unavailable."""

    @property
    def vouched(self) -> bool:
        return self.source is Source.BLE


def _shore(name: str) -> HaField:
    return HaField(f"shore.{name}", Kind.NUMBER, Source.WATCHDOG)


def _coach(name: str, kind: Kind, words: frozenset[str] | None = None) -> HaField:
    return HaField(name, kind, Source.BLE, primary=Source.IDS_CAN, words=words)


# What the owner's OneControl app lists (2026-12-27). The names are the coach's. How each one
# appears in Home Assistant is not known yet: TODO(M2).
LIGHTS = (
    "front_awning",
    "front_cap",
    "galley",
    "garage_awning",
    "garage_ceiling",
    "kitchen_accent",
    "kitchen_ceiling",
    "kitchen_pendants",
    "kitchen_under_cabinet",
    "living_room_ceiling",
    "loft",
    "ods_flood",
    "patio_awning",
    "slide_awning",
    "slide_ceiling",
    "soffit",
    "underbody_accent",
)
TANKS = ("fresh", "grey_1", "grey_2", "black", "fuel")
AWNINGS = ("front_awning", "garage_awning", "patio_awning", "slide_awning")
SLIDES = ("slide_1", "slide_2", "slide_3")
ZONES = ("bedroom", "garage", "main")

# TODO(M3): the IDS-CAN decoder must keep to these words too. The screen shows what it is given.
MOVEMENT = frozenset({"opening", "closing", "stopped"})
"""A wrong entity could say "retracted", and somebody might drive off on the strength of it."""

# ``motion.`` says whether a motor is moving, never where it stopped: the slides and awnings
# have no limit switches, and the integration reports the motor (upstream, v1.0.62).
# An ``onecontrol.`` ID is OneControl's own view of something that ADR-7 gives to another
# source, as ``gx.`` is for the GX.
HA_FIELDS: tuple[HaField, ...] = (
    *(_shore(f"{leg}.{what}") for leg in ("l1", "l2") for what in ("voltage", "current", "power")),
    _shore("energy"),
    *(_coach(f"tank.{tank}", Kind.NUMBER) for tank in TANKS),
    *(_coach(f"light.{light}", Kind.FLAG) for light in LIGHTS),
    *(_coach(f"climate.{zone}.temperature", Kind.NUMBER) for zone in ZONES),
    *(_coach(f"climate.{zone}.action", Kind.WORD) for zone in ZONES),
    _coach("water.pump", Kind.FLAG),
    _coach("water.fresh_tank_heater", Kind.FLAG),
    _coach("water.holding_tanks_heater", Kind.FLAG),
    *(_coach(f"motion.{motor}", Kind.WORD, MOVEMENT) for motor in SLIDES + AWNINGS),
    _coach("position.leveling", Kind.WORD),
    HaField("onecontrol.battery.voltage", Kind.NUMBER, Source.BLE),
    HaField("onecontrol.generator.state", Kind.WORD, Source.BLE),
)


class ReadingsClient(Protocol):
    @property
    def messages(self) -> AsyncIterator[Any]:
        """Yields objects with ``topic``, ``payload`` and ``retain``."""

    async def subscribe(self, topic: str, qos: int = 0) -> Any: ...


type ReadingsClientFactory = Callable[[], AbstractAsyncContextManager[ReadingsClient]]


def readings_client_factory(
    host: str, port: int, *, username: str | None = None, password: str | None = None
) -> ReadingsClientFactory:
    def connect() -> AbstractAsyncContextManager[ReadingsClient]:
        # A new client per connection, so nothing queued survives a reconnect.
        client = aiomqtt.Client(
            host,
            port,
            username=username,
            password=password,
            clean_session=True,
            keepalive=15,
            max_queued_incoming_messages=MAX_QUEUED_MESSAGES,
        )
        return cast("AbstractAsyncContextManager[ReadingsClient]", client)

    return connect


class HomeAssistantDriver:
    def __init__(
        self,
        *,
        client_factory: ReadingsClientFactory,
        sink: SampleSink,
        on_link: LinkSink,
        fields: Sequence[HaField] = HA_FIELDS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client_factory = client_factory
        self._sink = sink
        self._on_link = on_link
        self._fields = {f.logical_device_id: f for f in fields}
        self._sources = sorted({f.source for f in fields})
        self._clock = clock
        self._sleep = sleep
        self._connected = False

    @property
    def connected(self) -> bool:
        """The broker answers. Whether Home Assistant is sending shows in the readings' age."""
        return self._connected

    async def run(self) -> None:
        while True:
            try:
                await self._session()
            except (aiomqtt.MqttError, OSError) as exc:
                logger.warning("Home Assistant readings: connection lost: %s", exc)
            await self._sleep(RECONNECT_DELAY_S)

    async def _session(self) -> None:
        try:
            async with self._client_factory() as client:
                await client.subscribe(READINGS_TOPIC, qos=0)
                self._set_link(True)
                async for message in client.messages:
                    self.handle_message(
                        str(message.topic), message.payload, retained=bool(message.retain)
                    )
            raise ConnectionError("the message stream ended")
        finally:
            self._set_link(False)

    def _set_link(self, up: bool) -> None:
        self._connected = up
        for source in self._sources:
            self._on_link(source, up)

    def handle_message(self, topic: str, payload: bytes | str | None, *, retained: bool) -> None:
        if retained or topic != READINGS_TOPIC or len(payload or b"") > MAX_PAYLOAD_BYTES:
            return
        now = self._clock()
        for logical_device_id, reading in _parse(payload).items():
            field = self._fields.get(logical_device_id)
            if field is None or not isinstance(reading, dict):
                continue
            value = _value(field.kind, reading.get("value"))
            age = 0.0 if field.vouched else _age(reading.get("age"))
            if age is None or (field.words is not None and value not in field.words):
                value = None
            self._sink(
                Sample(
                    logical_device_id=logical_device_id,
                    value=value,
                    source=field.source,
                    # A null is news from now. A value is as old as the sensor says it is.
                    rx_monotonic=now if value is None or age is None else now - age,
                    period_s=PERIOD_S,
                    vouched=field.vouched,
                )
            )


def _parse(payload: bytes | str | None) -> dict[str, Any]:
    try:
        body = json.loads(payload or b"{}")
    except (ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


def _value(kind: Kind, value: object) -> StateValue | None:
    """The value if it is of the field's kind, else None. Never a stand-in such as 0."""
    if kind is Kind.FLAG:
        return value if isinstance(value, bool) else None
    if kind is Kind.WORD:
        good = isinstance(value, str) and re.fullmatch(r"[a-z][a-z _-]{0,31}", value)
        return cast("str", value) if good else None
    return _number(value)


def _age(value: object) -> float | None:
    """A usable age. A negative one means that a clock moved, which proves nothing."""
    age = _number(value)
    return age if age is not None and age >= 0 else None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None
