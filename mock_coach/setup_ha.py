"""Set up the mock Home Assistant: an account, then its connection to the mock broker.

    python3 mock_coach/setup_ha.py

Run it once on the machine that runs the mock stack. It uses only the standard library.
For the mock only: it talks to one fixed loopback port, which the real system never uses.
The real Home Assistant is set up by hand (docs/M0_safety_checklist.md).
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

URL = "http://127.0.0.1:18123"
CLIENT_ID = f"{URL}/"
USER = "mock"
PASSWORD_FILE = Path(__file__).resolve().parents[1] / "data" / "mock" / "ha_password"


def call(path: str, body: Any = None, *, token: str | None = None, form: bool = False) -> Any:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = None
    if body is not None:
        data = (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
        kind = "x-www-form-urlencoded" if form else "json"
        headers["Content-Type"] = f"application/{kind}"
    request = urllib.request.Request(URL + path, data=data, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        reason = exc.read(500).decode("utf-8", "replace")
        raise RuntimeError(f"{path}: HTTP {exc.code}: {reason}") from None


def wait_until_up(limit_s: float = 600) -> list[dict[str, Any]]:
    deadline = time.monotonic() + limit_s
    while True:
        try:
            steps: list[dict[str, Any]] = call("/api/onboarding")
            return steps
        except (OSError, ValueError):
            if time.monotonic() > deadline:
                raise
            time.sleep(3)


def save_password() -> str:
    password = secrets.token_urlsafe(18)
    PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(PASSWORD_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as file:
        file.write(password)
    return password


def exchange(code: str) -> str:
    body = {"grant_type": "authorization_code", "code": code, "client_id": CLIENT_ID}
    return str(call("/auth/token", body, form=True)["access_token"])


def onboard(done: set[str]) -> str:
    password = save_password()
    account = {
        "client_id": CLIENT_ID,
        "name": "Mock",
        "username": USER,
        "password": password,
        "language": "en",
    }
    token = exchange(call("/api/onboarding/users", account)["auth_code"])
    for step in ("core_config", "analytics"):
        if step not in done:
            call(f"/api/onboarding/{step}", {}, token=token)
    if "integration" not in done:
        body = {"client_id": CLIENT_ID, "redirect_uri": CLIENT_ID}
        call("/api/onboarding/integration", body, token=token)
    return token


def connect_mqtt(token: str) -> None:
    flow = call("/api/config/config_entries/flow", {"handler": "mqtt"}, token=token)
    for _ in range(4):
        if flow["type"] == "create_entry":
            return
        if flow["type"] == "menu":
            answer: dict[str, Any] = {"next_step_id": "broker"}
        elif flow["type"] == "form" and flow["step_id"] == "broker" and not flow.get("errors"):
            no_tls = {"set_client_cert": False, "set_ca_cert": "off"}
            answer = {"broker": "broker", "port": 1883, "other_settings": no_tls}
        else:
            break
        flow = call(f"/api/config/config_entries/flow/{flow['flow_id']}", answer, token=token)
    raise RuntimeError(f"Home Assistant's MQTT setup asked something unexpected: {flow}")


def main() -> int:
    steps = {step["step"]: step["done"] for step in wait_until_up()}
    if steps.get("user"):
        print("Already set up. To start again: stop the stack and delete data/mock/homeassistant.")
        return 1
    connect_mqtt(onboard({name for name, done in steps.items() if done}))
    print(f"Ready. User: {USER}. The password is in {PASSWORD_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
