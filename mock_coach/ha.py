"""Pretend OneControl and Watchdog entities in Home Assistant.

On the coach these come from two Bluetooth integrations, which cannot be mocked without
inventing their radio protocols. So the mock starts one step later, with the entities, made
through MQTT discovery. It says nothing about whether the integrations work.

They have the ``todo_m2_`` placeholder IDs that configs/homeassistant uses, so the real
templates, automation and dashboard run unchanged. All are read-only: ``sensor`` and
``binary_sensor`` are the only kinds there are.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from mock_coach.model import AWNINGS, LIGHT_NAMES, SLIDES, ZONES, Coach, Scenario

PREFIX = "camp-tender-mock"

type Value = bool | float | str | None
type Message = tuple[str, str]


@dataclass(frozen=True, slots=True)
class Entity:
    device: Literal["onecontrol", "watchdog"]
    field: str
    name: str
    unit: str | None = None
    device_class: str | None = None
    kind: Literal["sensor", "binary_sensor"] = "sensor"

    @property
    def entity_id(self) -> str:
        return f"{self.kind}.todo_m2_{self.device}_{self.field}"


def _watchdog(field: str, name: str, unit: str, device_class: str) -> Entity:
    return Entity("watchdog", field, name, unit, device_class)


def _tank(field: str, name: str) -> Entity:
    return Entity("onecontrol", field, name, "%")


def _flag(field: str, name: str) -> Entity:
    return Entity("onecontrol", field, name, kind="binary_sensor")


def _named(field: str, unit: str | None = None, device_class: str | None = None) -> Entity:
    return Entity("onecontrol", field, field.replace("_", " ").capitalize(), unit, device_class)


def thirds(level: float) -> int:
    """What the coach's probes can tell apart: empty, 1/3, 2/3 or full (the owner's app).

    The numbers are a guess. TODO(M2): what the integration really sends for 1/3 and 2/3.
    """
    return 100 if level >= 90 else 67 if level >= 60 else 33 if level >= 30 else 0


ENTITIES = (
    _watchdog("voltage_line_1", "Voltage line 1", "V", "voltage"),
    _watchdog("current_line_1", "Current line 1", "A", "current"),
    _watchdog("power_line_1", "Power line 1", "W", "power"),
    _watchdog("voltage_line_2", "Voltage line 2", "V", "voltage"),
    _watchdog("current_line_2", "Current line 2", "A", "current"),
    _watchdog("power_line_2", "Power line 2", "W", "power"),
    _watchdog("energy", "Energy", "kWh", "energy"),
    Entity("onecontrol", "system_voltage", "System voltage", "V", "voltage"),
    _tank("fresh_tank", "Fresh tank"),
    _tank("grey_tank_1", "Grey tank 1"),
    _tank("grey_tank_2", "Grey tank 2"),
    _tank("black_tank", "Black tank"),
    _tank("fuel_tank", "Fuel tank"),
    Entity("onecontrol", "data_healthy", "Data healthy", kind="binary_sensor"),
    *(_flag(field, f"{name} light") for field, name in LIGHT_NAMES.items()),
    _flag("water_pump", "Water pump"),
    _flag("fresh_tank_heater", "Fresh tank heater"),
    _flag("holding_tanks_heater", "Holding tanks heater"),
    *(_named(f"{zone}_temperature", unit="°F", device_class="temperature") for zone in ZONES),
    *(_named(f"{zone}_action") for zone in ZONES),
    Entity("onecontrol", "generator", "Generator"),
    *(_named(motor) for motor in SLIDES + AWNINGS),
    Entity("onecontrol", "leveling", "Leveling"),
)
DEVICES = {"onecontrol": "MOCK OneControl", "watchdog": "MOCK Watchdog"}


def state_topic(device: str) -> str:
    return f"{PREFIX}/{device}/state"


def availability_topic(device: str) -> str:
    return f"{PREFIX}/{device}/status"


def discovery() -> list[Message]:
    messages = []
    for entity in ENTITIES:
        unique = f"mock_{entity.device}_{entity.field}"
        config: dict[str, Any] = {
            "name": entity.name,
            "unique_id": unique,
            "default_entity_id": entity.entity_id,
            "state_topic": state_topic(entity.device),
            "value_template": f"{{{{ value_json.{entity.field} }}}}",
            "availability_topic": availability_topic(entity.device),
            "device": {
                "identifiers": [f"mock_{entity.device}"],
                "name": DEVICES[entity.device],
                "manufacturer": "MOCK, not real equipment",
            },
        }
        if entity.kind == "binary_sensor":
            config["value_template"] = (
                f"{{{{ {{true: 'ON', false: 'OFF'}}.get(value_json.{entity.field}) }}}}"
            )
        if entity.device_class:
            config["device_class"] = entity.device_class
        if entity.unit:
            config["unit_of_measurement"] = entity.unit
            total = entity.device_class == "energy"
            config["state_class"] = "total_increasing" if total else "measurement"
        topic = f"homeassistant/{entity.kind}/{PREFIX}/{unique}/config"
        messages.append((topic, json.dumps(config)))
    return messages


def readings(coach: Coach) -> dict[str, dict[str, Value]]:
    meter = coach.meter
    watchdog: dict[str, Value] = {"energy": round(meter.energy_kwh, 3)}
    for line, volts, watts in zip((1, 2), meter.volts, meter.watts, strict=True):
        watchdog[f"voltage_line_{line}"] = round(volts, 2)
        watchdog[f"current_line_{line}"] = round(watts / volts, 3)
        watchdog[f"power_line_{line}"] = round(watts, 1)
    failed = coach.scenario is Scenario.TANK_SENSOR_FAILED
    onecontrol: dict[str, Value] = {
        "system_voltage": round(coach.battery_v, 2),
        # Absent, not 0: an empty tank and a dead sensor must not look the same.
        "fresh_tank": None if failed else thirds(coach.tanks["fresh"]),
        "grey_tank_1": thirds(coach.tanks["grey_1"]),
        "grey_tank_2": thirds(coach.tanks["grey_2"]),
        "black_tank": thirds(coach.tanks["black"]),
        "fuel_tank": thirds(coach.tanks["fuel"]),
        "data_healthy": True,
        "water_pump": True,
        "fresh_tank_heater": False,
        "holding_tanks_heater": False,
        "generator": "off",
        "leveling": "extended",
    }
    onecontrol |= {name: coach.light(name) for name in LIGHT_NAMES}
    onecontrol |= {f"{zone}_temperature": round(coach.temperature(zone)) for zone in ZONES}
    onecontrol |= {f"{zone}_action": coach.action(zone) for zone in ZONES}
    # The motor, not the position: nobody can tell from this whether a slide is in or out.
    onecontrol |= dict.fromkeys(SLIDES + AWNINGS, "stopped")
    return {"watchdog": watchdog, "onecontrol": onecontrol}


def updates(coach: Coach) -> list[Message]:
    """One second's worth of availability and readings."""
    scenario = coach.scenario
    # The Watchdog runs from the shore power it measures.
    gone = {
        "watchdog": scenario in (Scenario.WATCHDOG_GONE, Scenario.SHORE_LOST),
        "onecontrol": scenario is Scenario.ONECONTROL_GONE,
    }
    messages = []
    for device, reading in readings(coach).items():
        messages.append((availability_topic(device), "offline" if gone[device] else "online"))
        # A frozen Watchdog is still sent: like the real integration, it repeats itself.
        if not gone[device]:
            messages.append((state_topic(device), json.dumps(reading)))
    return messages
