"""Set up the mock Home Assistant: an account, then its connection to the mock broker.

    python3 mock_coach/setup_ha.py

Run it on the machine that runs the mock stack. It uses only the standard library, and if
it is interrupted, running it again finishes the job.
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
GONE_FOR_S = 15.0
"""How long the onboarding page must be missing to mean "finished" and not "starting"."""


class CallFailedError(RuntimeError):
    def __init__(self, path: str, status: int, reason: str) -> None:
        super().__init__(f"{path}: HTTP {status}: {reason}")
        self.status = status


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
        raise CallFailedError(path, exc.code, reason) from None


def steps_left(limit_s: float = 600) -> set[str]:
    """Wait for Home Assistant, then say which onboarding steps are still to do."""
    deadline = time.monotonic() + limit_s
    missing_since: float | None = None
    while True:
        try:
            return {s["step"] for s in call("/api/onboarding") if not s["done"]}
        except (CallFailedError, OSError, ValueError) as exc:
            now = time.monotonic()
            if isinstance(exc, CallFailedError) and exc.status == 404:
                # Home Assistant drops the page when it restarts after onboarding.
                if missing_since is None:
                    missing_since = now
                if now - missing_since >= GONE_FOR_S:
                    return set()
            else:
                missing_since = None
            if now > deadline:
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


def create_account() -> str:
    account = {
        "client_id": CLIENT_ID,
        "name": "Mock",
        "username": USER,
        "password": save_password(),
        "language": "en",
    }
    return exchange(call("/api/onboarding/users", account)["auth_code"])


def log_in() -> str:
    try:
        password = PASSWORD_FILE.read_text(encoding="ascii")
    except FileNotFoundError:
        raise RuntimeError(f"an account exists, but {PASSWORD_FILE} does not") from None
    client = {"client_id": CLIENT_ID}
    start = {"handler": ["homeassistant", None], "redirect_uri": CLIENT_ID}
    flow = call("/auth/login_flow", client | start)
    answer = {"username": USER, "password": password}
    result = call(f"/auth/login_flow/{flow['flow_id']}", client | answer)
    if result["type"] != "create_entry":
        raise RuntimeError(f"Home Assistant refused the password in {PASSWORD_FILE}")
    return exchange(result["result"])


def finish_onboarding(token: str, left: set[str]) -> None:
    for step in ("core_config", "analytics"):
        if step in left:
            call(f"/api/onboarding/{step}", {}, token=token)
    if "integration" in left:
        body = {"client_id": CLIENT_ID, "redirect_uri": CLIENT_ID}
        call("/api/onboarding/integration", body, token=token)


def connect_mqtt(token: str) -> None:
    if call("/api/config/config_entries/entry?domain=mqtt", token=token):
        return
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
    left = steps_left()
    token = create_account() if "user" in left else log_in()
    finish_onboarding(token, left)
    connect_mqtt(token)
    print(f"Ready. User: {USER}. The password is in {PASSWORD_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
