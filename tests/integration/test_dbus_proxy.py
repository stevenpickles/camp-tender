"""The shipped D-Bus filter against a real bus: BlueZ can be called, systemd cannot.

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
# The Debian releases under Pi OS. They carry different versions of the proxy.
BASES = {
    "trixie": "python:3.13-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534",  # noqa: E501
    "bookworm": "python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7",  # noqa: E501
}
# dbus-fast is the version in the pinned Home Assistant image.
DOCKERFILE = """\
FROM {base}
RUN apt-get -qq update && apt-get -qq install -y --no-install-recommends dbus xdg-dbus-proxy
RUN pip install --quiet --root-user-action=ignore dbus-fast==5.2.0
"""


def proxy_command() -> list[str]:
    """Exactly what the unit runs."""
    (line,) = re.findall(r"^ExecStart=(.+)$", UNIT, re.MULTILINE)
    return shlex.split(line)


@pytest.fixture(scope="module", params=BASES)
def lab(request: pytest.FixtureRequest) -> dict[str, Any]:
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    if subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode:  # noqa: S607
        pytest.skip("the Docker daemon is not running")
    image = f"{IMAGE}:{request.param}"
    dockerfile = DOCKERFILE.format(base=BASES[request.param])
    build = ["docker", "build", "-q", "-t", image, "-"]
    subprocess.run(build, input=dockerfile, text=True, check=True, timeout=300)  # noqa: S603
    run = ["docker", "run", "--rm", "-i", "--network", "none", image, "python", "-"]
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
def test_only_bluez_can_be_called_through_the_filter(lab: dict[str, Any]) -> None:
    assert lab["proxy"] == {
        **BLUETOOTH,
        "systemd_call": False,
        "systemd_call_by_unique_name": False,
        "own_a_bluez_name": False,
        "sees_systemd": False,
        "units_started": 0,
        "signals": ["FromBluez"],
        "monitor_the_bus": False,
        # Known and accepted: the proxy cannot stop broadcasts. See ARCHITECTURE, blocker 3.
        "broadcast_reaches_others": True,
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
        "broadcast_reaches_others": True,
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
