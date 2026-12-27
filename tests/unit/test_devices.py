"""Pairing codes and the device file."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import stat
from pathlib import Path

import pytest
from camp_tender import devices as module
from camp_tender.devices import (
    CODE_TTL_S,
    MAX_DEVICES,
    DeviceFileError,
    DeviceRegistry,
    PairingError,
    pairing_url,
    qr_rows,
)

from tests.helpers.fakes import FakeClock


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "devices.json"


@pytest.fixture
def registry(path: Path, clock: FakeClock) -> DeviceRegistry:
    return DeviceRegistry(path, clock=clock)


def contents(path: Path) -> str:
    return path.read_text("utf-8")


def mode(path: Path) -> int:
    return path.stat().st_mode


async def refused(registry: DeviceRegistry, code: str) -> str:
    with pytest.raises(PairingError) as caught:
        await registry.pair(code, "x")
    return caught.value.reason


async def test_a_paired_device_is_known_also_after_a_restart(
    registry: DeviceRegistry, path: Path
) -> None:
    device, token = await registry.pair(registry.new_code().code, "Phone")
    assert registry.identify(token) is device
    again = DeviceRegistry(path).identify(token)
    assert again is not None
    assert (again.id, again.name) == (device.id, "Phone")
    assert registry.identify(token + "x") is None
    assert registry.identify("") is None


async def test_the_file_holds_no_token_and_no_code(registry: DeviceRegistry, path: Path) -> None:
    code = registry.new_code().code
    device, token = await registry.pair(code, "Phone")
    text = contents(path)
    assert token not in text
    assert code not in text
    # What the file does hold is no use as a token.
    assert registry.identify(device.token_hash) is None
    if os.name == "posix":
        assert stat.S_IMODE(mode(path)) == 0o600


async def test_a_code_works_once_even_for_two_at_the_same_moment(registry: DeviceRegistry) -> None:
    code = registry.new_code().code
    results = await asyncio.gather(
        *(registry.pair(code, "x") for _ in range(3)), return_exceptions=True
    )
    assert len([r for r in results if isinstance(r, PairingError)]) == 2
    assert len(registry.devices) == 1
    assert await refused(registry, code) == "code_refused"


async def test_a_code_expires(registry: DeviceRegistry, clock: FakeClock) -> None:
    code = registry.new_code().code
    clock.advance(CODE_TTL_S)
    assert await refused(registry, code) == "code_refused"
    code = registry.new_code().code
    clock.advance(CODE_TTL_S - 1)
    await registry.pair(code, "x")


async def test_a_new_code_replaces_the_last_and_a_wrong_one_does_not(
    registry: DeviceRegistry,
) -> None:
    first, second = registry.new_code().code, registry.new_code().code
    assert await refused(registry, first) == "code_refused"
    assert await refused(registry, "guess") == "code_refused"
    await registry.pair(second, "x")


async def test_without_a_code_nothing_pairs(registry: DeviceRegistry) -> None:
    assert await refused(registry, "") == "code_refused"
    assert registry.devices == ()


async def test_removal_shuts_out_at_once_and_for_good(registry: DeviceRegistry, path: Path) -> None:
    phone, phone_token = await registry.pair(registry.new_code().code, "Phone")
    _, wall_token = await registry.pair(registry.new_code().code, "Wall")
    waiting = registry.new_code().code
    assert await registry.remove(phone.id)
    assert phone.revoked.is_set()
    for known in (registry, DeviceRegistry(path)):
        assert known.identify(phone_token) is None
        assert known.identify(wall_token) is not None
    assert await refused(registry, waiting) == "code_refused", "the phone may have asked for it"
    assert not await registry.remove(phone.id)


async def test_a_removal_during_a_pairing_is_not_undone(
    registry: DeviceRegistry, path: Path
) -> None:
    phone, phone_token = await registry.pair(registry.new_code().code, "Phone")
    pairing = asyncio.create_task(registry.pair(registry.new_code().code, "Wall"))
    await asyncio.sleep(0)
    await registry.remove(phone.id)
    _, wall_token = await pairing
    stored = DeviceRegistry(path)
    assert stored.identify(phone_token) is None
    assert stored.identify(wall_token) is not None


async def test_a_change_is_stored_although_its_request_was_cancelled(
    registry: DeviceRegistry, path: Path
) -> None:
    phone, phone_token = await registry.pair(registry.new_code().code, "Phone")
    pairing = asyncio.create_task(registry.pair(registry.new_code().code, "Wall"))
    await asyncio.sleep(0)
    removal = asyncio.create_task(registry.remove(phone.id))
    await asyncio.sleep(0)
    pairing.cancel()
    removal.cancel()
    await asyncio.gather(pairing, removal, return_exceptions=True)
    await registry.settle(5)
    stored = DeviceRegistry(path)
    assert stored.identify(phone_token) is None
    assert [d.name for d in stored.devices] == [d.name for d in registry.devices] == ["Wall"]


async def test_a_failed_write_after_its_request_ended_is_not_an_unseen_error(
    registry: DeviceRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    unseen: list[object] = []
    asyncio.get_running_loop().set_exception_handler(lambda _, context: unseen.append(context))

    def full(*_: object) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(module, "_write", full)
    pairing = asyncio.create_task(registry.pair(registry.new_code().code, "Phone"))
    await asyncio.sleep(0)
    pairing.cancel()
    await asyncio.gather(pairing, return_exceptions=True)
    await registry.settle(5)
    del pairing  # it holds on to the change, which only complains once it is collected
    gc.collect()
    assert unseen == []


async def test_the_code_that_works_is_named_until_it_does_not(
    registry: DeviceRegistry, clock: FakeClock
) -> None:
    assert registry.code_id is None
    made = registry.new_code()
    assert registry.code_id == made.id
    assert await refused(registry, made.id) == "code_refused"
    await registry.pair(made.code, "x")
    assert registry.code_id is None
    registry.new_code()
    clock.advance(CODE_TTL_S)
    assert registry.code_id is None


async def test_a_failed_write_pairs_nothing_but_still_removes(
    registry: DeviceRegistry, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone, token = await registry.pair(registry.new_code().code, "Phone")
    before = contents(path)

    def full(*_: object) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(module, "_write", full)
    assert await refused(registry, registry.new_code().code) == "not_saved"
    assert registry.devices == (phone,)
    with pytest.raises(PairingError, match="could not store"):
        await registry.remove(phone.id)
    assert registry.identify(token) is None
    assert contents(path) == before


async def test_names_stay_apart_and_devices_are_limited(registry: DeviceRegistry) -> None:
    for _ in range(MAX_DEVICES - 1):
        await registry.pair(registry.new_code().code, "Phone")
    assert [d.name for d in registry.devices][:3] == ["Phone", "Phone 2", "Phone 3"]
    code = registry.new_code().code
    await registry.pair(code, "Phone")
    with pytest.raises(PairingError) as caught:
        registry.new_code()
    assert caught.value.reason == "too_many_devices"


def test_without_a_path_pairing_is_off() -> None:
    registry = DeviceRegistry()
    assert not registry.enabled
    with pytest.raises(PairingError) as caught:
        registry.new_code()
    assert caught.value.reason == "pairing_off"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "[" * 100_000,
        "{}",
        '{"version": 2, "devices": []}',
        '{"version": 1, "devices": [{"id": "a", "name": "b", "token_hash": ""}]}',
        '{"version": 1, "devices": [{"id": "a", "name": "b", "token_hash": null}]}',
        '{"version": 1, "devices": [{"id": "a"}]}',
        '{"version": 1, "devices": null}',
    ],
)
def test_a_damaged_file_stops_startup(path: Path, text: str) -> None:
    path.write_text(text, "utf-8")
    with pytest.raises(DeviceFileError, match="cannot be used"):
        DeviceRegistry(path)


def test_a_left_over_temporary_file_is_no_obstacle(path: Path) -> None:
    path.with_name(path.name + ".new").write_text("half", "utf-8")
    module._write(path, json.dumps({"version": 1, "devices": []}))
    assert DeviceRegistry(path).devices == ()
    assert [p.name for p in path.parent.iterdir()] == [path.name]


@pytest.mark.parametrize(
    "origin", ["https://pi.example.net", "http://192.168.1.5:8099", "http://[fd00::1]:8099"]
)
def test_the_code_is_only_in_the_fragment(origin: str) -> None:
    assert pairing_url(origin, "abc") == f"{origin}/#pair=abc"


@pytest.mark.parametrize(
    "origin",
    ["", "pi.local", "ftp://pi", "https://pi/", "https://pi/x", "https://a@pi", "https://pi?x",
     "https://pi#x", "javascript:alert(1)", "https://pi\n", "https://p i"],
)  # fmt: skip
def test_an_address_that_is_not_an_origin_is_refused(origin: str) -> None:
    with pytest.raises(PairingError, match="address"):
        pairing_url(origin, "abc")


def test_qr_rows_are_square_and_start_with_a_finder_pattern() -> None:
    rows = qr_rows("https://pi.example.net/#pair=" + "a" * 32)
    assert {len(row) for row in rows} == {len(rows)}
    assert set("".join(rows)) == {"0", "1"}
    assert [row[:8] for row in rows[:3]] == ["11111110", "10000010", "10111010"]
