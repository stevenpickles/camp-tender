"""The only path from software to equipment (ADR-4). Default deny.

A command passes three steps, and the authority to write shrinks at each one:

1. ``issue_ticket``: a random, single-use ticket. Its 2 s lifetime starts here and
   covers everything that follows, up to the final check before the frame is sent.
2. ``authorize``: consumes the ticket, and the request ID once the request is within
   the rate limit, then checks the allowlist entry against the live inventory.
3. ``redeem``: runs immediately before each frame, reads the live inventory again,
   and returns the node to use. The driver must take the address from that return
   value. On IDS-CAN a relay ON and a motor FORWARD are the same frame, and addresses
   move across power cycles, so an address remembered from step 2 may by now belong
   to a slide.

``AuthorizedCommand`` guards against mistakes, not against hostile code. Python has no
private memory: code running in this process could reach into the gatekeeper or open
its own CAN socket. What the design does give is that no command can be made, copied,
stored or replayed by accident, because ``redeem`` looks the object up by identity in
the gatekeeper's own table and removes it.

Concurrency: every public method that touches state holds one re-entrant lock while it
does so, and none of them awaits, so each is atomic for both threads and tasks. The
gatekeeper calls into the inventory while holding its lock; an inventory must never call
back. A fault raised by another thread after ``redeem`` has returned cannot stop that one
frame.

Time comes only from the injected monotonic clock. If it ever steps backwards the age
of every ticket is unknown, so everything outstanding is voided and a fault is latched.
"""

from __future__ import annotations

import logging
import math
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import NoReturn, Protocol, final
from uuid import UUID

from camp_tender.models import (
    WRITABLE_DEVICE_CLASSES,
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

log = logging.getLogger(__name__)

MAX_TTL_S = 2.0
"""Hard ceiling. Configuration may shorten the lifetime of a ticket, never extend it."""

MAX_OUTSTANDING_TICKETS = 32
MAX_REQUEST_IDS = 100_000
"""Request IDs are never forgotten. When this many are held, new commands are refused."""

NEVER_WRITABLE_DEVICE_TYPES = frozenset({24, 33, 40})
"""Raw DEVICE_TYPE numbers refused whatever class an entry or a type map claims.

33 MOMENTARY_H_BRIDGE_TYPE_2 (slides, awnings): esphome-onecontrol IDS-CAN.md, "Motors".
24 GENERATOR_GENIE and 40 LEVELER_TYPE_4: discover.yaml in the same repository, at
commit b3dc0b14231d99ba119b275ffcac3d770db00e74.
This is a backstop and not a complete list of dangerous types.
# VERIFY_FROM_M3_CAPTURE
"""

NON_UNICAST_ADDRESSES = frozenset({0x00, 0xFF})
"""Never used as a target. This is a precaution, not a documented IDS-CAN fact.

The target field is 8 bits wide (IDS-CAN.md, "Frame layout"). That document says the
layout borrows from J1939, where 0xFF addresses every node, and that nodes have an INVALID
client address, but it gives no value for either. 0x00 and 0xFF are the usual choices, and
a command to every node would reach the motors too, so both are refused.
# VERIFY_FROM_M3_CAPTURE
TODO(M3): check whether a real node ever announces from 0x00 or 0xFF, and which target
address, if any, several nodes answer. Then keep only what the capture supports.
"""


class InventoryView(Protocol):
    """Read access to the nodes on the bus. Implementations must be thread-safe."""

    @property
    def inventory_epoch(self) -> int:
        """Changes whenever any address or identity appears, changes or disappears."""

    def find(self, identity: NodeIdentity) -> tuple[NodeDescriptor, ...]:
        """Every node announcing exactly this identity."""

    def at_address(self, address: int) -> tuple[NodeDescriptor, ...]:
        """Every identity recently announced at this address. More than one is a conflict."""


_MINT_KEY = object()


@final
class AuthorizedCommand:
    """Permission to send one frame, once. Only ``Gatekeeper.authorize`` can make one.

    ``address`` is where the node was when the command was authorized. It is for logs
    only: the address to transmit to is the one ``Gatekeeper.redeem`` returns.
    """

    __slots__ = ("action", "address", "brightness", "entry", "request_id")

    request_id: UUID
    entry: AllowlistEntry
    address: int
    action: CommandAction
    brightness: int | None

    def __init__(
        self,
        mint_key: object,
        *,
        request_id: UUID,
        entry: AllowlistEntry,
        address: int,
        action: CommandAction,
        brightness: int | None,
    ) -> None:
        if mint_key is not _MINT_KEY:
            raise TypeError("only Gatekeeper.authorize can create an AuthorizedCommand")
        object.__setattr__(self, "request_id", request_id)
        object.__setattr__(self, "entry", entry)
        object.__setattr__(self, "address", address)
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "brightness", brightness)

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError("AuthorizedCommand is immutable")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError("AuthorizedCommand is immutable")

    def __copy__(self) -> NoReturn:
        raise TypeError("AuthorizedCommand cannot be copied")

    def __deepcopy__(self, memo: object) -> NoReturn:
        raise TypeError("AuthorizedCommand cannot be copied")

    def __reduce_ex__(self, protocol: object) -> NoReturn:
        raise TypeError("AuthorizedCommand cannot be pickled")

    def __repr__(self) -> str:
        return (
            f"<AuthorizedCommand {self.request_id} "
            f"{self.entry.logical_device_id} {self.action.value}>"
        )


@dataclass(frozen=True, slots=True)
class _Ticket:
    issued_at: float
    connection_epoch: int
    inventory_epoch: int


@dataclass(frozen=True, slots=True)
class _Grant:
    """The gatekeeper's own record of a command. Holding ``command`` keeps its id unique."""

    command: AuthorizedCommand
    request_id: UUID
    entry: AllowlistEntry
    address: int
    action: CommandAction
    brightness: int | None
    ticket: _Ticket

    def matches(self, command: AuthorizedCommand) -> bool:
        return (
            command is self.command
            and command.request_id == self.request_id
            and command.entry == self.entry
            and command.address == self.address
            and command.action == self.action
            and command.brightness == self.brightness
        )


def evaluate_target(
    entry: AllowlistEntry,
    action: CommandAction,
    candidates: Sequence[NodeDescriptor],
    at_address: Sequence[NodeDescriptor],
    *,
    now: float,
    max_age_s: float,
) -> NodeDescriptor:
    """Return the one node this command may go to, or raise ``CommandDenied``.

    ``candidates`` are the nodes announcing the entry's identity. ``at_address`` is
    everything announced at the candidate's address, or at the last known address when
    there is no candidate.
    """
    if not entry.enabled:
        raise CommandDenied(DenyReason.NOT_ALLOWLISTED, "entry is disabled")
    if entry.safety_class is not SafetyClass.LIGHTING:
        # Class C stays here until its interlocks exist; Class D stays here forever.
        raise CommandDenied(
            DenyReason.CLASS_NOT_WRITABLE, f"safety class {entry.safety_class.value}"
        )
    if entry.identity.device_class not in WRITABLE_DEVICE_CLASSES:
        raise CommandDenied(DenyReason.CLASS_NOT_WRITABLE, entry.identity.device_class.value)
    if entry.identity.device_type_raw in NEVER_WRITABLE_DEVICE_TYPES:
        raise CommandDenied(
            DenyReason.CLASS_NOT_WRITABLE,
            f"device type {entry.identity.device_type_raw} contradicts "
            f"{entry.identity.device_class.value}",
        )
    if action not in entry.actions:
        raise CommandDenied(DenyReason.ACTION_NOT_ALLOWED, action.value)
    if (
        action is CommandAction.SET_BRIGHTNESS
        and entry.identity.device_class is not DeviceClass.DIMMABLE_LIGHT
    ):
        raise CommandDenied(DenyReason.ACTION_NOT_ALLOWED, "not a dimmable light")

    if any(node.identity != entry.identity for node in candidates):
        raise CommandDenied(DenyReason.IDENTITY_MISMATCH, "inventory returned another node")
    if len(candidates) > 1:
        raise CommandDenied(DenyReason.NODE_AMBIGUOUS, "identity seen at several addresses")
    if len(at_address) > 1:
        raise CommandDenied(DenyReason.NODE_AMBIGUOUS, "several nodes claim the address")
    if not candidates:
        if at_address:
            raise CommandDenied(DenyReason.IDENTITY_MISMATCH, "another node has the address")
        raise CommandDenied(DenyReason.NODE_MISSING)
    if not at_address:
        raise CommandDenied(DenyReason.NODE_MISSING, "nothing at the address")

    node, occupant = candidates[0], at_address[0]
    if occupant.identity != entry.identity or occupant.address != node.address:
        raise CommandDenied(DenyReason.IDENTITY_MISMATCH, "another node has the address")
    if node.address in NON_UNICAST_ADDRESSES:
        raise CommandDenied(DenyReason.IDENTITY_MISMATCH, "address may mean every node")
    for seen in (node.last_seen_monotonic, occupant.last_seen_monotonic):
        # Written so that a NaN or a timestamp from the future is refused too.
        if not 0 <= now - seen <= max_age_s:
            raise CommandDenied(DenyReason.NODE_STALE)
    return node


class Gatekeeper:
    """Decides whether a command may become a frame. Starts inhibited."""

    def __init__(
        self,
        *,
        allowlist: Sequence[AllowlistEntry],
        inventory: InventoryView,
        clock: Callable[[], float] = time.monotonic,
        boot_nonce: str | None = None,
        ttl_s: float = MAX_TTL_S,
        node_max_age_s: float = 3.0,
        rate_limit: int = 5,
        rate_window_s: float = 1.0,
        max_request_ids: int = MAX_REQUEST_IDS,
    ) -> None:
        if not 0 < ttl_s <= MAX_TTL_S:
            raise ValueError(f"ttl_s must be above 0 and at most {MAX_TTL_S}")
        if not 0 < node_max_age_s < math.inf:
            raise ValueError("node_max_age_s must be positive and finite")
        if rate_limit < 1 or not 0 < rate_window_s < math.inf:
            raise ValueError("rate limit and window must be positive")
        if boot_nonce is not None and not boot_nonce:
            raise ValueError("boot_nonce must not be empty")
        self._allowlist = {entry.logical_device_id: entry for entry in allowlist}
        if len(self._allowlist) != len(allowlist):
            raise ValueError("duplicate logical_device_id in allowlist")

        self._inventory = inventory
        self._clock = clock
        self._boot_nonce = boot_nonce or secrets.token_urlsafe(16)
        self._ttl_s = ttl_s
        self._node_max_age_s = node_max_age_s
        self._rate_limit = rate_limit
        self._rate_window_s = rate_window_s
        self._max_request_ids = max_request_ids

        self._lock = threading.RLock()
        self._latest: float | None = None
        self._connection_epoch = 0
        self._link_reason: str | None = "link has not come up"
        self._fault_reason: str | None = None
        self._tickets: dict[str, _Ticket] = {}
        self._grants: dict[int, _Grant] = {}
        self._request_ids: set[UUID] = set()
        self._recent: deque[float] = deque()

    @property
    def boot_nonce(self) -> str:
        return self._boot_nonce

    @property
    def connection_epoch(self) -> int:
        with self._lock:
            return self._connection_epoch

    @property
    def inhibited(self) -> bool:
        return self.inhibit_reason is not None

    @property
    def inhibit_reason(self) -> str | None:
        with self._lock:
            return self._fault_reason or self._link_reason

    @property
    def fault_latched(self) -> bool:
        """True for a bus-off or similar fault, not for plain link loss."""
        with self._lock:
            return self._fault_reason is not None

    @property
    def controls(self) -> dict[str, tuple[CommandAction, ...]]:
        """What a client may offer to control. An offer only: every command is still checked."""
        return {
            name: tuple(action for action in CommandAction if action in entry.actions)
            for name, entry in self._allowlist.items()
            if entry.enabled
        }

    def issue_ticket(self) -> CommandTicket:
        with self._lock:
            now = self._now()
            self._require_not_inhibited()
            if len(self._tickets) >= MAX_OUTSTANDING_TICKETS:
                self._tickets = {
                    key: ticket for key, ticket in self._tickets.items() if self._live(ticket, now)
                }
            if len(self._tickets) >= MAX_OUTSTANDING_TICKETS:
                raise CommandDenied(DenyReason.RATE_LIMITED, "too many outstanding tickets")
            record = _Ticket(now, self._connection_epoch, self._inventory.inventory_epoch)
            token = secrets.token_urlsafe(24)
            self._tickets[token] = record
            return CommandTicket(
                ticket=token,
                boot_nonce=self._boot_nonce,
                connection_epoch=record.connection_epoch,
                inventory_epoch=record.inventory_epoch,
                expires_in_ms=int(self._ttl_s * 1000),
            )

    def authorize(self, request: CommandRequest) -> AuthorizedCommand:
        """Check a request and return a one-use command.

        Any failure uses up the ticket. The request ID is used up too, unless the request
        was refused before it could ever be granted (inhibit, nonce, duplicate, rate).
        """
        with self._lock:
            try:
                command = self._authorize(request)
            except CommandDenied as denied:
                log.warning(
                    "denied %s %s %r: %s",
                    request.request_id,
                    request.action.value,
                    request.logical_device_id,
                    denied,
                )
                raise
            log.info("authorized %r", command)
            return command

    def redeem(self, command: AuthorizedCommand) -> NodeDescriptor:
        """Spend a command and return the node to address. Call right before the frame.

        There must be no ``await`` and no other bus traffic between this call and the
        send. Whatever the outcome, the command can never be redeemed again.
        """
        with self._lock:
            try:
                node = self._redeem(command)
            except CommandDenied as denied:
                log.warning("refused at redeem: %s", denied)
                raise
            log.info("redeemed %s", command.request_id)
            return node

    def revoke(self, command: AuthorizedCommand) -> bool:
        """Take back a command that has not been redeemed. Calling it again does nothing.

        True if the command was still outstanding: redeeming it is now refused. False if it
        was already redeemed, refused or voided, so it may have been sent.
        """
        with self._lock:
            grant = self._grants.get(id(command))
            if grant is None or grant.command is not command:
                return False
            del self._grants[id(command)]
            return True

    def link_up(self) -> None:
        """The transport connected. Clears a link-loss inhibit, never a latched fault."""
        with self._lock:
            self._void_outstanding()
            self._connection_epoch += 1
            self._link_reason = None

    def link_down(self, reason: str) -> None:
        """The transport is gone. Inhibit at once; nothing outstanding survives."""
        with self._lock:
            self._void_outstanding()
            self._link_reason = reason or "link down"
        log.warning("commands inhibited, link down: %s", reason)

    def inhibit(self, reason: str) -> None:
        """Latch a fault. Only ``reset_fault`` clears it. The first reason is kept."""
        with self._lock:
            self._void_outstanding()
            self._fault_reason = self._fault_reason or reason or "fault"
        log.error("commands inhibited, fault latched: %s", reason)

    def reset_fault(self) -> None:
        """Explicit operator action. Never call this from automatic recovery code."""
        with self._lock:
            self._void_outstanding()
            self._fault_reason = None
            self._latest = None
            # These times may be from before a clock step, so they no longer mean anything.
            self._recent.clear()
        log.warning("latched fault reset by operator")

    def _authorize(self, request: CommandRequest) -> AuthorizedCommand:
        # Consume the ticket first, so that no later failure leaves it to retry with.
        ticket = self._tickets.pop(request.ticket, None)
        now = self._now()
        self._require_not_inhibited()
        if request.boot_nonce != self._boot_nonce:
            raise CommandDenied(DenyReason.BAD_NONCE)
        if request.request_id in self._request_ids:
            raise CommandDenied(DenyReason.DUPLICATE_REQUEST)
        self._check_rate(now)
        # Kept from here on, so that every later failure still uses the ID up. Only a request
        # with an issued ticket, inside the rate limit, can become a command, so only its ID
        # is kept: anything else fills the memory no faster than the rate limit allows.
        if ticket is not None:
            if len(self._request_ids) >= self._max_request_ids:
                raise CommandDenied(
                    DenyReason.RATE_LIMITED, "request ID memory is full, restart the gateway"
                )
            self._request_ids.add(request.request_id)
        if request.connection_epoch != self._connection_epoch:
            raise CommandDenied(DenyReason.STALE_CONNECTION_EPOCH)
        if ticket is None:
            raise CommandDenied(DenyReason.BAD_TICKET)
        inventory_epoch = self._inventory.inventory_epoch
        self._check_ticket(ticket, now, inventory_epoch)
        if request.inventory_epoch != inventory_epoch:
            raise CommandDenied(DenyReason.STALE_INVENTORY_EPOCH)

        entry = self._allowlist.get(request.logical_device_id)
        if entry is None:
            raise CommandDenied(DenyReason.NOT_ALLOWLISTED)
        self._check_brightness(request.action, request.brightness)
        node = self._find_target(entry, request.action, inventory_epoch, None, now)

        command = AuthorizedCommand(
            _MINT_KEY,
            request_id=request.request_id,
            entry=entry,
            address=node.address,
            action=request.action,
            brightness=request.brightness,
        )
        self._grants = {
            key: grant for key, grant in self._grants.items() if self._live(grant.ticket, now)
        }
        self._grants[id(command)] = _Grant(
            command=command,
            request_id=request.request_id,
            entry=entry,
            address=node.address,
            action=request.action,
            brightness=request.brightness,
            ticket=ticket,
        )
        return command

    def _redeem(self, command: AuthorizedCommand) -> NodeDescriptor:
        grant = self._grants.pop(id(command), None)
        now = self._now()
        self._require_not_inhibited()
        if grant is None or not grant.matches(command):
            raise CommandDenied(DenyReason.NOT_AUTHORIZED)
        inventory_epoch = self._inventory.inventory_epoch
        self._check_ticket(grant.ticket, now, inventory_epoch)
        node = self._find_target(grant.entry, grant.action, inventory_epoch, grant.address, now)
        if node.address != grant.address:
            # A move should have changed the epoch. If it did not, trust neither.
            raise CommandDenied(DenyReason.IDENTITY_MISMATCH, "node moved")
        return node

    def _find_target(
        self,
        entry: AllowlistEntry,
        action: CommandAction,
        inventory_epoch: int,
        last_address: int | None,
        now: float,
    ) -> NodeDescriptor:
        candidates = self._inventory.find(entry.identity)
        address = candidates[0].address if candidates else last_address
        at_address = self._inventory.at_address(address) if address is not None else ()
        node = evaluate_target(
            entry, action, candidates, at_address, now=now, max_age_s=self._node_max_age_s
        )
        # The lookups are separate calls. An unchanged epoch makes them one snapshot.
        if self._inventory.inventory_epoch != inventory_epoch:
            raise CommandDenied(DenyReason.STALE_INVENTORY_EPOCH)
        return node

    def _check_ticket(self, ticket: _Ticket, now: float, inventory_epoch: int) -> None:
        if not self._live(ticket, now):
            raise CommandDenied(DenyReason.EXPIRED)
        if ticket.connection_epoch != self._connection_epoch:
            raise CommandDenied(DenyReason.STALE_CONNECTION_EPOCH)
        if ticket.inventory_epoch != inventory_epoch:
            raise CommandDenied(DenyReason.STALE_INVENTORY_EPOCH)

    @staticmethod
    def _check_brightness(action: CommandAction, brightness: int | None) -> None:
        # The model checks this too, but model_construct() skips validation.
        if action is CommandAction.SET_BRIGHTNESS:
            valid = type(brightness) is int and 1 <= brightness <= 100
        else:
            valid = brightness is None
        if not valid:
            raise CommandDenied(DenyReason.ACTION_NOT_ALLOWED, "brightness")

    def _check_rate(self, now: float) -> None:
        while self._recent and now - self._recent[0] >= self._rate_window_s:
            self._recent.popleft()
        if len(self._recent) >= self._rate_limit:
            raise CommandDenied(DenyReason.RATE_LIMITED)
        self._recent.append(now)

    def _live(self, ticket: _Ticket, now: float) -> bool:
        return 0 <= now - ticket.issued_at < self._ttl_s

    def _now(self) -> float:
        now = self._clock()
        if not math.isfinite(now) or (self._latest is not None and now < self._latest):
            self.inhibit("monotonic clock went backwards")
            raise CommandDenied(DenyReason.INHIBITED, "monotonic clock went backwards")
        self._latest = now
        return now

    def _require_not_inhibited(self) -> None:
        reason = self.inhibit_reason
        if reason is not None:
            raise CommandDenied(DenyReason.INHIBITED, reason)

    def _void_outstanding(self) -> None:
        self._tickets.clear()
        self._grants.clear()
