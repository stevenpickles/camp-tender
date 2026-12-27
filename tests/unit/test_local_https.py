"""HTTPS on the local network: the proxy's reach, and what its certificates are good for."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.helpers import static_rules as rules

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "local_https.sh"
COMPOSE = (REPO / "mock_coach" / "docker-compose.https.yml").read_text(encoding="utf-8")

needs_openssl = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("openssl"), reason="needs a POSIX system with openssl"
)


def test_the_proxy_reaches_the_mock_only_and_is_closed_by_default() -> None:
    assert rules.compose_problems(COMPOSE) == []
    document = yaml.safe_load(COMPOSE)
    assert set(document) == {"name", "services", "networks"}
    assert document["networks"] == {"mock": {"name": "camp-tender-mock_default", "external": True}}
    assert set(document["services"]) == {"https"}
    service = document["services"]["https"]
    assert set(service) == {
        "image", "user", "restart", "ports", "cap_drop", "cap_add", "security_opt", "read_only",
        "tmpfs", "volumes", "networks", "logging",
    }  # fmt: skip
    assert service["networks"] == ["mock"]
    assert service["ports"] == ["${MOCK_HTTPS_BIND:-127.0.0.1}:8443:8443"]
    assert service["user"] == "1000:1000"
    assert service["cap_drop"] == ["ALL"]
    assert service["cap_add"] == ["NET_BIND_SERVICE"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["read_only"] is True
    assert service["volumes"] == [
        "./Caddyfile:/etc/caddy/Caddyfile:ro",
        "../data/mock/https/server.crt:/certs/server.crt:ro",
        "../data/mock/https/server.key:/certs/server.key:ro",
    ]


def test_the_proxy_passes_on_to_the_mock_gateway_alone() -> None:
    text = (REPO / "mock_coach" / "Caddyfile").read_text(encoding="utf-8")
    assert [line for line in rules.active_lines(text) if "proxy" in line] == [
        "reverse_proxy can-bus:8099"
    ]
    assert "admin off" in text
    assert "auto_https off" in text


def run(*command: str | Path, ok: bool = True) -> str:
    done = subprocess.run(  # noqa: S603
        [str(part) for part in command], capture_output=True, text=True, timeout=60, check=False
    )
    assert (done.returncode == 0) is ok, done.stdout + done.stderr
    return done.stdout + done.stderr


def make(folder: Path, name: str = "pi.local", ok: bool = True) -> str:
    return run("bash", SCRIPT, folder, name, ok=ok)


def sign(folder: Path, names: str) -> Path:
    """A certificate from the authority's stolen key."""
    config = folder / "bad.cnf"
    config.write_text(f"subjectAltName = {names}\nbasicConstraints = CA:FALSE\n", encoding="utf-8")
    made = folder / "bad.crt"
    run("openssl", "req", "-new", "-key", folder / "server.key", "-subj", "/CN=x",
        "-out", folder / "bad.csr")  # fmt: skip
    run("openssl", "x509", "-req", "-in", folder / "bad.csr", "-CA", folder / "ca.crt",
        "-CAkey", folder / "ca.key", "-set_serial", "1", "-days", "1", "-extfile", config,
        "-out", made)  # fmt: skip
    return made


@needs_openssl
def test_the_server_certificate_is_one_that_apple_devices_accept(tmp_path: Path) -> None:
    make(tmp_path)
    crt = tmp_path / "server.crt"
    run("openssl", "verify", "-CAfile", tmp_path / "ca.crt", "-purpose", "sslserver",
        "-verify_hostname", "pi.local", crt)  # fmt: skip
    # At most 825 days, but well over a season away from any internet.
    run("openssl", "x509", "-in", crt, "-noout", "-checkend", str(790 * 86400))
    run("openssl", "x509", "-in", crt, "-noout", "-checkend", str(825 * 86400), ok=False)


@needs_openssl
@pytest.mark.parametrize("names", ["DNS:bank.example", "IP:192.0.2.1", "IP:2001:db8::1"])
def test_a_stolen_authority_is_no_use_for_another_site(tmp_path: Path, names: str) -> None:
    make(tmp_path)
    verify = ("openssl", "verify", "-CAfile", tmp_path / "ca.crt")
    run(*verify, sign(tmp_path, "DNS:pi.local"))
    assert "subtree violation" in run(*verify, sign(tmp_path, names), ok=False)


@needs_openssl
def test_renewing_keeps_what_the_devices_trust(tmp_path: Path) -> None:
    make(tmp_path)
    authority = (tmp_path / "ca.crt").read_bytes()
    server = (tmp_path / "server.crt").read_bytes()
    make(tmp_path)
    assert (tmp_path / "ca.crt").read_bytes() == authority
    assert (tmp_path / "server.crt").read_bytes() != server
    before = (tmp_path / "server.crt").read_bytes()
    assert "another name" in make(tmp_path, "other.local", ok=False)
    assert (tmp_path / "server.crt").read_bytes() == before


@needs_openssl
def test_the_keys_are_private_and_nothing_is_left_over(tmp_path: Path) -> None:
    make(tmp_path)
    assert {path.name for path in tmp_path.iterdir()} == {
        "ca.crt", "ca.key", "server.crt", "server.key",
    }  # fmt: skip
    for path in tmp_path.iterdir():
        assert path.stat().st_mode & 0o077 == 0, path


@needs_openssl
@pytest.mark.parametrize("name", ["pi", "PI.local", "pi.local, DNS:bank.example", "*.local"])
def test_a_name_that_is_not_one_plain_host_is_refused(tmp_path: Path, name: str) -> None:
    make(tmp_path, name, ok=False)
    assert list(tmp_path.iterdir()) == []
