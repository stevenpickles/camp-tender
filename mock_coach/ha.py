"""Pretend OneControl and Watchdog entities in Home Assistant.

On the coach these come from two Bluetooth integrations, which cannot be mocked without
inventing their radio protocols. So the mock starts one step later, with the entities, made
through MQTT discovery. It says nothing about whether the integrations work.

The entities that configs/homeassistant uses have its ``todo_m2_`` placeholder IDs, so the
real templates and dashboard run unchanged. All are read-only: ``sensor`` and
``binary_sensor`` are the only kinds there are.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from mock_coach.model import Coach, Scenario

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
    placeholder: bool = False
    """True if configs/homeassistant refers to it by a ``todo_m2_`` ID."""

    @property
    def entity_id(self) -> str:
        prefix = "todo_m2" if self.placeholder else "mock"
        return f"{self.kind}.{prefix}_{self.device}_{self.field}"


def _watchdog(field: str, name: str, unit: str, device_class: str) -> Entity:
    return Entity("watchdog", field, name, unit, device_class, placeholder=True)


def _tank(field: str, name: str) -> Entity:
    return Entity("onecontrol", field, name, "%", placeholder=True)


ENTITIES = (
    _watchdog("voltage_line_1", "Voltage line 1", "V", "voltage"),
    _watchdog("current_line_1", "Current line 1", "A", "current"),
    _watchdog("power_line_1", "Power line 1", "W", "power"),
    _watchdog("voltage_line_2", "Voltage line 2", "V", "voltage"),
    _watchdog("current_line_2", "Current line 2", "A", "current"),
    _watchdog("power_line_2", "Power line 2", "W", "power"),
    _watchdog("energy", "Energy", "kWh", "energy"),
    Entity("onecontrol", "system_voltage", "System voltage", "V", "voltage", placeholder=True),
    _tank("fresh_tank", "Fresh tank"),
    _tank("grey_tank_1", "Grey tank 1"),
    _tank("grey_tank_2", "Grey tank 2"),
    _tank("black_tank", "Black tank"),
    Entity("onecontrol", "data_healthy", "Data healthy", kind="binary_sensor", placeholder=True),
    Entity("onecontrol", "interior_lights", "Interior lights", kind="binary_sensor"),
    Entity("onecontrol", "awning_light", "Awning light", kind="binary_sensor"),
    Entity("onecontrol", "water_pump", "Water pump", kind="binary_sensor"),
    Entity("onecontrol", "water_heater", "Water heater", kind="binary_sensor"),
    Entity("onecontrol", "furnace", "Furnace", kind="binary_sensor"),
    Entity("onecontrol", "air_conditioner", "Air conditioner", kind="binary_sensor"),
    Entity("onecontrol", "generator", "Generator running", kind="binary_sensor"),
    Entity("onecontrol", "slide", "Slide"),
    Entity("onecontrol", "awning", "Awning"),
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
    amps = [watts / volts for watts, volts in zip(coach.shore_watts, coach.volts, strict=True)]
    watchdog: dict[str, Value] = {"energy": round(coach.energy_kwh, 3)}
    for line in (1, 2):
        watchdog[f"voltage_line_{line}"] = round(coach.volts[line - 1], 2)
        watchdog[f"current_line_{line}"] = round(amps[line - 1], 3)
        watchdog[f"power_line_{line}"] = round(coach.shore_watts[line - 1], 1)
    failed = coach.scenario is Scenario.TANK_SENSOR_FAILED
    onecontrol: dict[str, Value] = {
        "system_voltage": round(coach.battery_v, 2),
        # Absent, not 0: an empty tank and a dead sensor must not look the same.
        "fresh_tank": None if failed else round(coach.tanks["fresh"]),
        "grey_tank_1": round(coach.tanks["grey_1"]),
        "grey_tank_2": round(coach.tanks["grey_2"]),
        "black_tank": round(coach.tanks["black"]),
        "data_healthy": True,
        "interior_lights": coach.lights,
        "awning_light": coach.lights,
        "water_pump": True,
        "water_heater": coach.shore,
        "furnace": coach.hour < 6,
        "air_conditioner": coach.cooling,
        "generator": False,
        "slide": "extended",
        "awning": "retracted",
        "leveling": "level",
    }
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
        frozen = device == "watchdog" and scenario is Scenario.WATCHDOG_FROZEN
        if not gone[device] and not frozen:
            messages.append((state_topic(device), json.dumps(reading)))
    return messages
