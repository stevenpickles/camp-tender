"""Static safety rules over the whole tree, each with a sample that must trip it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import static_rules as rules

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / "gateway" / "src" / "camp_tender"
FILES = {
    path.relative_to(SOURCE).as_posix(): path.read_text(encoding="utf-8")
    for path in sorted(SOURCE.rglob("*.py"))
}
SAFETY_MODULES = {
    "api.py",
    "gatekeeper.py",
    "state_store.py",
    "protocol/ids_can_codec.py",
    "drivers/base.py",
    "drivers/ids_can.py",
    "drivers/victron_gx.py",
    "drivers/home_assistant.py",
}

type Rule = Callable[[str, str], list[str]]

SOURCE_RULES: dict[Rule, list[str]] = {
    rules.bus_sends: [
        "bus.send(frame)",
        "self._bus.send_periodic(frame, 1.0)",
        "sock.sendall(raw)",
    ],
    rules.can_openers: ["import can\nbus = can.Bus('can0')", "s = socket.socket(AF_CAN)"],
    rules.retained_publishes: [
        "await c.publish('t', b'', retain=True)",
        "await c.publish('t', b'', retain=settings.retain)",
        "opts = {'qos': 0, 'retain': True}",
    ],
    rules.subscriptions: [
        "await client.subscribe('homeassistant/status')",
        "await self._client.subscribe('camp-tender/+/set')",
        "import aiomqtt",
    ],
    rules.command_topics: [
        "payload = {'command_topic': topic}",
        "payload = {'brightness_command_topic': topic}",
        "topic = f'{prefix}/light/set'",
    ],
    rules.ble_imports: ["import bleak", "from bleak.backends import device"],
}


@pytest.mark.parametrize("rule", SOURCE_RULES, ids=lambda rule: rule.__name__)
def test_source_rule(rule: Rule) -> None:
    assert FILES
    assert [problem for name, text in FILES.items() for problem in rule(name, text)] == []


@pytest.mark.parametrize(
    ("rule", "bad"),
    [(rule, bad) for rule, samples in SOURCE_RULES.items() for bad in samples],
)
def test_source_rule_detects_a_violation(rule: Rule, bad: str) -> None:
    assert rule("api.py", bad)


def test_the_home_assistant_driver_only_reads_one_topic() -> None:
    assert rules.ha_driver_problems(FILES[rules.HA_DRIVER]) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("subscribe(READINGS_TOPIC", "subscribe('#'"),
        ('"camp-tender-ha/readings"', '"camp-tender-ha/#"'),
        ("self._set_link(True)", "self._set_link(True)\n                await client.publish('x')"),
        ("self._set_link(True)", "await client.subscribe('y')"),
    ],
)
def test_a_wider_home_assistant_driver_is_detected(old: str, new: str) -> None:
    source = FILES[rules.HA_DRIVER]
    assert old in source, "the file changed: update this sample"
    assert rules.ha_driver_problems(source.replace(old, new, 1))


def test_the_can_driver_redeems_before_it_sends() -> None:
    source = FILES[rules.CAN_DRIVER]
    assert ".redeem(" in source
    assert ".send(" in source
    assert rules.unredeemed_sends(source) == []


@pytest.mark.parametrize(
    "bad",
    [
        "def f(self, frame):\n    self._bus.send(frame)",
        "def f(self, c):\n    self._bus.send(c)\n    self.gate.redeem(c)",
        "async def f(self, c):\n    await x.to_thread(lambda: self._bus.send(c))",
        "def read_link(self, frame):\n    self._bus.send(frame)  # AF_NETLINK",
        "def f(raw):\n    x = AF_NETLINK\n    with socket.socket(AF_CAN) as netlink:\n"
        "        netlink.send(raw)",
    ],
)
def test_unredeemed_send_is_detected(bad: str) -> None:
    assert rules.unredeemed_sends(bad)


def test_safety_modules_never_read_the_wall_clock() -> None:
    assert set(FILES) >= SAFETY_MODULES, "a safety module was renamed: update this list"
    assert [p for name in SAFETY_MODULES for p in rules.wall_clock(name, FILES[name])] == []


@pytest.mark.parametrize(
    "bad",
    [
        "import time\nnow = time.time()",
        "import time\nclock = time.time",
        "from time import time",
        "import datetime\ndatetime.datetime.now()",
        "from datetime import datetime, UTC\ndatetime.now(UTC)",
        "time.time_ns()",
    ],
)
def test_wall_clock_is_detected(bad: str) -> None:
    assert rules.wall_clock("gatekeeper.py", bad)
    assert not rules.wall_clock("gatekeeper.py", "import time\nnow = time.monotonic()")


def test_missing_readings_never_default_to_zero() -> None:
    """Not in the gateway, nor in the scripts and the bench harness that judge the hardware."""
    python = dict(FILES)
    shell = {}
    for folder in ("scripts", "tests/hil"):
        for path in sorted((REPO / folder).rglob("*")):
            name = path.relative_to(REPO).as_posix()
            if path.suffix == ".py":
                python[name] = path.read_text(encoding="utf-8")
            elif path.suffix == ".sh":
                shell[name] = path.read_text(encoding="utf-8")
    assert {"scripts/ha_entity_audit.py", "tests/hil/kvaser_harness.py"} <= set(python)
    assert "scripts/can0_listen_only.sh" in shell
    found = [p for name, text in python.items() for p in rules.zero_defaults(name, text)]
    found += [p for name, text in shell.items() for p in rules.shell_zero_defaults(name, text)]
    # Counts the pairs in each clock-offset bin when aligning two traces. No votes really is
    # zero votes.
    assert found == ["cli.py: votes.get(b + 1, 0)"]


@pytest.mark.parametrize("bad", ["x = reading or 0", "x = data.get('value', 0.0)"])
def test_zero_default_is_detected(bad: str) -> None:
    assert rules.zero_defaults("drivers/victron_gx.py", bad)
    assert not rules.zero_defaults("drivers/victron_gx.py", "x = data.get('value')")


@pytest.mark.parametrize(
    "bad",
    [
        'restart="${restart_ms:-0}"',
        "jq '.restart_ms // 0'",
        'print(info.get("restart_ms", 0))',
        "value = reading or 0",
        "n=$(cat /sys/x || echo 0)",
    ],
)
def test_zero_default_in_a_script_is_detected(bad: str) -> None:
    assert rules.shell_zero_defaults("scripts/x.sh", bad)
    assert not rules.shell_zero_defaults("scripts/x.sh", f"# {bad}")


# --- Compose ---


def test_compose_is_unprivileged_and_pinned() -> None:
    text = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert rules.compose_problems(text) == []


PINNED = "image: 'a/b:1.2.3@sha256:00'"


@pytest.mark.parametrize(
    "service",
    [
        f"{{{PINNED}, privileged: true}}",
        f"{{{PINNED}, privileged: false}}",
        f"{{{PINNED}, cap_add: [NET_ADMIN]}}",
        f"{{{PINNED}, cap_add: [CAP_NET_ADMIN]}}",
        f"{{{PINNED}, environment: {{API_TOKEN: hunter2}}}}",
        f"{{{PINNED}, environment: ['MQTT_PASSWORD=hunter2']}}",
        "{image: 'a/b:latest@sha256:00'}",
        "{image: 'a/b'}",
        "{image: 'registry:5000/b'}",
        "{image: 'a/b:1.2.3'}",
    ],
)
def test_bad_compose_is_detected(service: str) -> None:
    assert rules.compose_problems(f"services: {{x: {service}}}")
    good = f"services: {{x: {{{PINNED}, environment: {{TOKEN_FILE: /run/x}}}}}}"
    assert rules.compose_problems(good) == []


# --- host units and scripts ---


def host_files() -> dict[str, str]:
    found = {}
    for folder in ("host", "scripts"):
        for path in sorted((REPO / folder).rglob("*")):
            if path.is_file() and path.suffix not in {".pyc", ".md"}:
                found[path.relative_to(REPO).as_posix()] = path.read_text(encoding="utf-8")
    return found


def test_nothing_turns_one_shot_on() -> None:
    files = host_files()
    assert any(name.startswith("host/") for name in files), "nothing to check"
    assert [p for name, text in files.items() for p in rules.one_shot(name, text)] == []


def test_one_shot_detection_ignores_comments() -> None:
    assert rules.one_shot("x", "ip link set can0 type can bitrate 250000 one-shot on")
    assert rules.one_shot("x", "ip link set can0 type can \\\n    one-shot   on")
    assert not rules.one_shot("x", "# mcp251x rejects one-shot on")
    assert not rules.one_shot("x", "ip link set can0 up  # never one-shot on")


UNIT = REPO / "host" / "camp-tender-can0.service"
SCRIPT = REPO / "scripts" / "can0_listen_only.sh"
UDEV = REPO / "host" / "99-can-spi.rules"


def test_can0_unit_and_udev_rule_name_the_same_device() -> None:
    unit, udev = UNIT.read_text(encoding="utf-8"), UDEV.read_text(encoding="utf-8")
    assert rules.can0_device_problems(unit, udev) == []


@pytest.mark.parametrize(
    ("where", "old", "new"),
    [
        (UNIT, "CAN0_SPI_DEVICE=spi0.0", "CAN0_SPI_DEVICE=spi0.1"),
        (UDEV, 'KERNELS=="spi0.0", NAME="can0"', 'KERNELS=="spi0.1", NAME="can0"'),
        (UDEV, 'KERNELS=="spi0.0", NAME="can0"', '# KERNELS=="spi0.0", NAME="can0"'),
        (UNIT, "Environment=CAN0_SPI_DEVICE=spi0.0", "# Environment=CAN0_SPI_DEVICE=spi0.0"),
        (UDEV, 'KERNELS=="spi0.1", NAME="can1"', 'KERNELS=="spi0.0", NAME="can1"'),
    ],
)
def test_can0_device_drift_is_detected(where: Path, old: str, new: str) -> None:
    texts = {path: path.read_text(encoding="utf-8") for path in (UNIT, UDEV)}
    assert old in texts[where], "the file changed: update this sample"
    texts[where] = texts[where].replace(old, new)
    assert rules.can0_device_problems(texts[UNIT], texts[UDEV])


def test_can0_service_configures_listen_only_or_fails() -> None:
    """The unit runs an installed copy of the script, so the checks follow it there."""
    unit = UNIT.read_text(encoding="utf-8")
    assert "scripts/can0_listen_only.sh /usr/local/sbin/camp-tender-can0" in unit
    assert rules.can_service_problems(unit, SCRIPT.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("where", "old", "new"),
    [
        (SCRIPT, "    listen-only on", "    listen-only off"),
        (SCRIPT, "    listen-only on", "   "),
        (SCRIPT, "readonly BITRATE=250000", "readonly BITRATE=500000"),
        (SCRIPT, 'bitrate "$BITRATE" restart-ms 0', 'bitrate "$BITRATE" restart-ms 100'),
        (SCRIPT, 'bitrate "$BITRATE" restart-ms 0', 'bitrate "$BITRATE"'),
        (SCRIPT, '|| fail "cannot configure $IFACE"', "|| true"),
        (SCRIPT, '|| fail "cannot bring $IFACE up"', "|| echo failed"),
        (SCRIPT, "    exit 1\n}", "    exit 0\n}"),
        (SCRIPT, "set -euo pipefail", "set -u"),
        (
            SCRIPT,
            '[ -n "${CAN0_SPI_DEVICE:-}" ] || fail',
            '[ -n "${CAN0_SPI_DEVICE:-}" ] || exit 0 #',
        ),
        (
            SCRIPT,
            '[ -n "${CAN0_SPI_DEVICE:-}" ] || fail',
            '# [ -n "${CAN0_SPI_DEVICE:-}" ] || fail',
        ),
        (SCRIPT, '    "txqlen": 1,\n', ""),
        (SCRIPT, '"txqlen": link.get("txqlen"),', '"txqlen": 1,'),
        (SCRIPT, '    || fail "$IFACE is on', '    || echo "$IFACE is on'),
        (SCRIPT, '[ "$actual" = "$CAN0_SPI_DEVICE" ]', "true"),
        (
            SCRIPT,
            'actual=$(basename "$(readlink -f "/sys/class/net/$IFACE/device")")',
            "actual=$CAN0_SPI_DEVICE",
        ),
        (UNIT, "Environment=CAN0_SPI_DEVICE=", "# Environment=CAN0_SPI_DEVICE="),
        (UNIT, "ExecStart=/usr", "ExecStart=-/usr"),
        (UNIT, "Type=oneshot", "Type=oneshot\nSuccessExitStatus=1"),
    ],
)
def test_weakened_can0_setup_is_detected(where: Path, old: str, new: str) -> None:
    texts = {path: path.read_text(encoding="utf-8") for path in (UNIT, SCRIPT)}
    assert old in texts[where], "the file changed: update this sample"
    texts[where] = texts[where].replace(old, new)
    assert rules.can_service_problems(texts[UNIT], texts[SCRIPT])
