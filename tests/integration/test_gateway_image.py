"""The gateway image, built from the shipped Dockerfile and started from the shipped Compose file.

Opt-in, because it builds and starts a container: ``pytest -m docker``. The container has no
network, so it cannot reach a CAN interface, a broker or anything else on this machine.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.docker

REPO = Path(__file__).resolve().parents[2]
# Not camp-tender:local, which is the deployed image on a Pi.
IMAGE = "camp-tender:test"
TOKEN = secrets.token_hex(32)
# Everything not named here is as shipped: user, capabilities, read-only root, environment
# and secret files.
OVERRIDE = """\
services:
  camp-tender:
    image: {image}
    container_name: {name}
    restart: "no"
    network_mode: none
    volumes: !override []
    tmpfs: ["/run/camp-tender:uid=10001,gid=10001,mode=0700"]
    healthcheck: {{interval: 1s}}
"""
REQUEST = """\
import sys, urllib.error, urllib.request
headers = {"Authorization": "Bearer " + sys.argv[2]} if len(sys.argv) > 2 else {}
request = urllib.request.Request("http://127.0.0.1:8099" + sys.argv[1], headers=headers)
try:
    with urllib.request.urlopen(request, timeout=5) as response:
        print(response.status, response.read().decode())
except urllib.error.HTTPError as error:
    print(error.code, error.read().decode())
"""


def docker(
    *args: str, timeout: float = 60, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def inspect(name: str) -> dict[str, Any]:
    done = docker("inspect", name)
    assert done.returncode == 0, done.stderr
    (container,) = json.loads(done.stdout)
    return dict(container)


def get(name: str, path: str, *token: str) -> tuple[int, Any]:
    """Ask from inside, because the container has no network."""
    done = docker("exec", name, "python", "-c", REQUEST, path, *token)
    assert done.returncode == 0, done.stderr
    status, _, body = done.stdout.partition(" ")
    return int(status), json.loads(body)


@pytest.fixture(scope="module")
def image() -> str:
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    if docker("info").returncode:
        pytest.skip("the Docker daemon is not running")
    dockerfile = str(REPO / "gateway" / "Dockerfile")
    built = docker("build", "-f", dockerfile, "-t", IMAGE, str(REPO), timeout=600)
    assert built.returncode == 0, built.stderr
    return IMAGE


@pytest.fixture
def gateway(image: str, tmp_path: Path) -> Iterator[str]:
    """The name of a running gateway that Docker reports as healthy."""
    name = f"camp-tender-test-{secrets.token_hex(4)}"
    for secret, value in (("api_token", TOKEN), ("mqtt_password", "throwaway")):
        path = tmp_path / secret
        path.write_text(value, encoding="utf-8")
        path.chmod(0o644)  # the container's user is not this one
    override = tmp_path / "override.yml"
    override.write_text(OVERRIDE.format(image=image, name=name), encoding="utf-8")
    no_env = tmp_path / "empty.env"
    no_env.touch()
    # Neither this shell nor a .env in the repository may change what is tested.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CAMP_TENDER_", "COMPOSE_"))}
    env["CAMP_TENDER_SECRETS_DIR"] = str(tmp_path)
    files = ("-f", str(REPO / "docker-compose.yml"), "-f", str(override))
    compose = ("compose", "--env-file", str(no_env), "-p", name, *files, "--profile", "can")
    up = ("up", "--detach", "--no-build", "--no-deps", "--wait", "--wait-timeout", "60")
    try:
        started = docker(*compose, *up, "camp-tender", timeout=90, env=env)
        if started.returncode:
            logs = docker("logs", name)
            pytest.fail(f"not healthy:\n{started.stderr}\n{logs.stdout}\n{logs.stderr}")
        yield name
    finally:
        # First, so that the container is gone even if Compose hangs.
        docker("rm", "-f", name)
        # Compose also creates a network, and Docker runs out of those after about 30.
        down = docker(*compose, "down", env=env)
    assert down.returncode == 0, down.stderr
    left = docker("network", "ls", "--quiet", "--filter", f"name={name}")
    assert (left.returncode, left.stdout) == (0, ""), "a network was left behind"


def test_the_image_starts_locked_down_and_serves_the_api(gateway: str) -> None:
    container = inspect(gateway)
    assert container["State"]["Health"]["Status"] == "healthy"
    # Guards this test: these come from the shipped file, not from the override.
    assert container["Config"]["User"] == "10001:10001"
    assert container["HostConfig"]["ReadonlyRootfs"] is True
    assert container["HostConfig"]["CapDrop"] == ["ALL"]
    assert container["HostConfig"]["SecurityOpt"] == ["no-new-privileges:true"]
    assert container["HostConfig"]["Privileged"] is False
    assert container["HostConfig"]["PidsLimit"] == 128
    # And these keep the test away from the host: no network, and no shared lock directory.
    assert container["HostConfig"]["NetworkMode"] == "none"
    mounts = {(mount["Destination"], mount["RW"]) for mount in container["Mounts"]}
    assert mounts == {("/run/secrets/api_token", False), ("/run/secrets/mqtt_password", False)}

    assert get(gateway, "/healthz") == (200, {"status": "ok"})
    # The web UI's files are read at startup, so an image without them would not get this far.
    page = docker("exec", gateway, "python", "-c", REQUEST, "/")
    assert page.stdout.startswith("200 <!DOCTYPE html>"), page.stderr
    assert get(gateway, "/api/v1/snapshot")[0] == 401
    # The token came from the secret file.
    status, snapshot = get(gateway, "/api/v1/snapshot", TOKEN)
    assert status == 200
    assert snapshot["commands_inhibited"] is True
    # The CAN driver did start, as shipped, and a missing can0 did not stop the gateway.
    assert "no interface named can0" in docker("logs", gateway).stderr


def test_the_health_check_fails_when_the_api_does_not_answer(gateway: str) -> None:
    kind, *check = inspect(gateway)["Config"]["Healthcheck"]["Test"]
    assert kind == "CMD"
    assert docker("exec", gateway, *check).returncode == 0
    nobody_listens = ("-e", "CAMP_TENDER_API_PORT=1")
    assert docker("exec", *nobody_listens, gateway, *check).returncode != 0


def test_the_image_holds_no_mock(gateway: str) -> None:
    """The mock's gateway can send. It must never travel with the real one."""
    find = (
        "import importlib.util as u; print(u.find_spec('mock_coach'), u.find_spec('camp_tender'))"
    )
    found = docker("exec", gateway, "python", "-c", find).stdout
    assert found.startswith("None ModuleSpec("), found


def test_docker_stop_ends_it_cleanly(gateway: str) -> None:
    """Exit code 0. Docker kills a process that ignores the signal, which gives 137."""
    assert docker("stop", gateway).returncode == 0
    state = inspect(gateway)["State"]
    assert (state["ExitCode"], state["OOMKilled"]) == (0, False), docker("logs", gateway).stderr
