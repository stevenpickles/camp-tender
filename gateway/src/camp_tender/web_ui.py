"""The web UI's files, which the API serves without a token (ADR-5).

They are the same for everybody and hold no secrets, and a browser cannot send a token for a
page it is only opening. The list is fixed and the files are read once, so a request can never
name a file: it matches one of these paths exactly, or it needs the token.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import Response

FOLDER = Path(__file__).parent / "web"

HTML = "text/html; charset=utf-8"
SCRIPT = "text/javascript; charset=utf-8"

WEB_FILES: Mapping[str, tuple[str, str]] = {
    "/": ("index.html", HTML),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/app.mjs": ("app.mjs", SCRIPT),
    "/catalog.mjs": ("catalog.mjs", SCRIPT),
    "/clock.mjs": ("clock.mjs", SCRIPT),
    "/commands.mjs": ("commands.mjs", SCRIPT),
    "/devices.mjs": ("devices.mjs", SCRIPT),
    "/dom.mjs": ("dom.mjs", SCRIPT),
    "/exceptions.mjs": ("exceptions.mjs", SCRIPT),
    "/format.mjs": ("format.mjs", SCRIPT),
    "/limits.mjs": ("limits.mjs", SCRIPT),
    "/link.mjs": ("link.mjs", SCRIPT),
    "/pairing.mjs": ("pairing.mjs", SCRIPT),
    "/protocol.mjs": ("protocol.mjs", SCRIPT),
    "/readings.mjs": ("readings.mjs", SCRIPT),
    "/token.mjs": ("token.mjs", SCRIPT),
    "/view.mjs": ("view.mjs", SCRIPT),
}

HEADERS = {
    # Only this gateway's own files run, and they can talk to nothing else. Trusted Types makes
    # the browser refuse any attempt to turn text into markup.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
        "require-trusted-types-for 'script'; trusted-types 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    # After an update, an old module must never run beside a new one.
    "Cache-Control": "no-store",
}


def is_open(method: str, path: str) -> bool:
    """True for exactly these files, and only to read them."""
    return method in ("GET", "HEAD") and path in WEB_FILES


def add_routes(app: FastAPI) -> None:
    for path, (name, media_type) in WEB_FILES.items():
        # Read now: a missing file stops startup instead of breaking the page later.
        endpoint = _serve((FOLDER / name).read_bytes(), media_type)
        app.add_api_route(path, endpoint, methods=["GET", "HEAD"], response_model=None)


def _serve(body: bytes, media_type: str) -> Callable[[], Awaitable[Response]]:
    async def serve() -> Response:
        return Response(body, media_type=media_type, headers=HEADERS)

    return serve
