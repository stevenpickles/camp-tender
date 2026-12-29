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
    image = document["services"]["https"].pop("image")
    assert image.startswith("caddy:")
    assert document == {
        "name": "camp-tender-mock-https",
        "services": {
            "https": {
                "user": "1000:1000",
                "restart": "unless-stopped",
                "ports": ["${MOCK_HTTPS_BIND:-127.0.0.1}:8443:8443"],
                "cap_drop": ["ALL"],
                "cap_add": ["NET_BIND_SERVICE"],
                "security_opt": ["no-new-privileges:true"],
                "read_only": True,
                "tmpfs": ["/data:size=1m,mode=1777", "/config:size=1m,mode=1777"],
                "volumes": [
                    "./Caddyfile:/etc/caddy/Caddyfile:ro",
                    {
                        "type": "bind",
                        "source": "../data/mock/https/server.pem",
                        "target": "/certs/server.pem",
                        "read_only": True,
                        "bind": {"create_host_path": False},
                    },
                ],
                "networks": ["mock"],
                "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
            }
        },
        "networks": {"mock": {"name": "camp-tender-mock_default", "external": True}},
    }


def test_no_other_compose_file_can_open_the_mock() -> None:
    """Each of these has a test that lists what it may contain. A new one needs its own."""
    folder = REPO / "mock_coach"
    assert {path.name for path in folder.rglob("*.y*ml")} == {
        "docker-compose.yml",
        "docker-compose.https.yml",
    }


def test_the_proxy_passes_on_to_the_mock_gateway_alone() -> None:
    text = (REPO / "mock_coach" / "Caddyfile").read_text(encoding="utf-8")
    assert rules.active_lines(text) == [
        "{", "admin off", "auto_https off", "persist_config off",
        "servers {", "protocols h1 h2", "}", "}",
        ":8443 {", "tls /certs/server.pem /certs/server.pem", "reverse_proxy can-bus:8099", "}",
    ]  # fmt: skip


def run(*command: str | Path, ok: bool = True) -> str:
    done = subprocess.run(  # noqa: S603
        [str(part) for part in command], capture_output=True, text=True, timeout=60, check=False
    )
    assert (done.returncode == 0) is ok, done.stdout + done.stderr
    return done.stdout + done.stderr


def make(folder: Path, name: str = "pi.local", ok: bool = True) -> str:
    return run("bash", SCRIPT, folder, name, ok=ok)


def sign(folder: Path, extensions: str) -> Path:
    """A certificate from the stolen issuer's key."""
    config = folder / "bad.cnf"
    config.write_text(extensions, encoding="utf-8")
    made = folder / "bad.crt"
    run("openssl", "req", "-new", "-key", folder / "server.pem", "-subj", "/CN=x",
        "-out", folder / "bad.csr")  # fmt: skip
    run("openssl", "x509", "-req", "-in", folder / "bad.csr", "-CA", folder / "issuer.pem",
        "-CAkey", folder / "issuer.pem", "-set_serial", "1", "-days", "1", "-extfile", config,
        "-out", made)  # fmt: skip
    return made


def verify(folder: Path, certificate: Path, *more: str, ok: bool = True) -> str:
    trust = ("-CAfile", folder / "ca.crt", "-untrusted", folder / "issuer.pem")
    return run("openssl", "verify", *trust, *more, certificate, ok=ok)


@needs_openssl
def test_the_server_certificate_is_one_that_apple_devices_accept(tmp_path: Path) -> None:
    make(tmp_path)
    pem = tmp_path / "server.pem"
    verify(tmp_path, pem, "-purpose", "sslserver", "-verify_hostname", "pi.local")
    # At most 825 days, but well over a season away from any internet.
    run("openssl", "x509", "-in", pem, "-noout", "-checkend", str(790 * 86400))
    run("openssl", "x509", "-in", pem, "-noout", "-checkend", str(825 * 86400), ok=False)
    # The proxy must send the issuer too, because devices know only ca.crt.
    assert pem.read_text(encoding="utf-8").count("BEGIN CERTIFICATE") == 2


@needs_openssl
@pytest.mark.parametrize("names", ["DNS:bank.example", "IP:192.0.2.1", "IP:2001:db8::1"])
def test_a_stolen_key_is_no_use_for_another_site(tmp_path: Path, names: str) -> None:
    make(tmp_path)
    verify(tmp_path, sign(tmp_path, "subjectAltName = DNS:pi.local\n"))
    bad = sign(tmp_path, f"subjectAltName = {names}\n")
    assert "subtree violation" in verify(tmp_path, bad, ok=False)
    # A device may ignore limits on the certificate it trusts. The issuer's own must be enough.
    limits = run("openssl", "x509", "-in", tmp_path / "issuer.pem", "-noout", "-text")
    assert "Name Constraints: critical" in limits
    assert "TLS Web Server Authentication" in limits


@needs_openssl
def test_a_stolen_key_cannot_sign_mail(tmp_path: Path) -> None:
    make(tmp_path)
    bad = sign(
        tmp_path, "subjectAltName = email:a@bank.example\nextendedKeyUsage = emailProtection\n"
    )
    verify(tmp_path, bad, "-purpose", "smimesign", ok=False)


@needs_openssl
def test_renewing_keeps_what_the_devices_trust(tmp_path: Path) -> None:
    make(tmp_path)
    authority = [(tmp_path / name).read_bytes() for name in ("ca.crt", "issuer.pem")]
    first = (tmp_path / "server.pem").read_bytes()
    make(tmp_path)
    assert [(tmp_path / name).read_bytes() for name in ("ca.crt", "issuer.pem")] == authority
    second = (tmp_path / "server.pem").read_bytes()
    assert second != first
    assert "another name" in make(tmp_path, "other.local", ok=False)
    assert (tmp_path / "server.pem").read_bytes() == second


@needs_openssl
def test_the_keys_are_private_and_the_authoritys_is_gone(tmp_path: Path) -> None:
    make(tmp_path)
    assert {path.name for path in tmp_path.iterdir()} == {"ca.crt", "issuer.pem", "server.pem"}
    assert "PRIVATE" not in (tmp_path / "ca.crt").read_text(encoding="utf-8")
    for path in tmp_path.iterdir():
        assert path.stat().st_mode & 0o077 == 0, path


@needs_openssl
@pytest.mark.parametrize("lost", ["ca.crt", "issuer.pem"])
def test_half_an_authority_is_reported_and_not_replaced(tmp_path: Path, lost: str) -> None:
    make(tmp_path)
    (tmp_path / lost).unlink()
    assert "only one of" in make(tmp_path, ok=False)
    assert not (tmp_path / lost).exists()


@needs_openssl
def test_a_folder_in_the_place_of_a_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "server.pem").mkdir()
    assert "is not a file" in make(tmp_path, ok=False)


@needs_openssl
def test_a_damaged_key_says_what_openssl_said(tmp_path: Path) -> None:
    make(tmp_path)
    issuer = tmp_path / "issuer.pem"
    issuer.write_text(
        issuer.read_text(encoding="utf-8").partition("-----BEGIN PRIVATE")[0], encoding="utf-8"
    )
    before = (tmp_path / "server.pem").read_bytes()
    said = make(tmp_path, ok=False)
    assert "openssl x509 failed" in said
    assert "key" in said
    assert (tmp_path / "server.pem").read_bytes() == before


@needs_openssl
@pytest.mark.parametrize("name", ["pi", "PI.local", "pi.local, DNS:bank.example", "*.local"])
def test_a_name_that_is_not_one_plain_host_is_refused(tmp_path: Path, name: str) -> None:
    make(tmp_path, name, ok=False)
    assert list(tmp_path.iterdir()) == []
