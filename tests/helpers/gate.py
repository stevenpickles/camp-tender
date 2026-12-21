"""Builders for gatekeeper tests."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any
from uuid import uuid4

from camp_tender.gatekeeper import Gatekeeper
from camp_tender.models import (
    AllowlistEntry,
    CommandAction,
    CommandDenied,
    CommandRequest,
    CommandTicket,
    DenyReason,
    DeviceClass,
    NodeDescriptor,
    NodeIdentity,
    SafetyClass,
)

from tests.helpers.fakes import FakeClock

ALL_ACTIONS = frozenset(CommandAction)


def identity(
    device_class: DeviceClass = DeviceClass.LATCHING_RELAY, **changes: int
) -> NodeIdentity:
    fields = {
        "product_id": 0x1234,
        "product_instance": 0,
        "device_type_raw": 0x1E,
        "function_name": 0x0042,
        "device_instance": 0,
        "function_instance": 1,
    }
    return NodeIdentity(device_class=device_class, **(fields | changes))


def entry(
    ident: NodeIdentity | None = None,
    *,
    name: str = "light.test",
    safety: SafetyClass = SafetyClass.LIGHTING,
    actions: Iterable[CommandAction] = ALL_ACTIONS,
    enabled: bool = True,
) -> AllowlistEntry:
    return AllowlistEntry(
        logical_device_id=name,
        safety_class=safety,
        identity=ident or identity(),
        actions=frozenset(actions),
        enabled=enabled,
    )


def request_for(
    gate: Gatekeeper,
    ticket: CommandTicket | None = None,
    *,
    name: str = "light.test",
    action: CommandAction = CommandAction.TURN_ON,
    **changes: Any,
) -> CommandRequest:
    """What an honest client would send, with ``changes`` on top."""
    ticket = ticket or gate.issue_ticket()
    fields: dict[str, Any] = {
        "request_id": uuid4(),
        "ticket": ticket.ticket,
        "boot_nonce": ticket.boot_nonce,
        "connection_epoch": ticket.connection_epoch,
        "inventory_epoch": ticket.inventory_epoch,
        "logical_device_id": name,
        "action": action,
        "brightness": 50 if action is CommandAction.SET_BRIGHTNESS else None,
    }
    return CommandRequest.model_validate(fields | changes)


class FakeInventory:
    """A bus population the test edits directly. The epoch moves only when told to."""

    def __init__(self, *nodes: NodeDescriptor) -> None:
        self.nodes = list(nodes)
        self.inventory_epoch = 7

    def find(self, wanted: NodeIdentity) -> tuple[NodeDescriptor, ...]:
        return tuple(node for node in self.nodes if node.identity == wanted)

    def at_address(self, address: int) -> tuple[NodeDescriptor, ...]:
        return tuple(node for node in self.nodes if node.address == address)


class Rig:
    """One gatekeeper, linked up, with an inventory and a hand-moved clock."""

    def __init__(
        self,
        entries: Sequence[AllowlistEntry] | None = None,
        nodes: Sequence[NodeDescriptor] | None = None,
        *,
        clock: FakeClock | None = None,
        link: bool = True,
        **options: Any,
    ) -> None:
        self.clock = clock or FakeClock()
        self.entries = [entry()] if entries is None else list(entries)
        if nodes is None:
            nodes = [self.node(0x40, item.identity) for item in self.entries]
        self.inventory = FakeInventory(*nodes)
        self.gate = Gatekeeper(
            allowlist=self.entries,
            inventory=self.inventory,
            clock=self.clock,
            **({"rate_limit": 5} | options),
        )
        if link:
            self.gate.link_up()

    def node(self, address: int, ident: NodeIdentity) -> NodeDescriptor:
        return NodeDescriptor(address=address, identity=ident, last_seen_monotonic=self.clock.now)

    def request(self, ticket: CommandTicket | None = None, **changes: Any) -> CommandRequest:
        return request_for(self.gate, ticket, **changes)

    def denied(self, request: CommandRequest) -> DenyReason:
        """Authorize, then redeem; return why it was refused. Fails if it was not refused."""
        try:
            command = self.gate.authorize(request)
            self.gate.redeem(command)
        except CommandDenied as denied:
            return denied.reason
        raise AssertionError(f"not denied: {request}")
