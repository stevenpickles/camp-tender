"""The pretend coach: safely apart from the real one, and shaped like what the gateway expects."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from camp_tender.drivers.base import Sample
from camp_tender.drivers.home_assistant import HA_FIELDS
from camp_tender.drivers.ids_can import CanState, LinkInfo
from camp_tender.drivers.victron_gx import GX_FIELDS, VictronGxDriver
from camp_tender.models import DeviceClass, Source
from camp_tender.protocol.ids_can_codec import CanFrame, NodeInventory

from mock_coach import can_nodes, gx, ha
from mock_coach.__main__ import read_scenario, write_scenario
from mock_coach.model import AWNINGS, LIGHTS, SLIDES, Coach, Scenario
from tests.helpers import static_rules as rules
from tests.helpers.fakes import FakeClock

REPO = Path(__file__).resolve().parents[2]
MOCK_COMPOSE = (REPO / "mock_coach" / "docker-compose.yml").read_text(encoding="utf-8")


def coach(scenario: Scenario = Scenario.NORMAL, hours: float = 0.0) -> Coach:
    made = Coach(speed=3600, seed=1)
    made.scenario = scenario
    for _ in range(round(hours * 60)):
        made.step(1 / 60)
    return made


# --- kept apart from the real system ---


def test_the_mock_stack_cannot_reach_the_real_one() -> None:
    assert rules.mock_compose_problems(MOCK_COMPOSE) == []


BROKER = "  broker:\n"


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("network_mode: service:can-bus", "network_mode: host", "network_mode host"),
        ("network_mode: service:can-bus", "network_mode: container:camp-tender", "network_mode"),
        (
            "\nservices:\n",
            "\nnetworks: {default: {external: true, name: host}}\nservices:\n",
            "networks",
        ),
        ("\nservices:\n", "\ninclude: [../docker-compose.yml]\nservices:\n", "include"),
        ("name: camp-tender-mock", "name: camp-tender", "own name"),
        ("127.0.0.1:18099:8099", "18099:8099", "ports"),
        ("127.0.0.1:18123:8123", "0.0.0.0:18123:8123", "ports"),
        ("127.0.0.1:18123:8123", "127.0.0.1:8123:8123", "ports"),
        ("cap_add: [CHOWN, ", "cap_add: [NET_ADMIN, CHOWN, ", "cap_add ['NET_ADMIN']"),
        ("cap_add: [CHOWN, ", "cap_add: [CAP_NET_ADMIN, CHOWN, ", "cap_add ['CAP_NET_ADMIN']"),
        ("cap_add: [NET_ADMIN]", "cap_add: [ALL]", "cap_add ['ALL']"),
        ("    cap_drop: [ALL]\n", "", "cap_drop"),
        ("[no-new-privileges:true]", "[seccomp:unconfined]", "security_opt"),
        (BROKER, BROKER + "    privileged: true\n", "privileged"),
        (BROKER, BROKER + "    networks: [camp-tender_default]\n", "networks"),
        (BROKER, BROKER + "    volumes_from: ['container:camp-tender']\n", "volumes_from"),
        (BROKER, BROKER + "    userns_mode: host\n", "userns_mode"),
        (BROKER, BROKER + "    extra_hosts: ['real:host-gateway']\n", "extra_hosts"),
        ("./mosquitto.conf:", "/run/camp-tender:", "volume /run/camp-tender"),
        ("./mosquitto.conf:", "../../../var/run/docker.sock:", "volume ../../../var"),
        ("../data/mock/homeassistant:", "../data/homeassistant:", "volume ../data/homeassistant"),
        ("../data/mock/api_token", "../data/secrets/api_token", "secret api_token"),
        ("./mosquitto.conf:", "./${X:-../../../var/run/docker.sock}:", "variable in"),
        ("mock/api_token", "mock/${X:-../secrets/api_token}", "variable in"),
        ("configuration.yaml:ro", "configuration.yaml", "can write to ../configs/homeassistant"),
        ("./:/mock/mock_coach:ro", "./:/mock/mock_coach", "can write to ./"),
        (
            "../data/mock/homeassistant:",
            "../data/mock/../../configs/homeassistant:",
            "can write to ../data/mock/../../configs/homeassistant",
        ),
        ("read_only: true", "read_only: false", "not read_only"),
        ("build: {context: ..,", "build: {network: host, context: ..,", "build"),
        ("MOCK_CAN: vcan0", "MOCK_CAN: can0", "MOCK_CAN=can0"),
        ("MOCK_BROKER: broker", "MOCK_BROKER: host.docker.internal", "MOCK_BROKER"),
        ("CAN_INTERFACE: vcan0", "CAN_INTERFACE: can0", "CAN_INTERFACE=can0"),
        ("2.1.4-alpine@sha256:", "2.1.4-alpine#", "no digest"),
    ],
)
def test_a_way_out_of_the_mock_stack_is_detected(old: str, new: str, problem: str) -> None:
    assert old in MOCK_COMPOSE, "the file changed: update this sample"
    found = rules.mock_compose_problems(MOCK_COMPOSE.replace(old, new))
    assert any(problem in line for line in found), found


def test_the_mock_runs_the_same_images_as_the_real_stack() -> None:
    real = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    mock = yaml.safe_load(MOCK_COMPOSE)["services"]
    assert mock["homeassistant"]["image"] == real["homeassistant"]["image"]
    assert mock["broker"]["image"] == mock["can-bus"]["image"] == real["mosquitto"]["image"]


def test_the_mock_keeps_the_gateways_mqtt_rules() -> None:
    files = sorted((REPO / "mock_coach").glob("*.py"))
    text = {path.name: path.read_text(encoding="utf-8") for path in files}
    for name, source in text.items():
        assert rules.retained_publishes(name, source) == []
        assert rules.command_topics(name, source) == []
    everything = "\n".join(text.values())
    assert everything.count(".publish(") == 1
    assert "client.publish(topic, payload, qos=0, retain=False)" in everything
    assert everything.count(".subscribe(") == 1
    assert "client.subscribe(pretend.request_topic, qos=0)" in everything


def test_no_gateway_code_knows_about_the_mock() -> None:
    for path in (REPO / "gateway").rglob("*.py"):
        assert "mock_coach" not in path.read_text(encoding="utf-8"), path


def link(kind: str | None) -> LinkInfo:
    return LinkInfo(
        kind=kind,
        up=True,
        listen_only=True,
        bitrate=250_000,
        restart_ms=0,
        state=CanState.ACTIVE,
    )


@pytest.mark.parametrize("info", [link("can"), link(None), link("vxcan"), None])
def test_the_mock_never_opens_a_bus_that_is_not_virtual(info: LinkInfo | None) -> None:
    def opener(name: str) -> Any:
        pytest.fail(f"opened {name}")

    with pytest.raises(can_nodes.NotAMockBusError):
        can_nodes.open_mock_bus("can0", read=lambda _: info, opener=opener)


def test_the_mock_opens_a_virtual_bus() -> None:
    opened = can_nodes.open_mock_bus("vcan0", read=lambda _: link("vcan"), opener=str.upper)
    assert opened == "VCAN0"


# --- CAN ---


def seen_by_the_gateway(scenario: Scenario) -> NodeInventory:
    clock = FakeClock()
    inventory = NodeInventory(clock)
    for can_id, data in can_nodes.announcements(scenario):
        inventory.observe(CanFrame(can_id, False, data, clock.now))
    assert inventory.malformed_frames == 0
    return inventory


def test_the_gateway_reads_every_pretend_node() -> None:
    found = {n.address: n.identity.device_class for n in seen_by_the_gateway(Scenario.NORMAL).nodes}
    nodes = can_nodes.NODES
    assert len(found) == len(nodes)
    assert found[nodes["fresh_tank"].address] is DeviceClass.TANK_SENSOR
    assert found[nodes["generator"].address] is DeviceClass.GENERATOR
    assert found[nodes["slide_1"].address] is DeviceClass.MOMENTARY_H_BRIDGE
    assert found[nodes["leveler"].address] is DeviceClass.LEVELER
    # Nobody has captured a G3250 light, so the mock must not pretend to know its type.
    assert found[nodes["light_galley"].address] is DeviceClass.UNKNOWN


def test_address_swap_makes_the_lights_address_ambiguous() -> None:
    address = can_nodes.NODES[can_nodes.SWAPPED_LIGHT].address
    assert len(seen_by_the_gateway(Scenario.NORMAL).at_address(address)) == 1
    assert len(seen_by_the_gateway(Scenario.CAN_ADDRESS_SWAP).at_address(address)) == 2


@pytest.mark.parametrize("scenario", [Scenario.CAN_SILENT, Scenario.ONECONTROL_GONE])
def test_silent_nodes_send_nothing(scenario: Scenario) -> None:
    assert can_nodes.announcements(scenario) == []


# --- Victron GX, through the gateway's own driver ---


class GxLink:
    """The gateway's driver joined to the pretend GX, without a broker between them."""

    def __init__(self, pretend: gx.PretendGx) -> None:
        self.samples: dict[str, Sample] = {}
        self.links: list[bool] = []
        self.driver = VictronGxDriver(
            portal_id=gx.PORTAL_ID,
            client_factory=lambda: pytest.fail("no network here"),
            sink=lambda sample: self.samples.update({sample.logical_device_id: sample}),
            on_link=lambda source, up: self.links.append(up),
        )
        self.pretend = pretend

    async def keepalive(self, now: float) -> None:
        sent: list[tuple[str, str]] = []

        class Client:
            async def publish(
                self, topic: str, payload: str, qos: int = 0, retain: bool = False
            ) -> None:
                sent.append((topic, payload))

        await self.driver._publish_keepalive(Client(), self.pretend.request_topic)  # type: ignore[arg-type]
        self.deliver(self.pretend.on_keepalive(sent[0][1], now))

    def deliver(self, messages: list[gx.Message]) -> None:
        for topic, payload in messages:
            self.driver.handle_message(topic, payload, retained=False)


async def test_the_gateway_reads_every_gx_value() -> None:
    joined = GxLink(gx.PretendGx(coach(hours=3)))
    await joined.keepalive(0.0)
    assert joined.driver.connected
    assert joined.links == [True]
    assert {f.logical_device_id for f in GX_FIELDS} == set(joined.samples)
    assert all(sample.value is not None for sample in joined.samples.values())
    assert all(sample.source is Source.GX for sample in joined.samples.values())


async def test_an_invalid_gx_battery_is_absent_not_zero() -> None:
    joined = GxLink(gx.PretendGx(coach(Scenario.GX_BATTERY_INVALID, hours=3)))
    await joined.keepalive(0.0)
    assert joined.samples["gx.battery.soc"].value is None
    assert joined.samples["solar.power"].value is not None


async def test_a_silent_gx_never_completes() -> None:
    joined = GxLink(gx.PretendGx(coach(Scenario.GX_SILENT)))
    await joined.keepalive(0.0)
    assert not joined.driver.connected


def test_the_gx_reports_changes_only_while_kept_awake() -> None:
    simulated = coach()
    pretend = gx.PretendGx(simulated)
    assert pretend.changes(0.0) == []
    pretend.on_keepalive("{}", 0.0)
    assert pretend.changes(1.0) == [], "nothing changed yet"
    simulated.step(1.0)
    assert pretend.changes(60.0)
    simulated.step(1.0)
    assert pretend.changes(60.1) == []


# --- Home Assistant ---


def test_every_placeholder_in_the_real_configuration_has_a_pretend_entity() -> None:
    used = set()
    for path in (REPO / "configs" / "homeassistant").rglob("*.yaml"):
        used |= set(
            re.findall(
                r"todo_m2_(?:watchdog|onecontrol)_[a-z0-9_]*[a-z0-9]", path.read_text("utf-8")
            )
        )
    assert used
    provided = {e.entity_id.partition(".")[2] for e in ha.ENTITIES}
    assert used == provided


def test_discovery_offers_no_way_to_control_anything() -> None:
    messages = ha.discovery()
    assert len({topic for topic, _ in messages}) == len(ha.ENTITIES)
    for topic, payload in messages:
        assert re.match(r"homeassistant/(sensor|binary_sensor)/", topic)
        assert "command" not in payload
        assert json.loads(payload)["device"]["name"].startswith("MOCK")


def test_every_entity_has_a_reading() -> None:
    readings = ha.readings(coach())
    for entity in ha.ENTITIES:
        assert readings[entity.device][entity.field] is not None


def published(scenario: Scenario, hours: float = 0.0) -> dict[str, str]:
    return dict(ha.updates(coach(scenario, hours)))


@pytest.mark.parametrize("scenario", [Scenario.SHORE_LOST, Scenario.WATCHDOG_GONE])
def test_a_watchdog_without_power_is_offline_not_zero(scenario: Scenario) -> None:
    messages = published(scenario)
    assert messages[ha.availability_topic("watchdog")] == "offline"
    assert ha.state_topic("watchdog") not in messages
    assert messages[ha.availability_topic("onecontrol")] == "online"


def test_shore_power_also_carries_the_battery_charger() -> None:
    simulated = coach()
    simulated.seconds = 2 * 3600.0  # no solar at night
    simulated.step(0.0)
    reading = ha.readings(simulated)["watchdog"]
    drawn = float(reading["power_line_1"] or 0) + float(reading["power_line_2"] or 0)
    assert simulated.battery_w > 0
    assert drawn > sum(simulated.watts) + simulated.battery_w


def test_a_frozen_watchdog_repeats_itself_while_the_coach_goes_on() -> None:
    simulated = coach()
    simulated.scenario = Scenario.WATCHDOG_FROZEN
    before = dict(ha.updates(simulated))
    simulated.step(1.0)
    after = dict(ha.updates(simulated))
    assert after[ha.availability_topic("watchdog")] == "online"
    assert after[ha.state_topic("watchdog")] == before[ha.state_topic("watchdog")]
    assert simulated.shore_watts != simulated.meter.watts
    simulated.scenario = Scenario.NORMAL
    simulated.step(1.0)
    assert (
        dict(ha.updates(simulated))[ha.state_topic("watchdog")] != after[ha.state_topic("watchdog")]
    )


def test_a_failed_tank_sensor_is_null_not_zero() -> None:
    reading = json.loads(published(Scenario.TANK_SENSOR_FAILED)[ha.state_topic("onecontrol")])
    assert reading["fresh_tank"] is None
    assert reading["fuel_tank"] == 100


def test_the_mock_has_what_the_gateway_expects_of_onecontrol() -> None:
    """Both lists are from the owner's app, and written down twice so that they check each other."""
    ids = {f.logical_device_id for f in HA_FIELDS}
    assert {f"light.{n.removeprefix('light_')}" for n in LIGHTS} == {
        name for name in ids if name.startswith("light.")
    }
    assert len(LIGHTS) == 17
    assert {f"motion.{n}" for n in SLIDES + AWNINGS} == {n for n in ids if n.startswith("motion.")}


def test_the_mock_says_no_more_than_the_coach_can() -> None:
    for hour in range(0, 24, 3):
        reading = json.loads(published(Scenario.NORMAL, hour)[ha.state_topic("onecontrol")])
        tanks = {
            value for name, value in reading.items() if "tank" in name and "heater" not in name
        }
        assert tanks <= {0, 33, 67, 100}
        assert {reading[name] for name in SLIDES + AWNINGS} == {"stopped"}, "never in or out"


@pytest.mark.parametrize(
    ("level", "shown"), [(5, 0), (29, 0), (30, 33), (59, 33), (60, 67), (89, 67), (90, 100)]
)
def test_a_tank_reports_the_step_it_has_reached(level: float, shown: int) -> None:
    assert ha.thirds(level) == shown


# --- the coach itself ---


def test_a_week_of_use_stays_plausible() -> None:
    simulated = coach()
    energy = simulated.energy_kwh
    for _ in range(7 * 24 * 6):
        simulated.step(1 / 6)
        assert 5 <= simulated.soc <= 100
        assert all(0 < level <= 100 for level in simulated.tanks.values())
        assert all(watts > 0 for watts in simulated.watts)
        assert 11 < simulated.battery_v < 15
        assert simulated.energy_kwh >= energy
        energy = simulated.energy_kwh


def test_losing_shore_power_drains_the_battery() -> None:
    simulated = coach(Scenario.SHORE_LOST)
    simulated.seconds = 20 * 3600.0  # after dark, so no solar
    before, energy = simulated.soc, simulated.energy_kwh
    simulated.step(1.0)
    assert simulated.battery_w < 0
    assert simulated.soc < before
    assert simulated.energy_kwh == energy
    assert not simulated.cooling


@pytest.mark.parametrize("speed", [0, -1, 3601, float("nan")])
def test_an_unusable_speed_is_refused(speed: float) -> None:
    with pytest.raises(ValueError, match="speed"):
        Coach(speed=speed)


def test_scenario_file(tmp_path: Path) -> None:
    path = tmp_path / "scenario"
    assert read_scenario(path) is Scenario.NORMAL
    write_scenario(path, Scenario.GX_SILENT)
    assert read_scenario(path) is Scenario.GX_SILENT


def test_a_scenario_change_is_never_seen_half_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "scenario"
    write_scenario(path, Scenario.SHORE_LOST)
    monkeypatch.setattr(Path, "replace", lambda *_: None)  # stopped just before the swap
    write_scenario(path, Scenario.GX_SILENT)
    assert read_scenario(path) is Scenario.SHORE_LOST
