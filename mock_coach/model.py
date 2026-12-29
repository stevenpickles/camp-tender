"""The pretend coach itself: one electrical system, tanks, and equipment states.

The numbers are plausible, not measured. They agree with each other (what the inverter
draws leaves the battery), so a wrong sign or a swapped leg shows up on a dashboard.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from enum import StrEnum

BATTERY_WH = 7000.0
LOAD_W = (350.0, 220.0)
AIR_CONDITIONER_W = 1350.0
CHARGER_EFFICIENCY = 0.92
LIGHT_W = 12.0
# The names in the owner's OneControl app, 2026-12-27.
LIGHT_NAMES = {
    "light_front_awning": "Front Awning",
    "light_front_cap": "Front Cap",
    "light_galley": "Galley",
    "light_garage_awning": "Garage Awning",
    "light_garage_ceiling": "Garage Ceiling",
    "light_kitchen_accent": "Kitchen Accent",
    "light_kitchen_ceiling": "Kitchen Ceiling",
    "light_kitchen_pendants": "Kitchen Pendants",
    "light_kitchen_under_cabinet": "Kitchen Under Cabinet",
    "light_living_room_ceiling": "Living Room Ceiling",
    "light_loft": "Loft",
    "light_ods_flood": "ODS Flood",
    "light_patio_awning": "Patio Awning",
    "light_slide_awning": "Slide Awning",
    "light_slide_ceiling": "Slide Ceiling",
    "light_soffit": "Soffit",
    "light_underbody_accent": "Underbody Accent",
}
LIGHTS = tuple(LIGHT_NAMES)
AWNINGS = ("front_awning", "garage_awning", "patio_awning", "slide_awning")
SLIDES = ("slide_1", "slide_2", "slide_3")
ZONES = {"bedroom": 76.0, "garage": 72.0, "main": 71.0}
METER_ZERO = 1_798_243_200  # 2026-12-26, in Unix time


class Scenario(StrEnum):
    """What is wrong with the coach right now."""

    NORMAL = "normal"
    SHORE_LOST = "shore-lost"
    WATCHDOG_GONE = "watchdog-gone"
    WATCHDOG_FROZEN = "watchdog-frozen"
    ONECONTROL_GONE = "onecontrol-gone"
    TANK_SENSOR_FAILED = "tank-sensor-failed"
    GX_SILENT = "gx-silent"
    GX_BATTERY_INVALID = "gx-battery-invalid"
    CAN_SILENT = "can-silent"
    CAN_ADDRESS_SWAP = "can-address-swap"
    LIGHT_STUCK = "light-stuck"


@dataclass(frozen=True, slots=True)
class Meter:
    volts: tuple[float, float]
    watts: tuple[float, float]
    energy_kwh: float


class Coach:
    """Steps through simulated time. ``speed`` is simulated seconds per real second."""

    def __init__(self, *, speed: float = 60.0, seed: int | None = None) -> None:
        if not 0 < speed <= 3600:
            raise ValueError("speed must be above 0 and at most 3600")
        self._speed = speed
        self._random = random.Random(seed)  # noqa: S311 - sensor noise, not a secret
        self.scenario = Scenario.NORMAL
        self.seconds = 9 * 3600.0  # starts at 09:00
        self._switched: dict[str, bool] = {}
        self.soc = 72.0
        # Follows the date, so a restart at the same speed moves the meter forward, not back.
        # A slower speed, or a clock that starts too early, can still move it back.
        self.energy_kwh = max(0.0, (time.time() - METER_ZERO) / 3600 * speed * 8.0)
        self.tanks = {"fresh": 80.0, "grey_1": 15.0, "grey_2": 10.0, "black": 20.0, "fuel": 100.0}
        self.volts = (0.0, 0.0)
        self.watts = (0.0, 0.0)
        """What the inverter delivers on each leg."""
        self.shore_watts = (0.0, 0.0)
        """What the shore cord carries: the same loads, and the charger on leg 1."""
        self.meter = Meter(self.volts, self.shore_watts, self.energy_kwh)
        """What the Watchdog last measured. It stops moving when the Watchdog is frozen."""
        self.solar_w = 0.0
        self.battery_w = 0.0
        self.step(0.0)

    @property
    def shore(self) -> bool:
        return self.scenario is not Scenario.SHORE_LOST

    @property
    def hour(self) -> float:
        return self.seconds / 3600 % 24

    @property
    def _dark(self) -> bool:
        return self.hour >= 18 or self.hour < 6

    def light(self, name: str) -> bool:
        """On after dark, unless somebody has switched it since the last dusk or dawn."""
        return self._switched.get(name, self._dark)

    def switch(self, name: str, on: bool) -> None:
        if name not in LIGHTS:
            raise ValueError(f"{name} is not a light")
        if self.scenario is not Scenario.LIGHT_STUCK:
            self._switched[name] = on

    @property
    def cooling(self) -> bool:
        """The air conditioner: 10 minutes on, 10 off, in the afternoon and on shore power."""
        return self.shore and 11 <= self.hour < 20 and self.seconds % 1200 < 600

    def temperature(self, zone: str) -> float:
        """Warmest in mid-afternoon."""
        return ZONES[zone] + 2 * math.sin(math.pi * (self.hour - 9) / 12)

    def action(self, zone: str) -> str:
        """What a zone's equipment is doing. Only the main zone cools, and only two heat."""
        if zone == "main" and self.cooling:
            return "cooling"
        return "heating" if zone != "garage" and self.hour < 6 else "idle"

    @property
    def battery_v(self) -> float:
        """12 V nominal is an assumption. TODO(M2): the coach's battery and its voltage."""
        return 12.6 + 0.008 * self.soc + self.battery_w / 5000

    def step(self, real_seconds: float) -> None:
        elapsed = real_seconds * self._speed
        dark = self._dark
        self.seconds += elapsed
        if self._dark != dark:
            self._switched.clear()
        hours = elapsed / 3600

        load = [watts + self._noise(8) for watts in LOAD_W]
        load[1] += LIGHT_W * sum(self.light(name) for name in LIGHTS)
        load[0] += AIR_CONDITIONER_W if self.cooling else 0.0
        self.watts = (load[0], load[1])
        self.volts = (120.5 + self._noise(0.6), 119.8 + self._noise(0.6))

        daylight = math.sin(math.pi * (self.hour - 6) / 12)
        self.solar_w = max(0.0, 780 * daylight + self._noise(10)) if daylight > 0 else 0.0
        if self.shore:
            # The charger tapers as the battery fills, and the shore carries the loads.
            charger = max(0.0, min(600.0, 40 * (100 - self.soc)))
            self.battery_w = self.solar_w + charger
            self.shore_watts = (load[0] + charger / CHARGER_EFFICIENCY, load[1])
            self.energy_kwh += sum(self.shore_watts) * hours / 1000
        else:
            self.battery_w = self.solar_w - sum(self.watts) / 0.9
            self.shore_watts = (0.0, 0.0)
        if self.soc >= 100 and self.battery_w > 0:
            self.battery_w = 0.0
        self.soc = min(100.0, max(5.0, self.soc + 100 * self.battery_w * hours / BATTERY_WH))

        if self.scenario is not Scenario.WATCHDOG_FROZEN:
            self.meter = Meter(self.volts, self.shore_watts, self.energy_kwh)

        used = 1.5 * hours
        self.tanks["fresh"] = _refill(self.tanks["fresh"] - used, empty=True)
        for name, share in (("grey_1", 0.6), ("grey_2", 0.5), ("black", 0.4)):
            self.tanks[name] = _refill(self.tanks[name] + used * share, empty=False)

    def _noise(self, size: float) -> float:
        return self._random.uniform(-size, size)


def _refill(level: float, *, empty: bool) -> float:
    """Someone fills or dumps a tank before it reaches the end of its range."""
    if empty:
        return 95.0 if level < 5 else level
    return 5.0 if level > 95 else level
