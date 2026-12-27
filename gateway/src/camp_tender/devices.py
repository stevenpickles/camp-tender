"""Paired devices: each has its own token, so one can be removed without the others.

A device that is already signed in, or ``camp-tenderctl pair``, asks for a pairing code. The new
device hands the code in and gets a token. A code is held in memory only, works once, and lasts
two minutes. A new one replaces the last. Only the hashes of tokens are stored.

Every device may do whatever the API token may, and the gatekeeper decides what that is. The API
token itself is not a device and cannot be removed here.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import segno

logger = logging.getLogger(__name__)

CODE_TTL_S = 120.0
MAX_DEVICES = 32
MAX_NAME = 40
ORIGIN = re.compile(r"https?://(?:[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\])(?::[0-9]{1,5})?")


class PairingError(Exception):
    """A pairing request that was refused. ``reason`` is for the client."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


class DeviceFileError(ValueError):
    """The device file exists but cannot be used."""


@dataclass(eq=False)
class Device:
    id: str
    name: str
    token_hash: str
    revoked: asyncio.Event = field(default_factory=asyncio.Event)
    connections: int = 0


@dataclass(frozen=True)
class PairingCode:
    id: str
    """Tells screens which code still works. It is of no use for pairing."""
    code: str
    ttl_s: float


def _hash(secret: str) -> str:
    # Plain SHA-256 is enough: these secrets are random, so there is no dictionary to try.
    return hashlib.sha256(secret.encode("utf-8", "surrogatepass")).hexdigest()


def pairing_url(origin: str, code: str) -> str:
    """The code is in the fragment, which a browser never sends to any server or logs there."""
    if ORIGIN.fullmatch(origin) is None:
        raise PairingError(
            "bad_origin", "the address must look like https://name or http://name:80"
        )
    return f"{origin}/#pair={code}"


def qr_rows(text: str) -> list[str]:
    """The dark modules as "1", one string for each row, without the quiet zone."""
    matrix = segno.make(text, error="m", micro=False).matrix
    return ["".join("1" if module else "0" for module in row) for row in matrix]


class DeviceRegistry:
    """Without a ``path`` there is nowhere to keep devices, and pairing is off."""

    def __init__(
        self, path: Path | None = None, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._path = path
        self._clock = clock
        self._devices = [] if path is None else _load(path)
        self._pending: tuple[PairingCode, float] | None = None
        self._changing = asyncio.Lock()
        self._changes: set[asyncio.Task[Any]] = set()
        if path is not None and not os.access(path.parent, os.W_OK):
            logger.error("cannot write in %s, so pairing will fail", path.parent)

    @property
    def enabled(self) -> bool:
        return self._path is not None

    @property
    def devices(self) -> tuple[Device, ...]:
        return tuple(self._devices)

    def identify(self, token: str) -> Device | None:
        wanted = _hash(token)
        return next((d for d in self._devices if d.token_hash == wanted), None)

    @property
    def code_id(self) -> str | None:
        """The code that would work now, if any."""
        if self._pending is None or not self._clock() < self._pending[1]:
            return None
        return self._pending[0].id

    def new_code(self) -> PairingCode:
        self._check_room()
        made = PairingCode(secrets.token_hex(8), secrets.token_urlsafe(24), CODE_TTL_S)
        self._pending = (made, self._clock() + CODE_TTL_S)
        return made

    async def pair(self, code: str, name: str) -> tuple[Device, str]:
        """Trade a code for a new device and its token, which is not kept anywhere."""
        pending = self._pending
        if pending is None or not secrets.compare_digest(_hash(pending[0].code), _hash(code)):
            raise PairingError("code_refused", "the code is wrong, used or expired")
        self._pending = None  # before any await, so that it cannot be used twice
        if not self._clock() < pending[1]:
            raise PairingError("code_refused", "the code is wrong, used or expired")
        return await self._finish(self._add(name))

    async def _add(self, name: str) -> tuple[Device, str]:
        async with self._changing:
            self._check_room()
            token = secrets.token_hex(32)
            device = Device(secrets.token_hex(8), self._free_name(name), _hash(token))
            await self._save([*self._devices, device])
            self._devices.append(device)
        logger.info("paired device %s (%r)", device.id, device.name)
        return device, token

    async def remove(self, device_id: str) -> bool:
        """Shut the device out at once, then store that. False if there is no such device."""
        device = next((d for d in self._devices if d.id == device_id), None)
        if device is None:
            return False
        self._devices.remove(device)
        device.revoked.set()
        self._pending = None  # it may be the one that asked for this code
        logger.info("removed device %s (%r)", device.id, device.name)
        await self._finish(self._store())
        return True

    async def _store(self) -> None:
        async with self._changing:
            await self._save(self._devices)

    async def _finish[T](self, change: Coroutine[Any, Any, T]) -> T:
        """Run to the end even if the request does not: a removal that was only half done would
        come back with the next restart."""
        task = asyncio.create_task(change)
        self._changes.add(task)
        task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    def _finished(self, task: asyncio.Task[Any]) -> None:
        self._changes.discard(task)
        if not task.cancelled():
            task.exception()  # seen: _save has logged it, and the request may be gone

    async def settle(self, timeout_s: float) -> None:
        """Before the process ends: wait for changes that are still being stored."""
        if self._changes:
            _, unfinished = await asyncio.wait(self._changes, timeout=timeout_s)
            if unfinished:
                logger.error("a change to the paired devices may not have been stored")

    def _check_room(self) -> None:
        if not self.enabled:
            raise PairingError("pairing_off", "this gateway has nowhere to keep paired devices")
        if len(self._devices) >= MAX_DEVICES:
            raise PairingError("too_many_devices", "remove a device first")

    def _free_name(self, name: str) -> str:
        taken = {device.name for device in self._devices}
        free, n = name, 1
        while free in taken:
            n += 1
            free = f"{name} {n}"
        return free

    async def _save(self, devices: list[Device]) -> None:
        assert self._path is not None  # noqa: S101  # _check_room, and no devices without a path
        document = {
            "version": 1,
            "devices": [{"id": d.id, "name": d.name, "token_hash": d.token_hash} for d in devices],
        }
        try:
            # Not on the event loop: an SD card can take long to say that it has written.
            await asyncio.to_thread(_write, self._path, json.dumps(document, indent=1))
        except OSError as exc:
            logger.error("cannot write the device file: %s", exc)
            raise PairingError("not_saved", "the gateway could not store the change") from exc


def _write(path: Path, text: str) -> None:
    """Replaces the file in one step, so that a power cut leaves the old one or the new one."""
    temporary = path.with_name(path.name + ".new")
    with contextlib.suppress(FileNotFoundError):
        temporary.unlink()
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
    if os.name == "posix":
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _load(path: Path) -> list[Device]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if document["version"] != 1:
            raise ValueError("unknown version")
        devices = [Device(d["id"], d["name"], d["token_hash"]) for d in document["devices"]]
        if not all(
            isinstance(d.id, str)
            and isinstance(d.name, str)
            and re.fullmatch(r"[0-9a-f]{64}", d.token_hash)
            for d in devices
        ):
            raise ValueError("bad entry")
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise DeviceFileError(
            f"the device file {path} cannot be used ({type(exc).__name__}). "
            "Move it away to start with no paired devices"
        ) from None
    return devices
