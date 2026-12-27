"""Pairing over the API: what a new device can do, and what a removed one cannot."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from camp_tender import cli
from camp_tender.api import PAIR_PATH, create_app
from camp_tender.devices import DeviceRegistry
from camp_tender.state_store import StateStore
from fastapi import FastAPI

from tests.helpers.fakes import until
from tests.helpers.gate import Rig
from tests.integration.test_api import AUTH, COMMANDS, SNAPSHOT, TOKEN, RecordingDriver, body
from tests.integration.test_ws import WsClient

CODES, DEVICES = "/api/v1/pairing-codes", "/api/v1/devices"
ORIGIN = {"origin": "https://pi.example.net"}


@pytest.fixture
def driver() -> RecordingDriver:
    return RecordingDriver(Rig())


@pytest.fixture
def app(driver: RecordingDriver, tmp_path: Path) -> FastAPI:
    return create_app(
        store=StateStore(),
        gatekeeper=driver.gate,
        command_driver=driver,
        token=TOKEN,
        devices=DeviceRegistry(tmp_path / "devices.json"),
    )


def client_for(app: FastAPI, token: str | None = None) -> httpx.AsyncClient:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway", headers=headers
    )


@pytest.fixture
async def owner(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(app, TOKEN) as client:
        yield client


@pytest.fixture
async def anyone(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(app) as client:
        yield client


async def code_from(client: httpx.AsyncClient) -> str:
    response = await client.post(CODES, json=ORIGIN)
    assert response.status_code == 201
    url: str = response.json()["url"]
    return url.removeprefix("https://pi.example.net/#pair=")


async def pair(owner: httpx.AsyncClient, anyone: httpx.AsyncClient, name: str = "Phone") -> str:
    response = await anyone.post(PAIR_PATH, json={"code": await code_from(owner), "name": name})
    assert response.status_code == 201
    token: str = response.json()["token"]
    return token


async def listed(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = (await client.get(DEVICES)).json()["devices"]
    return devices


async def test_a_paired_device_can_do_what_the_api_token_can(
    app: FastAPI, owner: httpx.AsyncClient, anyone: httpx.AsyncClient, driver: RecordingDriver
) -> None:
    token = await pair(owner, anyone)
    async with client_for(app, token) as phone:
        assert (await phone.get(SNAPSHOT)).status_code == 200
        assert (await phone.post(COMMANDS, json=await body(phone))).status_code == 202
        assert [(d["name"], d["current"]) for d in await listed(phone)] == [("Phone", True)]
        await pair(phone, anyone, "Second")
    assert len(driver.sent) == 1
    assert [(d["name"], d["current"]) for d in await listed(owner)] == [
        ("Phone", False),
        ("Second", False),
    ]


async def test_a_device_gets_past_no_check_of_the_gatekeeper(
    app: FastAPI, owner: httpx.AsyncClient, anyone: httpx.AsyncClient, driver: RecordingDriver
) -> None:
    async with client_for(app, await pair(owner, anyone)) as phone:
        command = await body(phone, logical_device_id="slide.main")
        assert (await phone.post(COMMANDS, json=command)).status_code == 403
    assert driver.calls == 0


async def test_pairing_needs_a_good_code_and_makes_no_other_path_open(
    owner: httpx.AsyncClient, anyone: httpx.AsyncClient
) -> None:
    refused = await anyone.post(PAIR_PATH, json={"code": "guess", "name": "x"})
    assert (refused.status_code, refused.json()["reason"]) == (403, "code_refused")
    for method, path in [("GET", PAIR_PATH), ("POST", PAIR_PATH + "/"), ("POST", CODES),
                         ("GET", DEVICES), ("DELETE", DEVICES + "/x")]:  # fmt: skip
        assert (await anyone.request(method, path, json=ORIGIN)).status_code == 401, path
    too_long = await anyone.post(PAIR_PATH, json={"code": "x" * 5000, "name": "x"})
    assert too_long.status_code == 413
    assert await listed(owner) == []


@pytest.mark.parametrize("name", ["", "   ", "x" * 41, "a\x00b", "a\u202eb"])
async def test_a_bad_name_does_not_use_up_the_code(
    owner: httpx.AsyncClient, anyone: httpx.AsyncClient, name: str
) -> None:
    code = await code_from(owner)
    assert (await anyone.post(PAIR_PATH, json={"code": code, "name": name})).status_code == 422
    good = await anyone.post(PAIR_PATH, json={"code": code, "name": "  Wall   display "})
    assert (good.status_code, good.json()["name"]) == (201, "Wall display")


async def test_a_removed_device_is_shut_out_and_its_screen_disconnected(
    app: FastAPI, owner: httpx.AsyncClient, anyone: httpx.AsyncClient
) -> None:
    phone_token, wall_token = [await pair(owner, anyone, name) for name in ("Phone", "Wall")]
    async with WsClient(app, header=f"Bearer {wall_token}") as wall, WsClient(app) as phone:
        phone.say({"type": "auth", "token": phone_token})
        await until(lambda: bool(phone.of("snapshot") and wall.of("snapshot")))
        found = {d["name"]: d for d in await listed(owner)}
        assert found["Phone"]["connected"]
        assert (await owner.delete(f"{DEVICES}/{found['Phone']['id']}")).status_code == 204
        await until(lambda: phone.closed is not None)
        assert phone.closed == 4401
        assert wall.closed is None
        await asyncio.sleep(0)
        assert [d["name"] for d in await listed(owner)] == ["Wall"]
    async with client_for(app, phone_token) as client:
        assert (await client.get(SNAPSHOT)).status_code == 401
    assert [d["connected"] for d in await listed(owner)] == [False]
    async with WsClient(app, header=f"Bearer {phone_token}") as again:
        await until(lambda: again.closed is not None)
        assert (again.closed, again.messages) == (4401, [])


@pytest.mark.parametrize("path", [COMMANDS, CODES])
async def test_a_request_that_was_still_arriving_at_removal_does_nothing(
    app: FastAPI,
    owner: httpx.AsyncClient,
    anyone: httpx.AsyncClient,
    driver: RecordingDriver,
    path: str,
) -> None:
    """A removed device could otherwise keep a request open and finish it later."""
    token = await pair(owner, anyone)
    content = json.dumps(ORIGIN if path == CODES else await body(owner)).encode()
    [device] = await listed(owner)
    arriving = asyncio.Event()

    async def slowly() -> AsyncIterator[bytes]:
        yield content[:5]
        arriving.set()
        await gone.wait()
        yield content[5:]

    gone = asyncio.Event()
    async with client_for(app, token) as phone:
        request = asyncio.create_task(
            phone.post(
                path,
                content=slowly(),
                headers={"Content-Length": str(len(content)), "Content-Type": "application/json"},
            )
        )
        await arriving.wait()
        await owner.delete(f"{DEVICES}/{device['id']}")
        gone.set()
        assert (await request).status_code == 401
    assert driver.calls == 0


async def test_a_bad_address_leaves_the_last_code_alone(
    owner: httpx.AsyncClient, anyone: httpx.AsyncClient
) -> None:
    code = await code_from(owner)
    assert (await owner.post(CODES, json={"origin": "https://pi/x"})).status_code == 422
    assert (await anyone.post(PAIR_PATH, json={"code": code, "name": "x"})).status_code == 201


async def test_codes_and_tokens_are_never_logged(
    owner: httpx.AsyncClient, anyone: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="camp_tender")
    code = await code_from(owner)
    token = (await anyone.post(PAIR_PATH, json={"code": code, "name": "Phone"})).json()["token"]
    for _ in range(3):
        await anyone.post(PAIR_PATH, json={"code": code, "name": "Phone"})
    assert caplog.text.count("refused to pair") == 1, "strangers must not fill the log"
    assert "paired device" in caplog.text, "proves nothing"
    assert code not in caplog.text
    assert token not in caplog.text


async def test_pairing_is_off_unless_it_is_set_up() -> None:
    app = create_app(store=StateStore(), gatekeeper=Rig().gate, command_driver=None, token=TOKEN)
    async with client_for(app, TOKEN) as client:
        for response in (await client.get(DEVICES), await client.post(CODES, json=ORIGIN)):
            assert (response.status_code, response.json()["reason"]) == (503, "pairing_off")
    async with client_for(app) as client:
        response = await client.post(PAIR_PATH, json={"code": "x", "name": "x"})
        assert response.status_code == 401, "then it is a path like any other"


# --- camp-tenderctl pair ---


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[int, dict[str, Any]]]]:
    """A gateway that gives each of these answers once, and checks the token."""
    waiting: list[tuple[int, dict[str, Any]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            good = self.headers["Authorization"] == AUTH["Authorization"] and sent == ORIGIN
            status, answer = waiting.pop() if good and self.path == CODES else (401, {})
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        def log_message(self, *_: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    monkeypatch.setenv("CAMP_TENDER_API_TOKEN", TOKEN)
    monkeypatch.setenv("CAMP_TENDER_API_HOST", "0.0.0.0")  # noqa: S104
    monkeypatch.setenv("CAMP_TENDER_API_PORT", str(server.server_port))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield waiting
    server.shutdown()
    server.server_close()


def test_the_first_device_is_paired_from_the_command_line(
    answers: list[tuple[int, dict[str, Any]]], capsys: pytest.CaptureFixture[str]
) -> None:
    url = "https://pi.example.net/#pair=abc"
    answers.append((201, {"url": url, "expires_in_ms": 120000}))
    assert cli.main(["pair", "https://pi.example.net/"]) == cli.EXIT_OK
    shown = capsys.readouterr().out
    assert url in shown
    assert "120 s" in shown
    assert TOKEN not in shown
    answers.append((503, {"reason": "pairing_off", "detail": "nowhere to keep devices"}))
    assert cli.main(["pair", "https://pi.example.net"]) == cli.EXIT_ERROR
    assert "nowhere to keep devices" in capsys.readouterr().err
