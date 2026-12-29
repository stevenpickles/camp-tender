"""Readings passed on by Home Assistant: one topic, honest ages, and nothing invented."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiomqtt
import jinja2
import pytest
import yaml
from camp_tender.config import ConfigError, Settings
from camp_tender.drivers.base import Sample
from camp_tender.drivers.home_assistant import (
    AWNINGS,
    HA_FIELDS,
    MAX_PAYLOAD_BYTES,
    PERIOD_S,
    READINGS_TOPIC,
    SLIDES,
    HomeAssistantDriver,
    readings_client_factory,
)
from camp_tender.main import Gateway
from camp_tender.models import Quality, Source
from camp_tender.state_store import StateStore

from tests.helpers.fakes import FakeClock, Pacer, until

REPO = Path(__file__).resolve().parents[2]
CONFIGURATION = REPO / "configs" / "homeassistant" / "configuration.yaml"
VOLTS, TANK, LIGHT, LEVELER = "shore.l1.voltage", "tank.fresh", "light.galley", "position.leveling"


class FakeBroker:
    def __init__(self) -> None:
        self.subscribed: list[tuple[str, int]] = []
        self.queue: asyncio.Queue[Any] = asyncio.Queue()

    async def subscribe(self, topic: str, qos: int = 0) -> None:
        self.subscribed.append((topic, qos))

    @property
    def messages(self) -> AsyncIterator[Any]:
        return self._messages()

    async def _messages(self) -> AsyncIterator[Any]:
        while True:
            item = await self.queue.get()
            if isinstance(item, Exception):
                raise item
            yield item


class Bench:
    def __init__(self) -> None:
        self.clock = FakeClock()
        self.pacer = Pacer(self.clock)
        self.clients: list[FakeBroker] = []
        self.samples: list[Sample] = []
        self.links: list[tuple[Source, bool]] = []
        self.store = StateStore(clock=self.clock)
        for field in HA_FIELDS:
            self.store.register(field.logical_device_id, primary=field.source, period_s=PERIOD_S)
        self.driver = HomeAssistantDriver(
            client_factory=self._connect,
            sink=self._on_sample,
            on_link=self._on_link,
            clock=self.clock,
            sleep=self.pacer,
        )

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[FakeBroker]:
        self.clients.append(FakeBroker())
        yield self.clients[-1]

    def _on_sample(self, sample: Sample) -> None:
        self.samples.append(sample)
        self.store.apply(sample)

    def _on_link(self, source: Source, up: bool) -> None:
        self.links.append((source, up))
        self.store.set_link(source, up)

    def say(self, readings: object, *, topic: str = READINGS_TOPIC, retained: bool = False) -> None:
        payload = readings if isinstance(readings, bytes) else json.dumps(readings).encode()
        self.driver.handle_message(topic, payload, retained=retained)

    def read(self, name: str) -> tuple[Quality, object]:
        record = self.store.get(name)
        assert record is not None
        return record.quality, record.value


GONE = (Quality.UNAVAILABLE, None)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_each_kind_of_reading_arrives(bench: Bench) -> None:
    bench.say(
        {
            VOLTS: {"value": 120.5, "age": 0.4},
            TANK: {"value": 0, "age": 0},
            LIGHT: {"value": False, "age": 0},
            LEVELER: {"value": "extended", "age": 0},
        }
    )
    assert bench.read(VOLTS) == (Quality.VALID, 120.5)
    assert bench.read(TANK) == (Quality.VALID, 0.0), "a real zero stays a zero"
    assert bench.read(LIGHT) == (Quality.VALID, False)
    assert bench.read(LEVELER) == (Quality.VALID, "extended")


def test_a_frozen_sensor_ages_although_messages_keep_coming(bench: Bench) -> None:
    qualities = []
    for second in range(0, 24, 2):
        bench.say({VOLTS: {"value": 120.5, "age": second}})
        qualities.append(bench.read(VOLTS)[0])
        bench.clock.advance(2)
    assert qualities[:4] == [Quality.VALID] * 4
    assert qualities[4:11] == [Quality.STALE] * 7
    assert qualities[11] is Quality.UNAVAILABLE


def test_a_vouched_value_has_no_age_and_a_measured_one_does(bench: Bench) -> None:
    bench.say({VOLTS: {"value": 120.5, "age": 1.5}, TANK: {"value": 80}})
    tank, volts = bench.store.get(TANK), bench.store.get(VOLTS)
    assert tank is not None
    assert volts is not None
    assert (tank.quality, tank.vouched, bench.store.age_s(tank)) == (Quality.VALID, True, None)
    assert (volts.quality, volts.vouched, bench.store.age_s(volts)) == (Quality.VALID, False, 1.5)
    bench.say({TANK: {"value": None}})
    tank = bench.store.get(TANK)
    assert tank is not None
    assert not tank.vouched, "there is nothing left to vouch for"


def test_silence_from_home_assistant_makes_everything_unavailable(bench: Bench) -> None:
    bench.say({VOLTS: {"value": 120.5, "age": 0}, TANK: {"value": 80, "age": 0}})
    bench.clock.advance(10 * PERIOD_S + 0.1)
    assert bench.read(VOLTS) == bench.read(TANK) == GONE


@pytest.mark.parametrize(
    ("name", "reading"),
    [
        (VOLTS, {"value": None, "age": 0}),
        (VOLTS, {"value": "120", "age": 0}),
        (VOLTS, {"value": True, "age": 0}),
        (VOLTS, {"value": 10**400, "age": 0}),
        (VOLTS, {"value": 120.5}),
        (VOLTS, {"value": 120.5, "age": -0.1}),
        (VOLTS, {"value": 120.5, "age": None}),
        (VOLTS, {"value": 120.5, "age": True}),
        (LIGHT, {"value": 1, "age": 0}),
        (LIGHT, {"value": "on", "age": 0}),
        (LEVELER, {"value": "", "age": 0}),
        (LEVELER, {"value": "<b>extended</b>", "age": 0}),
        (LEVELER, {"value": "x" * 33, "age": 0}),
        (LEVELER, {"value": 3, "age": 0}),
    ],
)
def test_a_reading_it_cannot_trust_replaces_the_old_one_with_nothing(
    bench: Bench, name: str, reading: object
) -> None:
    good = {VOLTS: 120.5, LIGHT: True, LEVELER: "extended"}[name]
    bench.say({name: {"value": good, "age": 0}})
    assert bench.read(name)[0] is Quality.VALID
    bench.clock.advance(1)
    bench.say({name: reading})
    assert bench.read(name) == GONE


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"{",
        b"[]",
        b"null",
        b"[" * 100_000,
        b"\xff",
        b'{"shore.l1.voltage": 120.5}',
        b'{"light.kitchen": {"value": true, "age": 0}}',
        b'{"gx.battery.soc": {"value": 50, "age": 0}}',
        b'{"shore.l1.voltage": {"value": NaN, "age": 0}}'.ljust(MAX_PAYLOAD_BYTES + 1),
    ],
)
def test_nonsense_and_unknown_names_are_ignored(bench: Bench, payload: bytes) -> None:
    bench.say(payload)
    assert bench.samples == []


def test_retained_messages_and_other_topics_are_ignored(bench: Bench) -> None:
    reading = {VOLTS: {"value": 120.5, "age": 0}}
    bench.say(reading, retained=True)
    bench.say(reading, topic="camp-tender-ha/set")
    assert bench.samples == []


async def test_it_reads_one_topic_and_reports_a_lost_connection(bench: Bench) -> None:
    task = asyncio.create_task(bench.driver.run())
    try:
        await until(lambda: bench.clients and bench.clients[0].subscribed)
        assert bench.clients[0].subscribed == [(READINGS_TOPIC, 0)]
        await until(lambda: bench.driver.connected)
        body = json.dumps({VOLTS: {"value": 120.5, "age": 0}, TANK: {"value": 80, "age": 0}})
        message = SimpleNamespace(topic=READINGS_TOPIC, payload=body.encode(), retain=False)
        bench.clients[0].queue.put_nowait(message)
        await until(lambda: bench.read(TANK)[0] is Quality.VALID)
        bench.clients[0].queue.put_nowait(aiomqtt.MqttError("gone"))
        await until(lambda: not bench.driver.connected)
        assert bench.read(VOLTS) == bench.read(TANK) == GONE
        await bench.pacer.step()
        await until(lambda: len(bench.clients) == 2 and bench.driver.connected)
        assert bench.read(VOLTS) == GONE, "nothing is remembered across a reconnect"
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    assert bench.links[-2:] == [(Source.BLE, False), (Source.WATCHDOG, False)]


async def test_the_real_client_starts_clean() -> None:
    client: Any = readings_client_factory("127.0.0.1", 1883, username="u", password="p")()
    assert client._client._clean_session is True


# --- the parts agree with each other ---


def automation() -> dict[str, Any]:
    # Home Assistant's own tags, such as !include, are not used in this file.
    document = yaml.safe_load(CONFIGURATION.read_text(encoding="utf-8"))
    (only,) = document["automation"]
    assert isinstance(only, dict)
    return only


def test_the_automation_sends_every_field_and_only_readings() -> None:
    (action,) = automation()["actions"]
    assert action["action"] == "mqtt.publish"
    data = action["data"]
    assert (data["topic"], data["qos"], data["retain"]) == (READINGS_TOPIC, 0, False)
    sent = re.findall(r"'([a-z0-9_.]+)': 'todo_m2_", data["payload"])
    assert sorted(sent) == sorted(f.logical_device_id for f in HA_FIELDS)
    (condition,) = automation()["conditions"]
    assert "todo_m2_onecontrol_data_healthy" in condition["value_template"]
    assert automation()["triggers"] == [{"trigger": "time_pattern", "seconds": f"/{PERIOD_S:.0f}"}]


def test_shore_ages_by_change_and_onecontrol_sends_no_age() -> None:
    """A stalled integration repeats its last values, which moves last_reported."""
    payload = automation()["actions"][0]["data"]["payload"]
    assert "last_updated" in payload
    assert "last_reported" not in payload
    assert payload.count("'age':") == 1


class States(dict[str, Any]):
    """``states.sensor["x"]`` in a template: None for an entity that does not exist."""

    def __missing__(self, key: str) -> None:
        return None


NOW = datetime(2026, 12, 26, tzinfo=UTC)


def rendered(sensors: dict[str, str], flags: dict[str, str], *, age: float = 1.0) -> dict[str, Any]:
    """The real template, with stand-ins for the few things that Home Assistant adds."""

    def entities(given: dict[str, str]) -> States:
        when = NOW - timedelta(seconds=age)
        return States({k: SimpleNamespace(state=v, last_updated=when) for k, v in given.items()})

    def number(value: object, default: object) -> object:
        try:
            return float(str(value))
        except ValueError:
            return default

    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)  # noqa: S701 - not HTML
    environment.filters |= {"float": number, "to_json": json.dumps}
    states = SimpleNamespace(sensor=entities(sensors), binary_sensor=entities(flags))
    text = environment.from_string(automation()["actions"][0]["data"]["payload"]).render(
        states=states,
        now=lambda: NOW,
        is_state=lambda entity, wanted: flags.get(entity.partition(".")[2]) == wanted,
    )
    result = json.loads(text)
    assert isinstance(result, dict)
    return result


@pytest.mark.parametrize("name", [f"motion.{motor}" for motor in SLIDES + AWNINGS])
def test_nothing_can_say_that_a_slide_or_awning_is_in_or_out(bench: Bench, name: str) -> None:
    for word in ("opening", "closing", "stopped"):
        bench.say({name: {"value": word}})
        assert bench.read(name) == (Quality.VALID, word)
    for word in ("extended", "retracted", "open", "closed", "in", "out"):
        bench.say({name: {"value": word}})
        assert bench.read(name) == GONE, word


HEALTHY = {"todo_m2_onecontrol_data_healthy": "on"}


def test_the_template_leaves_out_what_does_not_exist_and_sends_null_for_what_is_offline() -> None:
    sensors = {
        "todo_m2_onecontrol_fresh_tank": "80",
        "todo_m2_onecontrol_black_tank": "unavailable",
        "todo_m2_onecontrol_slide_1": "Stopped",
        "todo_m2_onecontrol_front_awning": "unknown",
        "todo_m2_onecontrol_main_action": "unavailable",
        "todo_m2_watchdog_voltage_line_1": "120.5",
        "todo_m2_watchdog_voltage_line_2": "unavailable",
    }
    flags = {
        "todo_m2_onecontrol_water_pump": "off",
        "todo_m2_onecontrol_light_galley": "unavailable",
    }
    assert rendered(sensors, HEALTHY | flags) == {
        "shore.l1.voltage": {"value": 120.5, "age": 1.0},
        "shore.l2.voltage": {"value": None, "age": 1.0},
        "tank.fresh": {"value": 80.0},
        "tank.black": {"value": None},
        "motion.slide_1": {"value": "stopped"},
        "motion.front_awning": {"value": None},
        "climate.main.action": {"value": None},
        "light.galley": {"value": None},
        "water.pump": {"value": False},
    }


def test_the_template_vouches_for_nothing_while_onecontrol_is_unhealthy() -> None:
    sensors = {"todo_m2_onecontrol_fresh_tank": "80", "todo_m2_watchdog_energy": "5"}
    flags = {"todo_m2_onecontrol_data_healthy": "off", "todo_m2_onecontrol_water_pump": "on"}
    sent = rendered(sensors, flags, age=9.0)
    assert sent["tank.fresh"] == sent["water.pump"] == {"value": None}
    assert sent["shore.energy"] == {"value": 5.0, "age": 9.0}, "it has its own age"


def test_the_broker_lets_each_side_do_one_thing_with_the_topic() -> None:
    text = (REPO / "configs" / "mosquitto" / "acl.example").read_text(encoding="utf-8")
    user, found = "", []
    for line in text.splitlines():
        if line.startswith("user "):
            user = line.split()[1]
        elif "camp-tender-ha" in line and not line.startswith("#"):
            found.append((user, *line.split()[1:]))
    assert found == [
        ("camp-tender", "read", READINGS_TOPIC),
        ("homeassistant", "write", READINGS_TOPIC),
    ]


def settings(**extra: str) -> Settings:
    env = {"CAMP_TENDER_API_TOKEN": "k7Qm2vXz9LrT4wBn8sYc1dFg", "CAMP_TENDER_GX_ENABLED": "true"}
    env |= {"CAMP_TENDER_GX_HOST": "gx", "CAMP_TENDER_GX_PORTAL_ID": "p"} | extra
    return Settings.from_env(env)


def test_it_is_off_by_default_and_needs_the_broker() -> None:
    assert Gateway(settings(), ()).ha is None
    with pytest.raises(ConfigError, match="HA_READINGS_ENABLED needs MQTT_ENABLED"):
        settings(CAMP_TENDER_HA_READINGS_ENABLED="true")


def test_every_configured_source_is_listed_as_down_from_the_start() -> None:
    """Else the UI could say "All normal" until the first connection attempt has failed."""
    on = {"CAMP_TENDER_HA_READINGS_ENABLED": "true", "CAMP_TENDER_MQTT_ENABLED": "true"}
    down = {
        source: (status.connected, status.quality)
        for source, status in Gateway(settings(**on), ()).store.sources().items()
    }
    assert down == dict.fromkeys((Source.BLE, Source.GX, Source.WATCHDOG), (False, None))
    without = Gateway(settings(**on, CAMP_TENDER_NOT_FITTED="shore"), ()).store.sources()
    assert Source.WATCHDOG not in without
    with_can = Gateway(settings(CAMP_TENDER_CAN_ENABLED="true"), ()).store.sources()
    assert with_can[Source.IDS_CAN].connected is False


def test_what_is_not_fitted_has_no_record_and_no_source() -> None:
    on = {"CAMP_TENDER_HA_READINGS_ENABLED": "true", "CAMP_TENDER_MQTT_ENABLED": "true"}
    gateway = Gateway(settings(**on, CAMP_TENDER_NOT_FITTED="shore, tank.grey_2,solar.power"), ())
    names = {record.logical_device_id for record in gateway.store.snapshot().records}
    assert not any(name.startswith("shore.") for name in names)
    assert {"tank.grey_1", "solar.current"} <= names
    assert not {"tank.grey_2", "solar.power"} & names
    assert gateway.ha is not None
    assert gateway.ha._sources == [Source.BLE], "else the Watchdog would look dead"


@pytest.mark.parametrize("name", ["tank.gray_2", "tank.grey", "shore.", "*", "light.kitchen"])
def test_a_mistyped_not_fitted_stops_startup(name: str) -> None:
    with pytest.raises(ConfigError, match="NOT_FITTED names"):
        Gateway(settings(CAMP_TENDER_NOT_FITTED=name), ())


async def test_the_gateway_takes_the_readings_and_does_not_send_them_back() -> None:
    on = {"CAMP_TENDER_HA_READINGS_ENABLED": "true", "CAMP_TENDER_MQTT_ENABLED": "true"}
    gateway = Gateway(settings(**on), ())
    assert gateway.ha is not None
    assert gateway.publisher is not None
    body = json.dumps({TANK: {"value": 80, "age": 0}, VOLTS: {"value": 120.5, "age": 0}})
    gateway.ha._set_link(True)
    gateway.ha.handle_message(READINGS_TOPIC, body, retained=False)
    record = gateway.store.get(TANK)
    assert record is not None
    assert (record.value, record.source, record.quality) == (80.0, Source.BLE, Quality.VALID)

    topics = []

    class Client:
        async def publish(
            self, topic: str, payload: str, qos: int = 0, retain: bool = False
        ) -> None:
            topics.append(topic)

    await gateway.publisher.publish_tick(Client())
    assert "camp-tender/state/gx.battery.soc" in topics
    assert not any("tank" in topic or "shore" in topic for topic in topics)
