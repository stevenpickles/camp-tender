"""Setting up the mock Home Assistant, against a pretend one that can fail part way."""

from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from mock_coach import setup_ha

STEPS = ["user", "core_config", "analytics", "integration"]


class PretendHomeAssistant:
    """Answers as version 2026.12.3 did on the bench Pi."""

    def __init__(self) -> None:
        self.done: list[str] = []
        self.password: str | None = None
        self.mqtt: list[dict[str, Any]] = []
        self.restarted = False
        self.fail_at: str | None = None

    def __call__(
        self, path: str, body: Any = None, *, token: str | None = None, form: bool = False
    ) -> Any:
        if self.fail_at is not None and self.fail_at in path:
            raise setup_ha.CallFailedError(path, 500, "pretend failure")
        url = urllib.parse.urlparse(path).path
        if url == "/api/onboarding":
            if self.restarted:
                raise setup_ha.CallFailedError(path, 404, "Not Found")
            return [{"step": step, "done": step in self.done} for step in STEPS]
        if url == "/api/onboarding/users":
            assert "user" not in self.done, "a second account"
            self.password = body["password"]
            self.done.append("user")
            return {"auth_code": "code"}
        if url == "/auth/login_flow":
            return {"type": "form", "flow_id": "login"}
        if url == "/auth/login_flow/login":
            good = body["password"] == self.password
            return {"type": "create_entry", "result": "code"} if good else {"type": "form"}
        if url == "/auth/token":
            assert form
            return {"access_token": "token"}
        assert token == "token", f"{url} needs a login"
        if url.startswith("/api/onboarding/"):
            step = url.rpartition("/")[2]
            assert step not in self.done, f"{step} done twice"
            self.done.append(step)
            return {}
        if url == "/api/config/config_entries/entry":
            return self.mqtt
        if url == "/api/config/config_entries/flow":
            return {"type": "form", "step_id": "broker", "flow_id": "mqtt"}
        if url == "/api/config/config_entries/flow/mqtt":
            self.mqtt.append(body)
            return {"type": "create_entry"}
        raise AssertionError(f"unexpected call: {path}")


@pytest.fixture
def pretend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PretendHomeAssistant:
    made = PretendHomeAssistant()
    now = [0.0]
    monkeypatch.setattr(setup_ha, "call", made)
    monkeypatch.setattr(setup_ha, "PASSWORD_FILE", tmp_path / "ha_password")
    monkeypatch.setattr(setup_ha.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(setup_ha.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    return made


def test_a_fresh_system_is_set_up_without_printing_the_password(
    pretend: PretendHomeAssistant, capsys: pytest.CaptureFixture[str]
) -> None:
    assert setup_ha.main() == 0
    assert pretend.done == STEPS
    assert [entry["broker"] for entry in pretend.mqtt] == ["broker"]
    assert pretend.password is not None
    assert pretend.password not in capsys.readouterr().out


@pytest.mark.parametrize("fail_at", ["core_config", "analytics", "integration", "config_entries"])
def test_running_it_again_finishes_an_interrupted_setup(
    pretend: PretendHomeAssistant, fail_at: str
) -> None:
    pretend.fail_at = fail_at
    with pytest.raises(setup_ha.CallFailedError):
        setup_ha.main()
    assert pretend.mqtt == []
    pretend.fail_at = None
    assert setup_ha.main() == 0
    assert pretend.done == STEPS
    assert len(pretend.mqtt) == 1


@pytest.mark.parametrize("restarted", [False, True])
def test_running_it_again_changes_nothing(pretend: PretendHomeAssistant, restarted: bool) -> None:
    setup_ha.main()
    pretend.restarted = restarted
    password = pretend.password
    assert setup_ha.main() == 0
    assert pretend.password == password
    assert len(pretend.mqtt) == 1


def test_a_page_missing_only_while_starting_does_not_mean_finished(
    pretend: PretendHomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 404 for longer than GONE_FOR_S in all, but never without a break.
    answers = iter([404] * 5 + [503] + [404] * 5)

    def starting(path: str, *args: Any, **kwargs: Any) -> Any:
        if (status := next(answers, None)) is not None:
            raise setup_ha.CallFailedError(path, status, "starting")
        return pretend(path, *args, **kwargs)

    monkeypatch.setattr(setup_ha, "call", starting)
    assert setup_ha.steps_left() == set(STEPS)


def test_a_wrong_saved_password_is_a_clear_error(pretend: PretendHomeAssistant) -> None:
    setup_ha.main()
    setup_ha.PASSWORD_FILE.write_text("wrong", encoding="ascii")
    with pytest.raises(RuntimeError, match="refused the password"):
        setup_ha.main()


def test_it_can_only_talk_to_the_mocks_own_loopback_port() -> None:
    assert setup_ha.URL == "http://127.0.0.1:18123"
