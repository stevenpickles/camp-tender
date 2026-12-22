"""The Home Assistant lockdown audit, on synthetic registry files.

Unique IDs here only follow the shape in the integrations' source. They are not real ones:
TODO(M2) replaces guesses with an export from the coach's own Home Assistant.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
MAC = "aabbccddeeff"
ENTRY = "01WATCHDOGENTRY"
type Entity = dict[str, Any]


@pytest.fixture(scope="module")
def audit() -> Any:
    path = REPO / "scripts" / "ha_entity_audit.py"
    spec = importlib.util.spec_from_file_location("ha_entity_audit", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module  # dataclasses look their own module up
    spec.loader.exec_module(module)
    return module


def onecontrol(entity_id: str, suffix: str, *, disabled: bool = False, **extra: Any) -> Entity:
    return {
        "entity_id": entity_id,
        "platform": "ha_onecontrol",
        "unique_id": f"{MAC}_{suffix}",
        "disabled_by": "user" if disabled else None,
    } | extra


def watchdog(entity_id: str, suffix: str, *, disabled: bool = False) -> Entity:
    return {
        "entity_id": entity_id,
        "platform": "hughes_power_watchdog",
        "unique_id": f"{ENTRY}_{suffix}",
        "config_entry_id": ENTRY,
        "disabled_by": "user" if disabled else None,
    }


CLEAN = [
    onecontrol("sensor.fresh_tank", "tank_01"),
    onecontrol("cover.main_slide", "cover_0001", disabled=True),
    onecontrol("switch.generator", "gen_switch_0001", disabled=True),
    watchdog("sensor.l1_power", "l1_power"),
    watchdog("switch.power_relay", "relay", disabled=True),
]


def configured(**changes: Any) -> list[dict[str, Any]]:
    return [
        {"domain": domain, "pref_disable_new_entities": True, "options": {}} | changes
        for domain in ("ha_onecontrol", "hughes_power_watchdog")
    ]


def run(
    audit: Any,
    tmp_path: Path,
    entities: list[Entity],
    entries: list[dict[str, Any]] | None = None,
    *options: str,
) -> int:
    for key, items, rows in (
        ("core.entity_registry", "entities", entities),
        ("core.config_entries", "entries", configured() if entries is None else entries),
    ):
        document = {"version": 1, "key": key, "data": {items: rows}}
        (tmp_path / key).write_text(json.dumps(document))
    result: int = audit.main(["--storage", str(tmp_path), *options])
    return result


def test_locked_down_registry_passes(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(audit, tmp_path, CLEAN) == 0
    assert "PASS" in capsys.readouterr().out


@pytest.mark.parametrize(
    "entity",
    [
        onecontrol("cover.main_slide", "cover_0002"),
        onecontrol("cover.awning", "cover_0003"),
        onecontrol("switch.generator", "gen_switch_0002"),
        onecontrol("button.clear", "clear_lockout"),
        onecontrol("switch.water_heater", "switch_0004"),
        onecontrol("climate.front", "climate_0005"),
        onecontrol("light.kitchen", "light_0006"),
        watchdog("switch.power_relay", "relay"),
        watchdog("switch.neutral", "neutral_detection_control"),
        watchdog("button.reset_energy", "energy_reset"),
        onecontrol("cover.hidden", "cover_0007", hidden_by="user"),
        onecontrol("cover.renamed_to_look_harmless_sensor", "cover_0008"),
        onecontrol("valve.brand_new_kind", "valve_0009"),
        onecontrol("number.unknown", "something_new"),
        watchdog("lock.unknown", "something_new"),
        onecontrol("cover.fork", "cover_1", platform="onecontrol_ble"),
    ],
    ids=lambda entity: entity["entity_id"],
)
def test_one_enabled_writable_entity_fails(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str], entity: Entity
) -> None:
    assert run(audit, tmp_path, [*CLEAN, entity]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_empty_registry_is_not_a_pass(audit: Any, tmp_path: Path) -> None:
    assert run(audit, tmp_path, []) != 0
    assert run(audit, tmp_path, [], []) != 0
    assert run(audit, tmp_path, CLEAN, []) != 0
    only_one = [entity for entity in CLEAN if entity["platform"] == "ha_onecontrol"]
    assert run(audit, tmp_path, only_one) != 0
    assert run(audit, tmp_path, only_one, None, "--only", "ha_onecontrol") == 0


@pytest.mark.parametrize("parent", ["config_entry", "device"])
def test_an_entity_disabled_only_through_its_parent_counts_as_enabled(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str], parent: str
) -> None:
    """Home Assistant enables it again with the device or integration (pinned 2026.12.3)."""
    relay = watchdog("switch.power_relay", "relay") | {"disabled_by": parent}
    entities = [*(e for e in CLEAN if e["entity_id"] != "switch.power_relay"), relay]
    assert run(audit, tmp_path, entities) == 1
    out = capsys.readouterr().out
    assert "switch.power_relay" in out
    assert "then disable the entity straight away" in out
    # Read-only entities disabled the same way are no problem.
    sensor = watchdog("sensor.l2_power", "l2_power") | {"disabled_by": parent}
    assert run(audit, tmp_path, [*CLEAN, sensor]) == 0


@pytest.mark.parametrize("value", ["user", "integration", "hass"])
def test_these_keep_an_entity_disabled(audit: Any, tmp_path: Path, value: str) -> None:
    relay = watchdog("switch.relay_2", "relay") | {"disabled_by": value}
    assert run(audit, tmp_path, [*CLEAN, relay]) == 0


@pytest.mark.parametrize("value", ["", False, 0, "bogus", "USER", ["user"], "config_entry"])
def test_any_other_disabled_by_counts_as_enabled(audit: Any, tmp_path: Path, value: object) -> None:
    """Home Assistant loads a falsy value as enabled; an unknown one may be new."""
    button = watchdog("button.reset_energy", "energy_reset") | {"disabled_by": value}
    assert run(audit, tmp_path, [*CLEAN, button]) == 1


def test_an_allowed_light_needs_no_disabling(audit: Any, tmp_path: Path) -> None:
    """Allowing a light is a deliberate choice, whatever its device is doing."""
    unique_id = f"{MAC}_light_fn0001_01"
    light = onecontrol("light.porch", "light_fn0001_01") | {"disabled_by": "device"}
    assert light["unique_id"] == unique_id
    assert run(audit, tmp_path, [*CLEAN, light], None, "--allow-light", unique_id) == 0


def test_a_disabled_integration_cannot_pass(audit: Any, tmp_path: Path) -> None:
    """With the integration disabled, every entity is, so nothing would be found."""
    entries = configured()
    entries[0]["disabled_by"] = "user"
    disabled = [
        entity | {"disabled_by": "config_entry"} if entity["disabled_by"] is None else entity
        for entity in CLEAN
    ]
    assert run(audit, tmp_path, disabled, entries) == 1
    assert run(audit, tmp_path, CLEAN, entries) == 1
    only = ("--only", "ha_onecontrol")
    assert run(audit, tmp_path, CLEAN, entries, *only) == 1
    # An entity the user disabled stays disabled when the integration comes back.
    assert run(audit, tmp_path, CLEAN) == 0


def test_list_says_which_entities_come_back(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    relay = watchdog("switch.relay_2", "relay") | {"disabled_by": "device"}
    trip = watchdog("button.trip", "trip_restart") | {"disabled_by": "config_entry"}
    run(audit, tmp_path, [*CLEAN, relay, trip], None, "--list")
    lines = capsys.readouterr().out.splitlines()
    through = "(disabled only through its"
    assert f"ENABLED  switch.relay_2  [{ENTRY}_relay] {through} device)" in lines
    assert f"ENABLED  button.trip  [{ENTRY}_trip_restart] {through} integration)" in lines
    assert f"disabled switch.generator  [{MAC}_gen_switch_0001]" in lines


def test_settings_that_could_undo_the_lockdown_fail(audit: Any, tmp_path: Path) -> None:
    assert run(audit, tmp_path, CLEAN, configured(pref_disable_new_entities=False)) == 1
    covers = configured(options={"enable_hold_cover_control": True})
    assert run(audit, tmp_path, CLEAN, covers) == 1


@pytest.mark.parametrize("name", ["core.entity_registry", "core.config_entries"])
@pytest.mark.parametrize(
    "content", [None, "", "{", "[]", "{}", '{"version": 2, "key": "KEY", "data": {}}']
)
def test_unreadable_registry_is_not_a_pass(
    audit: Any, tmp_path: Path, name: str, content: str | None
) -> None:
    run(audit, tmp_path, CLEAN)
    if content is None:
        (tmp_path / name).unlink()
    else:
        (tmp_path / name).write_text(content.replace("KEY", name))
    assert audit.main(["--storage", str(tmp_path)]) == 2


def test_only_the_named_light_can_be_allowed(audit: Any, tmp_path: Path) -> None:
    light = onecontrol("light.kitchen", "light_fn0042_01")
    other = onecontrol("light.porch", "light_fn0043_01")
    slide = onecontrol("cover.slide", "cover_fn0044_01")
    allow = ("--allow-light", light["unique_id"])
    assert run(audit, tmp_path, [*CLEAN, light], None, *allow) == 0
    assert run(audit, tmp_path, [*CLEAN, light, other], None, *allow) == 1
    sneaky = ("--allow-light", slide["unique_id"])
    assert run(audit, tmp_path, [*CLEAN, slide], None, *sneaky) == 1
    by_address = onecontrol("light.kitchen", "light_40")
    old_style = ("--allow-light", by_address["unique_id"])
    assert run(audit, tmp_path, [*CLEAN, by_address], None, *old_style) == 1


def test_other_integrations_are_listed_not_passed_silently(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def other(entity_id: str, platform: str, **extra: Any) -> Entity:
        fields = {"entity_id": entity_id, "platform": platform, "unique_id": "1"}
        return fields | {"disabled_by": None} | extra

    entities = [
        *CLEAN,
        other("switch.dc_load", "victron_mqtt"),
        other("cover.slide", "myrv"),
        other("button.hidden", "esphome", hidden_by="user"),
        other("brand_new_domain.thing", "something"),
        other("sensor.soc", "victron_mqtt"),
        other("switch.off", "mqtt", disabled_by="user"),
        other("switch.comes_back", "mqtt", disabled_by="device"),
    ]
    assert run(audit, tmp_path, entities) == 0
    out = capsys.readouterr().out
    listed = out.partition("NOT CHECKED, review by hand")[2].partition("PASS")[0]
    assert "switch.dc_load [victron_mqtt]" in listed
    assert "cover.slide [myrv]" in listed
    assert "button.hidden [esphome]" in listed, "a hidden entity can still be called"
    assert "brand_new_domain.thing [something]" in listed
    assert "switch.comes_back [mqtt] (disabled only through its device)" in listed
    assert "sensor.soc" not in out
    assert "switch.off" not in out
    assert "PASS for OneControl and Hughes Power Watchdog only" in out
    assert "review by hand: 5" in out.splitlines()[-1]

    # Neither a real problem nor a partial audit is hidden by the list.
    assert run(audit, tmp_path, [*entities, onecontrol("cover.x", "cover_0009")]) == 1
    capsys.readouterr()
    assert run(audit, tmp_path, entities, None, "--only", "ha_onecontrol") == 0
    assert "PASS for OneControl only" in capsys.readouterr().out
