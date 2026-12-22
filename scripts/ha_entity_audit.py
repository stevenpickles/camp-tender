"""Fail if Home Assistant has an enabled entity that can write to the coach.

Reads the registry files Home Assistant keeps in <config>/.storage. On the Pi:

    sudo python3 scripts/ha_entity_audit.py --only ha_onecontrol    (until M4)
    sudo python3 scripts/ha_entity_audit.py                         (both integrations)

Entities are classified by integration, domain and the unique_id suffix set in the
integrations' source (ha-onecontrol v1.0.62, My-Hughes-Power-Watchdog v0.14.0),
never by entity ID or display name, which anyone can change. Whatever is not known
to be read-only counts as writable.

Files, not the REST API: REST leaves out disabled entities, unique IDs and the
"Enable newly added entities" setting, so it cannot prove the lockdown.

A pass covers those two integrations only. Enabled entities of any other integration
that might control something are listed for a person to review, and do not change the
exit status. YAML entities without a unique_id are not in the registry at all.

Exit status: 0 locked down, 1 problems found, 2 could not audit (not a pass).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ONECONTROL = "ha_onecontrol"
WATCHDOG = "hughes_power_watchdog"
NAMES = {ONECONTROL: "OneControl", WATCHDOG: "Hughes Power Watchdog"}
# A fork, or an older release under another domain, must not slip past the exact names.
LOOKALIKE = re.compile(r"onecontrol|lippert|hughes|watchdog", re.IGNORECASE)

READ_ONLY_DOMAINS = frozenset({"sensor", "binary_sensor"})
# For other integrations: anything outside these is listed for review.
PASSIVE_DOMAINS = READ_ONLY_DOMAINS | {"event", "person", "sun", "weather", "zone"}

# (domain, unique_id after "<config entry id>_"). These two only set attributes on
# the integration's coordinator; nothing is sent to the device.
WATCHDOG_ALLOWED = frozenset({("select", "report_mode"), ("number", "report_interval")})
WATCHDOG_WRITES = {
    ("switch", "relay"): "Power Relay: cuts or restores all shore power",
    ("switch", "neutral_detection_control"): "Neutral Detection Control: disables protection",
    ("switch", "monitoring"): "Monitoring: drops the BLE link, so readings stop",
    ("button", "trip_restart"): "Restart After Trip: re-energizes after a trip",
    ("button", "error_delete"): "Clear Error History: erases fault records",
    ("button", "energy_reset"): "Reset Energy Counter: cannot be undone",
    ("todo", "error_log"): "Error Log: ticking or deleting an item erases it on the device",
    ("light", "backlight"): "Backlight: writes to the device",
}

# (domain, unique_id after "<12 hex digit MAC>_").
ONECONTROL_WRITES = (
    ("cover", r"cover_", "Class D: moves an awning or slide"),
    ("switch", r"gen_switch_", "Class D: starts and stops the generator"),
    ("button", r"clear_lockout$", "Class D: clears the in-motion safety lockout"),
    ("button", r"refresh_metadata$", "Refresh Metadata: sends a request to the gateway"),
    ("switch", r"switch_", "relay: pump, water heater, tank heater or light"),
    ("climate", r"climate_", "Class C: HVAC mode, fan and setpoint"),
    ("light", r"(light|rgb)_", "Class B: light brightness, color and effects"),
)
# Only an ID built from the device's function follows the device. The older form
# holds a bus address, which can belong to something else after a renumbering.
STABLE_LIGHT_ID = re.compile(r"[0-9a-f]{12}_(light|rgb)_fn[0-9a-f]{4}_[0-9a-f]{2}")

COVER_OPTIONS = {
    "enable_timed_cover_control": "timed open/close",
    "enable_hold_cover_control": "hold-to-run",
    "enable_cover_control": "cover control (1.0.61 and earlier)",
}


class CannotAudit(Exception):
    """The registry could not be read or understood."""


@dataclass(frozen=True)
class Audit:
    problems: tuple[str, ...]
    notes: tuple[str, ...]
    not_checked: tuple[str, ...] = ()


def load_registry(path: Path, key: str, items: str) -> list[dict[str, Any]]:
    """Return one list from a Home Assistant storage file, or raise CannotAudit."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CannotAudit(f"cannot read {path}: {error}") from error
    if not isinstance(document, dict) or document.get("key") != key:
        raise CannotAudit(f"{path} is not a {key} file")
    if document.get("version") != 1:
        raise CannotAudit(f"{path} has version {document.get('version')}; this script knows 1")
    data = document.get("data")
    entries = data.get(items) if isinstance(data, dict) else None
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise CannotAudit(f"{path} has no usable {items} list")
    return entries


def _field(entity: Mapping[str, Any], name: str) -> str:
    value = entity.get(name)
    if not isinstance(value, str) or not value:
        raise CannotAudit(f"registry entity {entity.get('entity_id')!r} has no {name}")
    return value


def write_reason(entity: Mapping[str, Any]) -> str | None:
    """Say what an entity can write, or None if it is known to be read-only."""
    platform = _field(entity, "platform")
    domain = _field(entity, "entity_id").partition(".")[0]
    # Home Assistant allows any type here; the sources above always use strings.
    unique_id = str(entity.get("unique_id", ""))

    if domain in READ_ONLY_DOMAINS:
        return None
    if platform == WATCHDOG:
        key = (domain, unique_id.removeprefix(f"{entity.get('config_entry_id')}_"))
        if key in WATCHDOG_ALLOWED:
            return None
        if key in WATCHDOG_WRITES:
            return WATCHDOG_WRITES[key]
    elif platform == ONECONTROL:
        suffix = re.sub(r"^[0-9a-f]{12}_", "", unique_id)
        for known_domain, pattern, reason in ONECONTROL_WRITES:
            if domain == known_domain and re.match(pattern, suffix):
                return reason
    return f"unknown writable {domain} entity: not in the source this script was written for"


# RegistryEntryDisabler in homeassistant/helpers/entity_registry.py. Only these keep an entity
# disabled. Home Assistant re-derives "config_entry" and "device" when the integration or device
# is enabled again, so the entity comes back with it. Any other value counts as enabled.
STAYS_DISABLED = frozenset({"user", "integration", "hass"})
INHERITED = {"config_entry": "integration", "device": "device"}


def _stays_disabled(entity: Mapping[str, Any]) -> bool:
    """Disabled in its own right, not only because its device or integration is."""
    disabled_by = entity.get("disabled_by")
    return isinstance(disabled_by, str) and disabled_by in STAYS_DISABLED


def _inherited_from(entity: Mapping[str, Any]) -> str | None:
    """ "device" or "integration" if the entity is disabled only through that, else None."""
    disabled_by = entity.get("disabled_by")
    return INHERITED.get(disabled_by) if isinstance(disabled_by, str) else None


def _is_ours(name: object) -> bool:
    return isinstance(name, str) and LOOKALIKE.search(name) is not None


def audit(
    entities: Sequence[Mapping[str, Any]],
    config_entries: Sequence[Mapping[str, Any]],
    *,
    required: Sequence[str] = (ONECONTROL, WATCHDOG),
    allowed_lights: frozenset[str] = frozenset(),
) -> Audit:
    problems: list[str] = []
    notes: list[str] = []
    ours = [entity for entity in entities if _is_ours(entity.get("platform"))]
    entries = [entry for entry in config_entries if _is_ours(entry.get("domain"))]

    for platform in required:
        count = sum(entity["platform"] == platform for entity in ours)
        configured = any(entry["domain"] == platform for entry in entries)
        if not configured or not count:
            problems.append(
                f"{NAMES[platform]}: nothing to audit (configured: {configured}, entities: "
                f"{count}). An empty result is not a pass"
            )
        notes.append(f"{NAMES[platform]}: {count} entities checked")

    for name in sorted({str(entity["platform"]) for entity in ours} - NAMES.keys()):
        problems.append(f"integration {name!r} looks related but is not one this script knows")

    for entry in entries:
        label = NAMES.get(entry["domain"], entry["domain"])
        if entry.get("disabled_by") is not None:
            problems.append(
                f"{label}: the integration is disabled, so its entities cannot be audited."
                " Delete it if it is not in use. Otherwise enable it, which also enables every"
                " entity not disabled in its own right, then audit again"
            )
        if entry.get("pref_disable_new_entities") is not True:
            problems.append(f"{label}: turn OFF 'Enable newly added entities' in System options")
        options = entry.get("options")
        if not isinstance(options, dict):
            raise CannotAudit(f"{label}: its config entry has no options")
        if entry["domain"] == ONECONTROL:
            problems.extend(
                f"{label}: turn off {name} under Configure"
                for option, name in COVER_OPTIONS.items()
                if options.get(option)
            )

    unused = set(allowed_lights)
    for entity in ours:
        # A hidden entity can still be called, so only disabling one counts.
        if _stays_disabled(entity):
            continue
        reason = write_reason(entity)
        if reason is None:
            continue
        entity_id, unique_id = entity["entity_id"], str(entity.get("unique_id"))
        if (
            unique_id in allowed_lights
            and entity["platform"] == ONECONTROL
            and entity_id.startswith("light.")
            and STABLE_LIGHT_ID.fullmatch(unique_id)
        ):
            unused.discard(unique_id)
            notes.append(f"allowed on request: {entity_id} [{unique_id}]")
            continue
        parent = _inherited_from(entity)
        if parent is not None:
            problems.append(
                f"disabled only through its {parent}, and live again when that is enabled:"
                f" {entity_id} [{unique_id}] {reason}. Home Assistant greys out the entity's own"
                f" switch until then: enable the {parent}, then disable the entity straight away"
            )
            continue
        disabled_by = entity.get("disabled_by")
        unknown = "" if disabled_by is None else f" (disabled_by {disabled_by!r} is not known)"
        problems.append(f"enabled{unknown}: {entity_id} [{unique_id}] {reason}")
    problems.extend(
        f"--allow-light {unique_id} matches no enabled OneControl light with a stable ID"
        for unique_id in sorted(unused)
    )
    not_checked = sorted(
        f"{entity.get('entity_id')} [{entity.get('platform')}]{_parent_note(entity)}"
        for entity in entities
        if not _is_ours(entity.get("platform"))
        and not _stays_disabled(entity)
        and str(entity.get("entity_id")).partition(".")[0] not in PASSIVE_DOMAINS
    )
    return Audit(tuple(problems), tuple(notes), tuple(not_checked))


def _parent_note(entity: Mapping[str, Any]) -> str:
    parent = _inherited_from(entity)
    return "" if parent is None else f" (disabled only through its {parent})"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--storage",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "data/homeassistant/.storage",
        help="Home Assistant's .storage directory (default: %(default)s)",
    )
    parser.add_argument(
        "--only",
        choices=sorted(NAMES),
        help="require just this integration, while the other is not installed yet",
    )
    parser.add_argument(
        "--allow-light",
        action="append",
        default=[],
        metavar="UNIQUE_ID",
        help="accept one enabled Class B OneControl light, by exact unique_id (repeatable)",
    )
    parser.add_argument(
        "--list", action="store_true", help="also list every entity, to fill in TODO(M2) IDs"
    )
    args = parser.parse_args(argv)
    required = (args.only,) if args.only else (ONECONTROL, WATCHDOG)

    try:
        entities = load_registry(
            args.storage / "core.entity_registry", "core.entity_registry", "entities"
        )
        entries = load_registry(
            args.storage / "core.config_entries", "core.config_entries", "entries"
        )
        result = audit(
            entities,
            entries,
            required=required,
            allowed_lights=frozenset(args.allow_light),
        )
    except CannotAudit as error:
        print(f"CANNOT AUDIT: {error}", file=sys.stderr)
        return 2

    if args.list:
        for entity in sorted(entities, key=lambda item: str(item.get("entity_id"))):
            if _is_ours(entity.get("platform")):
                state = "disabled" if _stays_disabled(entity) else "ENABLED"
                line = f"{state:8} {entity['entity_id']}  [{entity.get('unique_id')}]"
                print(line + _parent_note(entity))
    for note in result.notes:
        print(f"note: {note}")
    print("note: Home Assistant saves changes up to 3 minutes late; wait, or restart it first")
    print(
        "NOT CHECKED: actions. The registry does not list them. In Developer tools > Actions,"
        " check that ha_onecontrol.hold_cover is not offered"
    )
    if result.not_checked:
        print(
            "NOT CHECKED, review by hand: enabled entities of other integrations, or ones that"
            " come back with their device or integration"
        )
        for line in result.not_checked:
            print(f"  {line}")
    for problem in result.problems:
        print(f"PROBLEM: {problem}")
    if result.problems:
        print(f"FAIL: {len(result.problems)} problem(s)")
        return 1
    covered = " and ".join(NAMES[platform] for platform in required)
    print(f"PASS for {covered} only. Entities to review by hand: {len(result.not_checked)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
