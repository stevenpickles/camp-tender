"""Startup must stop on a bad token or allowlist, and must never print a secret."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from camp_tender.config import ConfigError, Settings, load_allowlist
from camp_tender.models import AllowlistEntry, DeviceClass, SafetyClass

REPO = Path(__file__).resolve().parents[2]
TOKEN = "k7Qm2vXz9LrT4wBn8sYc1dFg"
PASSWORD = "Zp3-mosquitto-Wq9"


def settings(**env: str) -> Settings:
    return Settings.from_env({"CAMP_TENDER_API_TOKEN": TOKEN} | env)


# --- settings ---


def test_safe_defaults() -> None:
    loaded = settings()
    assert loaded.api_host == "127.0.0.1"
    assert loaded.can_enabled is False
    assert loaded.can_listen_only is True
    assert loaded.mqtt_enabled is False
    assert loaded.gx_enabled is False
    assert loaded.allowlist_path is None


@pytest.mark.parametrize("off", ["false", "False", "0", "no", "off"])
@pytest.mark.parametrize("enabled", ["true", "false"])
def test_transmit_cannot_be_configured(off: str, enabled: str) -> None:
    with pytest.raises(ConfigError, match="CAN_LISTEN_ONLY=false is refused"):
        settings(CAMP_TENDER_CAN_LISTEN_ONLY=off, CAMP_TENDER_CAN_ENABLED=enabled)


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "   ",
        "short",
        "changeme",
        "changeme-changeme-changeme",
        "CHANGE_ME_CHANGE_ME_CHANGE_ME",
        "replace-with-a-real-token-please",
        "your-placeholder-token-1234567",
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    ],
)
def test_missing_or_placeholder_token_is_refused(token: str | None) -> None:
    env = {} if token is None else {"CAMP_TENDER_API_TOKEN": token}
    with pytest.raises(ValueError) as caught:  # noqa: PT011 - ConfigError is a ValueError
        Settings.from_env(env)
    if token and len(token) > 8:
        assert token not in str(caught.value)


def test_secrets_never_appear_in_text() -> None:
    loaded = settings(CAMP_TENDER_MQTT_PASSWORD=PASSWORD)
    for text in (repr(loaded), str(loaded), str(loaded.model_dump()), loaded.model_dump_json()):
        assert TOKEN not in text
        assert PASSWORD not in text


def test_a_bad_setting_does_not_leak_the_secrets_beside_it() -> None:
    with pytest.raises(ConfigError) as caught:
        settings(CAMP_TENDER_API_PORT="99999", CAMP_TENDER_MQTT_PASSWORD=PASSWORD)
    said = ""
    error: BaseException | None = caught.value
    while error is not None:
        said += repr(error) + str(error)
        error = error.__cause__
    assert TOKEN not in said
    assert PASSWORD not in said


def test_token_from_a_file(tmp_path: Path) -> None:
    secret = tmp_path / "token"
    secret.write_text(TOKEN + "\n")
    loaded = Settings.from_env({"CAMP_TENDER_API_TOKEN_FILE": str(secret)})
    assert loaded.api_token.get_secret_value() == TOKEN


@pytest.mark.parametrize("content", ["", "\n", "changeme\n", None])
def test_bad_token_file_is_refused(tmp_path: Path, content: str | None) -> None:
    secret = tmp_path / "token"
    if content is not None:
        secret.write_text(content)
    with pytest.raises(ConfigError):
        Settings.from_env({"CAMP_TENDER_API_TOKEN_FILE": str(secret)})


@pytest.mark.parametrize("prefix", ["#", "a/+/b", "W/abc", "homeassistant/#", "a b"])
def test_topic_prefix_cannot_be_a_wildcard_or_victron_write(prefix: str) -> None:
    with pytest.raises(ConfigError):
        settings(CAMP_TENDER_MQTT_TOPIC_PREFIX=prefix)


# --- allowlist ---


def raw_entry(**changes: Any) -> dict[str, Any]:
    identity = {
        "product_id": 1,
        "product_instance": 0,
        "device_type_raw": 30,
        "device_class": "latching_relay",
        "function_name": 2,
        "device_instance": 0,
        "function_instance": 0,
    }
    identity |= changes.pop("identity", {})
    base: dict[str, Any] = {
        "logical_device_id": "light.test",
        "safety_class": "B",
        "identity": identity,
        "actions": ["turn_on", "turn_off"],
        "enabled": True,
    }
    return base | changes


def load(tmp_path: Path, document: Any) -> tuple[AllowlistEntry, ...]:
    path = tmp_path / "allowlist.yaml"
    path.write_text(document if isinstance(document, str) else yaml.safe_dump(document))
    return load_allowlist(path)


def entries(*raw: dict[str, Any]) -> dict[str, Any]:
    return {"version": 1, "entries": list(raw)}


def test_no_path_means_deny_all() -> None:
    assert load_allowlist(None) == ()


def test_a_valid_entry_loads(tmp_path: Path) -> None:
    (loaded,) = load(tmp_path, entries(raw_entry()))
    assert loaded.safety_class is SafetyClass.LIGHTING
    assert loaded.enabled is True


def test_enabled_defaults_to_false(tmp_path: Path) -> None:
    raw = raw_entry()
    del raw["enabled"]
    (loaded,) = load(tmp_path, entries(raw))
    assert loaded.enabled is False


def test_every_class_but_lighting_is_rejected(tmp_path: Path) -> None:
    """Disabled entries too: a Class D line must not sit there waiting for one word to change."""
    writable = {("B", "latching_relay"), ("B", "dimmable_light")}
    for safety in SafetyClass:
        for device in DeviceClass:
            for enabled in (True, False):
                raw = raw_entry(
                    safety_class=safety.value,
                    identity={"device_class": device.value},
                    enabled=enabled,
                )
                if (safety.value, device.value) in writable:
                    assert load(tmp_path, entries(raw))
                else:
                    with pytest.raises(ConfigError):
                        load(tmp_path, entries(raw))


@pytest.mark.parametrize(
    "document",
    [
        "",
        "[]",
        "{version: 1}",
        "{entries: []}",
        "{version: 2, entries: []}",
        "{version: '1', entries: []}",
        "{version: true, entries: []}",
        "{version: 1, entries: []}\n---\n{version: 1, entries: []}",
        "{version: 1, entries: null}",
        "{version: 1, entries: {}}",
        "{version: 1, entries: [], extra: 1}",
        "{version: 1, entries: [], entries: []}",
        "{version: 1, entries: [null]}",
        "{version: 1, entries: [!!python/object/apply:os.getcwd []]}",
        "not: [closed",
    ],
)
def test_malformed_documents_are_rejected(tmp_path: Path, document: str) -> None:
    with pytest.raises(ConfigError):
        load(tmp_path, document)


@pytest.mark.parametrize(
    "change",
    [
        {"enable": True},
        {"address": 0x40},
        {"enabled": "yes"},
        {"actions": ["raw"]},
        {"actions": []},
        {"actions": ["set_brightness"]},
        {"logical_device_id": ""},
        {"identity": {"product_id": 0x10000}},
        {"identity": {"product_id": None}},
        {"identity": {"product_instance": None}},
        {"identity": {"product_instance": 0x100}},
        {"identity": {"address": 0x40}},
    ],
    ids=str,
)
def test_one_bad_entry_rejects_the_whole_file(tmp_path: Path, change: dict[str, Any]) -> None:
    good = raw_entry(logical_device_id="light.good", identity={"function_name": 9})
    assert load(tmp_path, entries(good))
    with pytest.raises(ConfigError):
        load(tmp_path, entries(good, raw_entry(**change)))


@pytest.mark.parametrize("raw_type", [10, 24, 33, 40])
@pytest.mark.parametrize("device_class", ["latching_relay", "dimmable_light"])
@pytest.mark.parametrize("enabled", [True, False])
def test_a_light_label_on_a_never_writable_or_documented_type_is_rejected(
    tmp_path: Path, raw_type: int, device_class: str, enabled: bool
) -> None:
    """33 is a slide or awning motor, 24 a generator, 40 a leveler and 10 a tank sensor."""
    raw = raw_entry(
        identity={"device_type_raw": raw_type, "device_class": device_class}, enabled=enabled
    )
    with pytest.raises(ConfigError, match=f"device type {raw_type}"):
        load(tmp_path, entries(raw))


def test_duplicate_names_and_duplicate_hardware_are_rejected(tmp_path: Path) -> None:
    same_name = raw_entry(identity={"function_name": 9})
    same_node = raw_entry(logical_device_id="light.other")
    for second in (same_name, same_node):
        with pytest.raises(ConfigError):
            load(tmp_path, entries(raw_entry(), second))


def test_missing_file_is_an_error_not_an_empty_list(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_allowlist(tmp_path / "absent.yaml")


def test_shipped_example_allows_nothing() -> None:
    assert load_allowlist(REPO / "configs" / "g3250" / "allowlist.example.yaml") == ()
