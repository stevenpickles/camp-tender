"""Shared records: state (ADR-7), inventory and command envelopes (ADR-4).

Every monotonic timestamp here belongs to this process. Never compare one with a
timestamp from another host, and never send one to a client as a time.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

type StateValue = bool | int | float | str
"""A present reading. Absence is ``None`` plus a non-valid quality, never ``0``."""


class SafetyClass(StrEnum):
    READ_ONLY = "A"
    LIGHTING = "B"
    RESTRICTED = "C"
    PROHIBITED = "D"


class DeviceClass(StrEnum):
    """What a node drives. Anything not recognized is UNKNOWN and never writable."""

    LATCHING_RELAY = "latching_relay"
    DIMMABLE_LIGHT = "dimmable_light"
    MOMENTARY_RELAY = "momentary_relay"
    MOMENTARY_H_BRIDGE = "momentary_h_bridge"
    LEVELER = "leveler"
    GENERATOR = "generator"
    HVAC = "hvac"
    TANK_SENSOR = "tank_sensor"
    POWER_MONITOR = "power_monitor"
    UNKNOWN = "unknown"


WRITABLE_DEVICE_CLASSES = frozenset({DeviceClass.LATCHING_RELAY, DeviceClass.DIMMABLE_LIGHT})


class Quality(StrEnum):
    VALID = "valid"
    STALE = "stale"
    UNAVAILABLE = "unavailable"
    CONFLICT = "conflict"


class Source(StrEnum):
    IDS_CAN = "ids_can"
    BLE = "ble"
    WATCHDOG = "watchdog"
    INVERTER = "inverter"
    SHUNT = "shunt"
    BMS = "bms"
    MPPT = "mppt"
    GX = "gx"
    GENERATOR_STATUS = "generator_status"
    RESTORED = "restored"


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Candidate(Frozen):
    """What one source says, while two valid sources disagree."""

    source: Source
    value: StateValue


class StateRecord(Frozen):
    """One field of one logical device, as clients see it."""

    logical_device_id: str
    hardware_id: str | None = None
    value: StateValue | None = None
    source: Source
    quality: Quality
    boot_id: str
    connection_epoch: int = Field(ge=0)
    inventory_epoch: int = Field(ge=0)
    seq: int = Field(ge=0)
    state_revision: int = Field(ge=0)
    last_rx_monotonic: float | None = None
    last_valid_sample_monotonic: float | None = None
    last_change_monotonic: float | None = None
    pending_command_id: UUID | None = None
    requested_value: StateValue | None = None
    reported: bool = False
    """Some source has sent this field since the gateway started, even if only as missing.
    If none has, it may not exist on this coach at all."""
    vouched: bool = False
    """The value's age is not known, only that its source called it current."""
    candidates: tuple[Candidate, ...] = ()
    """Both readings, primary first. Only a conflict has any."""

    @model_validator(mode="after")
    def _absent_is_not_valid(self) -> Self:
        if self.quality is Quality.VALID and self.value is None:
            raise ValueError("a valid record needs a value")
        if self.quality is Quality.UNAVAILABLE and self.value is not None:
            raise ValueError("an unavailable record must not carry a value")
        if (self.quality is Quality.CONFLICT) != (len(self.candidates) == 2):
            raise ValueError("a conflict, and nothing else, names its two readings")
        return self


class NodeIdentity(Frozen):
    """Everything that must still match when a frame is sent. An address is not identity."""

    product_id: int = Field(ge=0, le=0xFFFF)
    product_instance: int = Field(ge=0, le=0xFF)
    device_type_raw: int = Field(ge=0, le=0xFF)
    device_class: DeviceClass
    function_name: int = Field(ge=0, le=0xFFFF)
    device_instance: int = Field(ge=0, le=0x0F)
    function_instance: int = Field(ge=0, le=0x0F)


class NodeDescriptor(Frozen):
    """A node as last announced on the bus."""

    address: int = Field(ge=0, le=0xFF)
    identity: NodeIdentity
    last_seen_monotonic: float


class CommandAction(StrEnum):
    """The complete vocabulary. There is no raw, diagnostic or PID action."""

    TURN_ON = "turn_on"
    TURN_OFF = "turn_off"
    SET_BRIGHTNESS = "set_brightness"


class AllowlistEntry(Frozen):
    """One write target. Class B only: the loader rejects anything else."""

    logical_device_id: str = Field(min_length=1)
    safety_class: SafetyClass
    identity: NodeIdentity
    actions: frozenset[CommandAction]
    enabled: bool = False


class CommandTicket(Frozen):
    """Issued by the gateway and valid for 2 s of the gateway's own monotonic clock.

    The Pi has no RTC and client clocks cannot be trusted, so a client proves a
    command is fresh by returning a recent single-use ticket, not a timestamp.
    """

    ticket: str
    boot_nonce: str
    connection_epoch: int
    inventory_epoch: int
    expires_in_ms: int


class CommandRequest(Frozen):
    """Body of ``POST /api/v1/commands``. Epochs come from the client's latest snapshot."""

    request_id: UUID
    ticket: str = Field(min_length=1, max_length=128)
    boot_nonce: str = Field(min_length=1, max_length=128)
    connection_epoch: int = Field(ge=0)
    inventory_epoch: int = Field(ge=0)
    logical_device_id: str = Field(min_length=1, max_length=128)
    action: CommandAction
    brightness: Annotated[int, Field(ge=1, le=100)] | None = None

    @model_validator(mode="after")
    def _brightness_matches_action(self) -> Self:
        if (self.action is CommandAction.SET_BRIGHTNESS) != (self.brightness is not None):
            raise ValueError("brightness is required for set_brightness and only for it")
        return self


class DenyReason(StrEnum):
    INHIBITED = "inhibited"
    BAD_NONCE = "bad_nonce"
    BAD_TICKET = "bad_ticket"
    EXPIRED = "expired"
    DUPLICATE_REQUEST = "duplicate_request"
    RATE_LIMITED = "rate_limited"
    STALE_CONNECTION_EPOCH = "stale_connection_epoch"
    STALE_INVENTORY_EPOCH = "stale_inventory_epoch"
    NOT_ALLOWLISTED = "not_allowlisted"
    ACTION_NOT_ALLOWED = "action_not_allowed"
    CLASS_NOT_WRITABLE = "class_not_writable"
    NODE_MISSING = "node_missing"
    NODE_STALE = "node_stale"
    NODE_AMBIGUOUS = "node_ambiguous"
    IDENTITY_MISMATCH = "identity_mismatch"
    NOT_AUTHORIZED = "not_authorized"


class CommandDenied(Exception):
    def __init__(self, reason: DenyReason, detail: str = "") -> None:
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)
        self.reason = reason
        self.detail = detail
