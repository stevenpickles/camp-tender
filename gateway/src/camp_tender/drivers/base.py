"""Transport interfaces.

``TelemetryDriver`` has no way to write. ``CommandDriver`` accepts only an
``AuthorizedCommand``, which only the gatekeeper can mint, and must redeem it
through ``Gatekeeper.redeem`` immediately before each frame. Neither interface
exposes a raw send.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, ConfigDict

from camp_tender.models import Source, StateValue

if TYPE_CHECKING:
    from camp_tender.gatekeeper import AuthorizedCommand


class Sample(BaseModel):
    """One reading from a transport. ``value=None`` means explicitly unavailable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    logical_device_id: str
    hardware_id: str | None = None
    value: StateValue | None
    source: Source
    rx_monotonic: float
    period_s: float = 1.0
    vouched: bool = False
    """The transport says the value is current, but not when it was measured."""


type SampleSink = Callable[[Sample], None]
type LinkSink = Callable[[Source, bool], None]
"""Called with True when a transport connects and False the moment it is lost."""


class TelemetryDriver(Protocol):
    source: Source

    async def run(self) -> None:
        """Run until cancelled, reconnecting as needed. Must not replay anything."""

    @property
    def connected(self) -> bool: ...


class CommandDriver(Protocol):
    async def execute(self, command: AuthorizedCommand) -> None:
        """Redeem and transmit once. Raises rather than queueing or retrying."""

    @property
    def can_transmit(self) -> bool: ...
