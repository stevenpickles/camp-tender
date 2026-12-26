"""A pretend Victron GX, as its local MQTT broker looks to a client.

Behavior is from the README of https://github.com/victronenergy/dbus-flashmq: it publishes
nothing until it gets a keepalive, answers one with every value and then
``full_publish_completed`` with the caller's echo, and stops 60 s after the last one.
"""

from __future__ import annotations

import json
from typing import Any

from mock_coach.model import Coach, Scenario

PORTAL_ID = "mock0gx0portal"
KEEPALIVE_LIFETIME_S = 60.0

type Message = tuple[str, str]


def values(coach: Coach) -> dict[str, float | None]:
    battery: dict[str, float | None] = {
        "system/0/Dc/Battery/Voltage": round(coach.battery_v, 2),
        "system/0/Dc/Battery/Current": round(coach.battery_w / coach.battery_v, 1),
        "system/0/Dc/Battery/Power": round(coach.battery_w),
        "system/0/Dc/Battery/Soc": round(coach.soc, 1),
    }
    if coach.scenario is Scenario.GX_BATTERY_INVALID:
        battery = dict.fromkeys(battery)
    return battery | {
        "system/0/Dc/Pv/Current": round(coach.solar_w / coach.battery_v, 1),
        "system/0/Dc/Pv/Power": round(coach.solar_w),
        "system/0/Ac/ConsumptionOnOutput/L1/Power": round(coach.watts[0]),
        "system/0/Ac/ConsumptionOnOutput/L2/Power": round(coach.watts[1]),
    }


class PretendGx:
    def __init__(self, coach: Coach) -> None:
        self._coach = coach
        self._alive_until: float | None = None
        self._last: dict[str, float | None] = {}

    @property
    def request_topic(self) -> str:
        return f"R/{PORTAL_ID}/keepalive"

    def on_keepalive(self, payload: bytes | str, now: float) -> list[Message]:
        """Everything, then the message that says everything has been sent."""
        if self._coach.scenario is Scenario.GX_SILENT:
            return []
        self._alive_until = now + KEEPALIVE_LIFETIME_S
        self._last = values(self._coach)
        done: dict[str, Any] = {"value": 1}
        if (echo := _echo(payload)) is not None:
            done["full-publish-completed-echo"] = echo
        return [
            *(_message(path, value) for path, value in self._last.items()),
            (f"N/{PORTAL_ID}/full_publish_completed", json.dumps(done)),
        ]

    def changes(self, now: float) -> list[Message]:
        """What differs from the last report, while a client keeps the GX awake."""
        if self._coach.scenario is Scenario.GX_SILENT:
            return []
        if self._alive_until is None or now > self._alive_until:
            return []
        before, self._last = self._last, values(self._coach)
        return [
            _message(path, value)
            for path, value in self._last.items()
            if path not in before or before[path] != value
        ]


def _message(path: str, value: float | None) -> Message:
    return f"N/{PORTAL_ID}/{path}", json.dumps({"value": value})


def _echo(payload: bytes | str) -> str | None:
    try:
        options = json.loads(payload)["keepalive-options"]
        return next(str(o[key]) for o in options for key in o if key.endswith("completed-echo"))
    except (ValueError, KeyError, TypeError, StopIteration):
        return None
