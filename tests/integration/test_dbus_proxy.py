"""The shipped D-Bus filter against a real bus: Bluetooth passes, systemd does not.

Opt-in, because it builds and starts a container: ``pytest -m docker``. The services on
the bus are stand-ins; the bus, the proxy and the client library are real.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
UNIT = (REPO / "host" / "camp-tender-dbus-proxy.service").read_text(encoding="utf-8")
LAB = REPO / "tests" / "helpers" / "dbus_lab.py"
IMAGE = "camp-tender-dbus-lab"
# dbus-fast is the version in the pinned Home Assistant image. Debian is Pi OS's base.
DOCKERFILE = """\
FROM python:3.13-slim-trixie
RUN apt-get -qq update && apt-get -qq install -y --no-install-recommends dbus xdg-dbus-proxy
RUN pip install --quiet --root-user-action=ignore dbus-fast==5.2.0
"""


def proxy_command() -> list[str]:
    """Exactly what the unit runs."""
    (line,) = re.findall(r"^ExecStart=(.+)$", UNIT, re.MULTILINE)
    return shlex.split(line)


@pytest.fixture(scope="module")
def lab() -> dict[str, Any]:
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    if subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode:  # noqa: S607
        pytest.skip("the Docker daemon is not running")
    build = ["docker", "build", "-q", "-t", IMAGE, "-"]
    subprocess.run(build, input=DOCKERFILE, text=True, check=True, timeout=300)  # noqa: S603
    run = ["docker", "run", "--rm", "-i", "--network", "none", IMAGE, "python", "-"]
    done = subprocess.run(  # noqa: S603
        [*run, *proxy_command()],
        input=LAB.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        timeout=90,
    )
    for line in done.stdout.splitlines():
        if line.startswith("RESULT "):
            result: dict[str, Any] = json.loads(line.removeprefix("RESULT "))
            return result
    pytest.fail(f"the lab gave no result:\n{done.stdout}\n{done.stderr}")


BLUETOOTH = {"bluez_call": True, "bluez_fd": "fd works", "bluez_pairing": ["123456"]}


@pytest.mark.docker
def test_the_filter_passes_bluetooth_and_nothing_else(lab: dict[str, Any]) -> None:
    assert lab["proxy"] == {
        **BLUETOOTH,
        "systemd_call": False,
        "systemd_call_by_unique_name": False,
        "own_a_bluez_name": False,
        "sees_systemd": False,
        "units_started": 0,
        "signals": ["FromBluez"],
        "monitor_the_bus": False,
    }


@pytest.mark.docker
def test_without_the_filter_the_same_calls_get_through(lab: dict[str, Any]) -> None:
    """The control: it shows that the refusals above come from the proxy."""
    assert lab["host_socket"] == {
        **BLUETOOTH,
        "systemd_call": True,
        "systemd_call_by_unique_name": True,
        "own_a_bluez_name": True,
        "sees_systemd": True,
        "units_started": 2,
        "signals": ["FromBluez", "FromSystemd"],
        "monitor_the_bus": True,
    }


def test_the_unit_names_bluez_and_nothing_else() -> None:
    options = [arg for arg in proxy_command() if arg.startswith("--")]
    assert options == ["--filter", "--talk=org.bluez"]


def host_paths(compose: dict[str, Any]) -> dict[str, list[str]]:
    """The host side of every mount, per service, in either Compose syntax."""
    return {
        name: [
            v["source"] if isinstance(v, dict) else v.split(":")[0]
            for v in service.get("volumes", [])
        ]
        for name, service in compose["services"].items()
    }


def reaches_the_host_bus(path: str) -> bool:
    """True if the mount holds the host's D-Bus or systemd sockets, or a parent of them."""
    path = path.rstrip("/").replace("/var/run", "/run") or "/"
    inside = path.startswith(("/run/dbus", "/run/systemd"))
    return inside or path in {"/", "/run", "/var"}


def test_no_container_gets_the_host_bus() -> None:
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    paths = host_paths(compose)
    assert "/run/camp-tender-dbus" in paths["homeassistant"]
    assert [p for mounts in paths.values() for p in mounts if reaches_the_host_bus(p)] == []


@pytest.mark.parametrize(
    "bad",
    ["/run/dbus", "/run/dbus/system_bus_socket", "/var/run/dbus/", "/run", "/", "/run/systemd"],
)
def test_a_host_bus_mount_is_detected(bad: str) -> None:
    assert reaches_the_host_bus(bad)
