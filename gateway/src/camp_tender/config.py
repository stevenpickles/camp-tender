"""Settings and the command allowlist. Any problem here stops startup."""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Hashable, Mapping
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

from camp_tender.drivers.ids_can import TRANSMIT_BLOCKER
from camp_tender.gatekeeper import NEVER_WRITABLE_DEVICE_TYPES
from camp_tender.models import (
    WRITABLE_DEVICE_CLASSES,
    AllowlistEntry,
    CommandAction,
    DeviceClass,
    SafetyClass,
)
from camp_tender.protocol.ids_can_codec import DOCUMENTED_DEVICE_CLASSES

logger = logging.getLogger(__name__)

ENV_PREFIX = "CAMP_TENDER_"
MIN_TOKEN_LENGTH = 16
MIN_TOKEN_DISTINCT = 8
_PLACEHOLDERS = ("changeme", "change-me", "change_me", "placeholder", "replace", "example", "todo")
_SECRETS = ("api_token", "mqtt_password")

type Port = Annotated[int, Field(ge=1, le=65535)]


class ConfigError(ValueError):
    """A setting or allowlist problem. The message never contains a setting's value."""


def validate_token(token: str) -> str:
    """Refuse a token that is missing, guessable or left over from an example."""
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(f"the API token needs at least {MIN_TOKEN_LENGTH} characters")
    if not re.fullmatch(r"[\x21-\x7e]+", token):
        raise ValueError("the API token must be printable ASCII without spaces")
    lowered = token.lower()
    if any(word in lowered for word in _PLACEHOLDERS) or len(set(token)) < MIN_TOKEN_DISTINCT:
        raise ValueError("the API token looks like a placeholder")
    return token


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    api_token: SecretStr
    api_host: str = Field(default="127.0.0.1", min_length=1)
    api_port: Port = 8099

    mqtt_enabled: bool = False
    mqtt_host: str = Field(default="127.0.0.1", min_length=1)
    mqtt_port: Port = 1883
    mqtt_username: str | None = None
    mqtt_password: SecretStr | None = None
    # Lower case only, so no prefix can ever form a Victron W/ or R/ topic.
    mqtt_topic_prefix: str = Field(
        default="camp-tender", pattern=r"^[a-z0-9][a-z0-9_-]*(/[a-z0-9_-]+)*$"
    )

    # Readings that Home Assistant passes on, over the same broker and account.
    ha_readings_enabled: bool = False

    # What this coach does not have: field IDs, or their first parts, such as "tank.grey_2" or
    # "shore". Anything else that is missing is a fault, and the UI says so.
    not_fitted: tuple[str, ...] = ()

    can_enabled: bool = False
    can_interface: str = Field(default="can0", pattern=r"^[A-Za-z0-9_-]{1,15}$")
    can_listen_only: bool = True
    can_lock_path: Path = Path("/run/camp-tender/can0.lock")

    allowlist_path: Path | None = None

    # Where paired devices are kept. Its folder must be writable. Unset, pairing is off.
    devices_path: Path | None = None

    gx_enabled: bool = False
    gx_host: str | None = None
    gx_port: Port = 1883
    # TODO(M2): read it on the GX device under Settings, VRM online portal, VRM Portal ID.
    gx_portal_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @field_validator("not_fitted", mode="before")
    @classmethod
    def _split_names(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return tuple(name.strip() for name in value.split(",") if name.strip())

    @field_validator("api_token")
    @classmethod
    def _token_is_usable(cls, token: SecretStr) -> SecretStr:
        validate_token(token.get_secret_value())
        return token

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.can_listen_only:
            # TODO(M5): allow this only with an encoder verified against M3 captures and a fix
            # for the MCP2515 retry blocker in docs/ARCHITECTURE.md, ADR-4.
            raise ValueError(
                "CAN_LISTEN_ONLY=false is refused: no verified CAN encoder exists, and "
                + TRANSMIT_BLOCKER
            )
        if self.ha_readings_enabled and not self.mqtt_enabled:
            raise ValueError("HA_READINGS_ENABLED needs MQTT_ENABLED")
        if self.gx_enabled:
            if not self.gx_host or not self.gx_portal_id:
                raise ValueError("GX_ENABLED needs GX_HOST and GX_PORTAL_ID")
            if self.gx_portal_id.lower().startswith("todo"):
                raise ValueError("GX_PORTAL_ID is still a placeholder")
        return self

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        """Read ``CAMP_TENDER_*``. An empty variable counts as unset, as Compose passes them."""
        env = os.environ if env is None else env
        values: dict[str, str] = {}
        for name in cls.model_fields:
            value = env.get(ENV_PREFIX + name.upper(), "")
            if name in _SECRETS:
                value = _read_secret(env, name.upper(), value)
            if value:
                values[name] = value
        known = {ENV_PREFIX + name.upper() for name in cls.model_fields}
        known |= {f"{ENV_PREFIX}{name.upper()}_FILE" for name in _SECRETS}
        unknown = sorted(k for k in env if k.startswith(ENV_PREFIX) and k not in known)
        if unknown:
            logger.warning("ignoring unknown settings: %s", ", ".join(unknown))
        try:
            return cls.model_validate(values)
        except ValidationError as exc:
            # Rebuilt by hand and unchained: pydantic's own error object keeps the input values.
            problems = "; ".join(
                f"{ENV_PREFIX}{'_'.join(str(p) for p in e['loc']).upper()}: {e['msg']}"
                if e["loc"]
                else e["msg"]
                for e in exc.errors(include_input=False, include_url=False, include_context=False)
            )
            raise ConfigError(f"invalid settings: {problems}") from None


def _read_secret(env: Mapping[str, str], name: str, direct: str) -> str:
    variable = f"{ENV_PREFIX}{name}_FILE"
    path = env.get(variable, "")
    if not path:
        return direct
    if direct:
        raise ConfigError(f"set only one of {ENV_PREFIX}{name} and {variable}")
    try:
        secret = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"{variable} cannot be read") from None
    if not secret:
        raise ConfigError(f"{variable} is empty")
    return secret


class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys, which could hide the line a reviewer read."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        for index, key in enumerate(keys):
            if key in keys[:index]:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", node.start_mark
                )
        return super().construct_mapping(node, deep)


def load_allowlist(path: Path | None) -> tuple[AllowlistEntry, ...]:
    """Load every entry or raise. With no path configured, nothing is writable."""
    if path is None:
        return ()
    try:
        # Safe: _UniqueKeyLoader is a SafeLoader.
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)  # noqa: S506
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"allowlist {path} cannot be read: {exc}") from exc
    if not isinstance(document, dict) or set(document) != {"version", "entries"}:
        raise ConfigError(f"allowlist {path} must have exactly the keys version and entries")
    if type(document["version"]) is not int or document["version"] != 1:
        raise ConfigError(f"allowlist {path} must have version: 1")
    if not isinstance(document["entries"], list):
        raise ConfigError(f"allowlist {path}: entries must be a list")

    entries: list[AllowlistEntry] = []
    for index, raw in enumerate(document["entries"]):
        try:
            # Strict JSON mode: enums and lists load, but "yes" is not a boolean.
            entry = AllowlistEntry.model_validate_json(json.dumps(raw), strict=True)
            _check_entry(entry, entries)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"allowlist {path}, entry {index}: {exc}") from exc
        entries.append(entry)
    return tuple(entries)


def _check_entry(entry: AllowlistEntry, earlier: list[AllowlistEntry]) -> None:
    if entry.safety_class is not SafetyClass.LIGHTING:
        raise ValueError(f"safety class {entry.safety_class.value} is never writable")
    device_class = entry.identity.device_class
    if device_class not in WRITABLE_DEVICE_CLASSES:
        raise ValueError(f"device class {device_class.value} is never writable")
    # The gatekeeper and the inventory refuse these too. Startup fails closed as well, so that
    # a mislabelled motor or generator never sits in the file waiting.
    raw_type = entry.identity.device_type_raw
    if raw_type in NEVER_WRITABLE_DEVICE_TYPES:
        raise ValueError(f"device type {raw_type} is never writable")
    documented = DOCUMENTED_DEVICE_CLASSES.get(raw_type)
    if documented is not None and documented is not device_class:
        raise ValueError(f"device type {raw_type} is documented as {documented.value}")
    if not entry.actions:
        raise ValueError("actions must not be empty")
    if (
        CommandAction.SET_BRIGHTNESS in entry.actions
        and device_class is not DeviceClass.DIMMABLE_LIGHT
    ):
        raise ValueError("set_brightness needs a dimmable_light")
    for other in earlier:
        if other.logical_device_id == entry.logical_device_id or other.identity == entry.identity:
            raise ValueError(f"duplicates {other.logical_device_id}")
