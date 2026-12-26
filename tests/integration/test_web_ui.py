"""Serving the web UI: a fixed list of files, open to read, with strict headers."""

from __future__ import annotations

import httpx
import pytest
from camp_tender.api import create_app
from camp_tender.state_store import StateStore
from camp_tender.web_ui import FOLDER, WEB_FILES
from fastapi import FastAPI

from tests.helpers.gate import Rig

TOKEN = "k7Qm2vXz9LrT4wBn8sYc1dFg"


@pytest.fixture
def app() -> FastAPI:
    rig = Rig()
    return create_app(
        store=StateStore(clock=rig.clock), gatekeeper=rig.gate, command_driver=None, token=TOKEN
    )


def anonymous(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway")


async def test_the_page_and_its_files_need_no_token(app: FastAPI) -> None:
    async with anonymous(app) as client:
        for path, (name, media_type) in WEB_FILES.items():
            response = await client.get(path)
            assert response.status_code == 200, path
            assert response.content == (FOLDER / name).read_bytes()
            assert response.headers["content-type"] == media_type
            assert TOKEN not in response.text
            head = await client.head(path)
            assert (head.status_code, head.content) == (200, b"")


async def test_every_file_has_the_strict_headers(app: FastAPI) -> None:
    async with anonymous(app) as client:
        for path in WEB_FILES:
            headers = (await client.get(path)).headers
            policy = dict(
                part.strip().split(" ", 1) for part in headers["content-security-policy"].split(";")
            )
            assert policy["default-src"] == "'none'"
            for kind in ("script-src", "style-src", "img-src", "connect-src"):
                assert policy[kind] == "'self'", kind
            for kind in ("frame-ancestors", "base-uri", "form-action", "trusted-types"):
                assert policy[kind] == "'none'", kind
            assert policy["require-trusted-types-for"] == "'script'"
            assert headers["x-content-type-options"] == "nosniff"
            assert headers["x-frame-options"] == "DENY"
            assert headers["referrer-policy"] == "no-referrer"
            assert headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "path",
    [
        "/index.html",
        "//",
        "//app.mjs",
        "/app.mjs/",
        "/APP.mjs",
        "/web/",
        "/web/app.mjs",
        "/../api.py",
        "/%2e%2e/api.py",
        "/app.mjs/../../api.py",
        "/app.mjs%00",
        "/..%5Capi.py",
        "/favicon.ico",
    ],
)
async def test_nothing_else_is_open(app: FastAPI, path: str) -> None:
    async with anonymous(app) as client:
        request = client.build_request("GET", "http://gateway/")
        request.url = request.url.copy_with(raw_path=path.encode())
        assert (await client.send(request)).status_code == 401
        # With the token there is still no such file, at most a redirect to the exact path.
        request.headers["Authorization"] = f"Bearer {TOKEN}"
        assert (await client.send(request)).status_code in (307, 404)


async def test_the_files_are_only_readable(app: FastAPI) -> None:
    async with anonymous(app) as client:
        for method in ("POST", "PUT", "DELETE", "OPTIONS"):
            assert (await client.request(method, "/")).status_code == 401, method
