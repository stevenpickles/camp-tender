"""Architecture rules checked by reading the source, not by running it.

Each rule takes text and returns violations, so tests can also feed it a bad sample and
prove that it would notice.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Iterator
from typing import Any

import yaml

CAN_DRIVER = "drivers/ids_can.py"
GX_DRIVER = "drivers/victron_gx.py"
HA_DRIVER = "drivers/home_assistant.py"
MQTT_MODULES = {"mqtt_pub.py", GX_DRIVER, HA_DRIVER, "main.py"}

SEND_CALLS = {"send", "send_periodic", "sendall", "sendmsg", "sendto"}
BLE_MODULES = {"bleak", "bless", "bluepy", "bluetooth", "dbus", "dbus_fast", "gatt", "pygatt"}
WALL_CLOCK = {
    ("time", "time"),
    ("time", "time_ns"),
    ("time", "localtime"),
    ("time", "gmtime"),
    ("datetime", "now"),
    ("datetime", "utcnow"),
    ("datetime", "today"),
    ("date", "today"),
}


def _calls(tree: ast.AST) -> Iterator[tuple[ast.Call, str, str]]:
    """Every ``receiver.name(...)`` call, with the last part of the receiver."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            yield node, ast.unparse(node.func.value).split(".")[-1], node.func.attr


def _imports(tree: ast.AST) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.lineno, node.module.split(".")[0]


def bus_sends(name: str, source: str) -> list[str]:
    """Only the IDS-CAN driver may put anything on a bus or a raw socket."""
    if name == CAN_DRIVER:
        return []
    return [
        f"{name}:{node.lineno} calls .{attr}()"
        for node, _, attr in _calls(ast.parse(source))
        if attr in SEND_CALLS
    ]


def unredeemed_sends(source: str) -> list[str]:
    """In the CAN driver, a function that sends must redeem first.

    The adapter method that implements ``CanBus.send`` is exempt: it is what gets called. So is
    a socket named ``netlink`` in a function that opens AF_NETLINK and no CAN socket: that asks
    the kernel about the link and cannot reach the bus.
    """
    found = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if function.name in SEND_CALLS:
            continue
        text = ast.unparse(function)
        asks_kernel = "AF_NETLINK" in text and not re.search(r"[AP]F_CAN|can\.", text)
        calls = [
            (node.lineno, attr)
            for node, receiver, attr in _calls(function)
            if not (asks_kernel and receiver == "netlink")
        ]
        for line, attr in calls:
            if attr in SEND_CALLS and not any(a == "redeem" and at <= line for at, a in calls):
                found.append(f"{function.name}:{line} sends without redeeming")
    return found


def can_openers(name: str, source: str) -> list[str]:
    """One place opens the CAN interface, so one place holds the lock."""
    if name == CAN_DRIVER:
        return []
    return [
        f"{name}:{node.lineno} opens a bus with {receiver}.{attr}()"
        for node, receiver, attr in _calls(ast.parse(source))
        if (receiver, attr) in {("can", "Bus"), ("can", "ThreadSafeBus"), ("socket", "socket")}
        or attr == "SocketcanBus"
    ]


def retained_publishes(name: str, source: str) -> list[str]:
    """``retain`` may only ever be the literal False, in a call or in an options dict.

    Handing a received message's own flag to a handler is reading, not publishing.
    """
    values: list[ast.expr] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            values += [
                keyword.value
                for keyword in node.keywords
                if keyword.arg == "retain" and called != "handle_message"
            ]
        elif isinstance(node, ast.Dict):
            values += [
                item
                for key, item in zip(node.keys, node.values, strict=True)
                if isinstance(key, ast.Constant) and key.value == "retain"
            ]
    return [
        f"{name}:{value.lineno} retain={ast.unparse(value)}"
        for value in values
        if not (isinstance(value, ast.Constant) and value.value is False)
    ]


def subscriptions(name: str, source: str) -> list[str]:
    """Only two drivers may subscribe to MQTT. The in-process store feed is not MQTT."""
    if name in {GX_DRIVER, HA_DRIVER}:
        return []
    tree = ast.parse(source)
    found = [
        f"{name}:{node.lineno} subscribes through {receiver}"
        for node, receiver, attr in _calls(tree)
        if attr in {"subscribe", "message_callback_add"} and receiver.lstrip("_") != "store"
    ]
    if name not in MQTT_MODULES:
        found += [
            f"{name}:{line} imports {module}"
            for line, module in _imports(tree)
            if module in {"aiomqtt", "paho"}
        ]
    return found


def mock_gateway_problems(source: str) -> list[str]:
    """The mock's gateway may only swap parts in. The path between them stays the real one."""
    found = bus_sends("mock", source) + unredeemed_sends(source)
    tree = ast.parse(source)
    openers = can_openers("mock", source)
    calls = [ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)]
    if openers or calls.count("SocketCanBus") != 1:
        found.append(f"opens a bus itself: {openers}")
    names = {"MOCK_GATEWAY_ADDRESS", "DEVICE_CLASSES", "ALLOWLIST", "_light"}
    for statement in tree.body:
        match statement:
            case ast.Import() | ast.ImportFrom() | ast.ClassDef() | ast.Expr(ast.Constant()):
                continue  # classes are checked below
            case ast.Assign([ast.Name(name)]) | ast.FunctionDef(name) if name in names:
                continue
            case ast.If() if ast.unparse(statement) == (
                "if __name__ == '__main__':\n    main.run(MockGateway)"
            ):
                continue
        found.append(f"line {statement.lineno} is not a known part")
    allowed = {
        "MockLightEncoder": {"encode"},
        "MockGateway": {"__init__", "_make_inventory", "_make_can", "_open_bus"},
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            methods = {f.name for f in node.body if isinstance(f, ast.FunctionDef)}
            extra = methods - allowed.get(node.name, set())
            rest = [
                ast.unparse(part)
                for part in node.body
                if not isinstance(part, ast.FunctionDef)
                and not (isinstance(part, ast.Expr) and isinstance(part.value, ast.Constant))
            ]
            if node.name not in allowed or extra or rest not in ([], ["mock = True"]):
                found.append(f"class {node.name} has more than parts: {sorted(extra)} {rest}")
    return found


def ha_driver_problems(source: str) -> list[str]:
    """Home Assistant's driver reads one fixed topic and has no way to publish."""
    calls = [(node, attr) for node, _, attr in _calls(ast.parse(source))]
    found = [f"line {n.lineno} calls .{attr}()" for n, attr in calls if attr.startswith("publish")]
    topics = [ast.unparse(n.args[0]) for n, attr in calls if attr == "subscribe" and n.args]
    if topics != ["READINGS_TOPIC"]:
        found.append(f"subscribes to {topics}")
    if not re.search(r'^READINGS_TOPIC = "camp-tender-ha/readings"$', source, re.MULTILINE):
        found.append("the topic is not the one that the broker allows")
    return found


def command_topics(name: str, source: str) -> list[str]:
    """No discovery payload or topic may offer Home Assistant something to command."""
    return [
        f"{name}:{node.lineno} mentions {node.value!r}"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.search(r"(^|_)(command_topic|cmd_t)$|/(set|command|cmd)$", node.value)
    ]


def wall_clock(name: str, source: str) -> list[str]:
    tree = ast.parse(source)
    found = [
        f"{name}:{node.lineno} reads {ast.unparse(node)}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and (ast.unparse(node.value).split(".")[-1], node.attr) in WALL_CLOCK
    ]
    found += [
        f"{name}:{node.lineno} imports time.{alias.name}"
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "time"
        for alias in node.names
        if ("time", alias.name) in WALL_CLOCK
    ]
    return found


def ble_imports(name: str, source: str) -> list[str]:
    return [
        f"{name}:{line} imports {module}"
        for line, module in _imports(ast.parse(source))
        if module in BLE_MODULES
    ]


def zero_defaults(name: str, source: str) -> list[str]:
    """``reading or 0`` and ``data.get(key, 0)`` turn a missing sensor into a real zero."""

    def zero(node: ast.expr) -> bool:
        return (
            isinstance(node, ast.Constant) and type(node.value) in (int, float) and not node.value
        )

    found = []
    for node in ast.walk(ast.parse(source)):
        or_zero = (
            isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and zero(node.values[-1])
        )
        get_zero = (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and len(node.args) == 2
            and zero(node.args[1])
        )
        if or_zero or get_zero:
            found.append(f"{name}: {ast.unparse(node)}")
    return found


def shell_zero_defaults(name: str, text: str) -> list[str]:
    """The same in shell, in jq, and in Python written inside a shell script."""
    pattern = r"\$\{\w+:?[-=]0\}|//\s*0\b|\bor 0\b|\.get\([^()]*,\s*0(\.0*)?\)|\|\| echo \"?0\b"
    return [f"{name}: {line}" for line in active_lines(text) if re.search(pattern, line)]


def compose_problems(text: str) -> list[str]:
    document: dict[str, Any] = yaml.safe_load(text)
    found = []
    for name, service in document["services"].items():
        if "privileged" in service:
            found.append(f"{name}: privileged")
        capabilities = {str(cap).upper().removeprefix("CAP_") for cap in service.get("cap_add", [])}
        for cap in sorted(capabilities & {"ALL", "NET_ADMIN", "NET_RAW", "SYS_ADMIN"}):
            found.append(f"{name}: cap_add {cap}")
        image = str(service.get("image", ""))
        if "build" not in service:
            tag = image.partition("@")[0].rpartition("/")[2].partition(":")[2]
            if not re.search(r"\d", tag):
                found.append(f"{name}: image {image!r} is not pinned to a version")
            if "@sha256:" not in image:
                found.append(f"{name}: image {image!r} has no digest")
        environment = service.get("environment") or {}
        if isinstance(environment, list):
            environment = dict(str(item).partition("=")[::2] for item in environment)
        for key, value in environment.items():
            if re.search(r"(TOKEN|PASSWORD|SECRET)$", str(key)) and value:
                found.append(f"{name}: {key} has a value in the file")
    return found


def active_lines(text: str) -> list[str]:
    """Lines of a unit file or shell script, with comments dropped and continuations joined."""
    uncommented = "\n".join(re.sub(r"(^|\s)#.*", "", line) for line in text.splitlines())
    joined = re.sub(r"\\\n\s*", " ", uncommented)
    return [line.strip() for line in joined.splitlines() if line.strip()]


def one_shot(name: str, text: str) -> list[str]:
    """The mainline mcp251x driver rejects one-shot, so asking for it stops the link coming up."""
    return [
        f"{name}: {line}"
        for line in active_lines(text)
        if re.search(r"\bone-shot\s+[\"']?on\b", line)
    ]


def can_service_problems(unit: str, script: str) -> list[str]:
    """The can0 unit runs a script. Between them they must set the safe mode or fail."""
    found = []
    starts = [line for line in active_lines(unit) if line.startswith("ExecStart=")]
    if starts != ["ExecStart=/usr/local/sbin/camp-tender-can0"]:
        # A leading "-" would make systemd ignore the failure.
        found.append(f"unexpected {starts}")
    if re.search(r"^(SuccessExitStatus|Restart)=", "\n".join(active_lines(unit)), re.MULTILINE):
        found.append("the unit hides or retries a failure")

    lines = active_lines(script)
    constants = dict(re.findall(r"^readonly (\w+)=(\w+)$", "\n".join(lines), re.MULTILINE))
    lines = [re.sub(r'"?\$(\w+)"?', lambda m: constants.get(m[1], m[0]), line) for line in lines]
    if not any(re.match(r"set -\w*e", line) for line in lines):
        found.append("the script goes on after an error")
    links = [line for line in lines if re.search(r"(^|/)ip link set\b", line)]
    configured = [line for line in links if re.search(r"\btype\s+can\b", line)]
    if not configured:
        found.append("no `ip link set ... type can` configuration")
    for wanted in (r"\bbitrate 250000\b", r"\blisten-only on\b", r"\brestart-ms 0\b"):
        if not all(re.search(wanted, line) for line in configured):
            found.append(f"missing {wanted}")
    # `fail` prints, takes the link down and exits 1. Any other fallback carries on.
    found += [
        f"failure is masked: {line}"
        for line in links
        if re.search(r"\|\|(?! fail )|;\s*(true|exit 0)", line)
    ]
    if not re.search(r"^Environment=CAN0_SPI_DEVICE=\S", "\n".join(active_lines(unit)), re.M):
        found.append("the unit does not set CAN0_SPI_DEVICE")
    joined = "\n".join(active_lines(script))
    spi = (
        (r'^\[ -n "\$\{CAN0_SPI_DEVICE:-\}" \]\s+\|\|\s+fail ', "CAN0_SPI_DEVICE is not required"),
        (
            r'^\[ "\$actual" = "\$CAN0_SPI_DEVICE" \]\s+\|\|\s+fail ',
            "SPI device not compared",
        ),
        (r'^"txqlen": link\.get\("txqlen"\),$', "the queue length is not read back"),
        (r'^"txqlen": 1,$', "the queue length is not required to be 1"),
        (
            r'^actual=\$\(basename "\$\(readlink -f "/sys/class/net/\$IFACE/device"\)"\)$',
            "can0's SPI device is not read from sysfs",
        ),
    )
    found += [problem for rule, problem in spi if not re.search(rule, joined, re.MULTILINE)]
    body = re.search(r"^fail\(\) \{\n(.*?)^\}", script, re.MULTILINE | re.DOTALL)
    if body is None or active_lines(body[1])[-1] != "exit 1":
        found.append("fail() does not end in a non-zero exit")
    return found


def can0_device_problems(unit: str, udev: str) -> list[str]:
    """The can0 unit and the udev rule must name the same SPI device for can0.

    If they drift apart, udev pins can0 to one controller and the unit refuses it, so
    can0 never comes up. It only checks that they agree: if both name the wrong
    controller, it passes. Only the connector test in M1 B1 catches that.
    """
    found = []
    env = re.findall(r"^Environment=CAN0_SPI_DEVICE=(\S+)$", "\n".join(active_lines(unit)), re.M)
    names = re.findall(r'KERNELS=="([^"]+)",\s*NAME="can0"$', "\n".join(active_lines(udev)), re.M)
    if len(env) != 1:
        found.append(f"the unit sets CAN0_SPI_DEVICE {len(env)} times")
    if len(names) != 1:
        found.append(f"the udev rule names can0 {len(names)} times")
    if len(env) == 1 and len(names) == 1 and env[0] != names[0]:
        found.append(f"the unit says {env[0]}, the udev rule says {names[0]}")
    others = re.findall(r'KERNELS=="([^"]+)",\s*NAME="can1"$', "\n".join(active_lines(udev)), re.M)
    if names and names[0] in others:
        found.append(f"the udev rule puts can0 and can1 on {names[0]}")
    return found


MOCK_SERVICE_KEYS = {
    "build", "cap_add", "cap_drop", "command", "depends_on", "entrypoint", "environment",
    "healthcheck", "image", "init", "logging", "network_mode", "ports", "pull_policy",
    "read_only", "restart", "secrets", "security_opt", "stop_grace_period", "tmpfs", "user",
    "volumes", "working_dir",
}  # fmt: skip
MOCK_CAPABILITIES = {
    "can-bus": {"NET_ADMIN"},
    "homeassistant": {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"},
}
MOCK_PORTS = {"can-bus": ["127.0.0.1:18099:8099"], "homeassistant": ["127.0.0.1:18123:8123"]}
MOCK_ENVIRONMENT = {
    "MOCK_BROKER": "broker",
    "MOCK_CAN": "vcan0",
    "CAMP_TENDER_CAN_INTERFACE": "vcan0",
    "CAMP_TENDER_MQTT_HOST": "broker",
    "CAMP_TENDER_GX_HOST": "broker",
}
MOCK_VARIABLES = {"${MOCK_SPEED:-60}", "${TZ:-Etc/UTC}"}


def mock_compose_problems(text: str) -> list[str]:
    """The mock stack must not be able to reach the real one, whatever its code does.

    Its pretend nodes send on a CAN bus, and so does its gateway. Sharing no namespace with
    the host is what makes that bus certain not to be can0. This lists what may be
    there and refuses the rest, so a Compose feature nobody thought of fails too.
    """
    document: dict[str, Any] = yaml.safe_load(text)
    found = [
        f"top level: {key}"
        for key in document
        if key not in {"name", "services", "secrets"} and not str(key).startswith("x-")
    ]
    if document.get("name") != "camp-tender-mock":
        found.append("the project does not have its own name")
    # Compose fills these in after this check has read the file, so a path could change.
    found += [
        f"variable in {value!r}"
        for value in _strings(document)
        if "$" in value and value not in MOCK_VARIABLES
    ]
    for name, secret in document.get("secrets", {}).items():
        if set(secret) != {"file"} or not _in_the_mocks_folders(secret["file"]):
            found.append(f"secret {name}: {secret}")
    for name, service in document["services"].items():
        found += [f"{name}: {key}" for key in service if key not in MOCK_SERVICE_KEYS]
        own_build = {"context": "..", "dockerfile": "gateway/Dockerfile"}
        if service.get("build", own_build) != own_build:
            found.append(f"{name}: build {service['build']}")
        # Home Assistant cannot run read-only.
        if name != "homeassistant" and service.get("read_only") is not True:
            found.append(f"{name}: not read_only")
        if service.get("cap_drop") != ["ALL"]:
            found.append(f"{name}: cap_drop is not ALL")
        if service.get("security_opt") != ["no-new-privileges:true"]:
            found.append(f"{name}: security_opt {service.get('security_opt')}")
        extra = set(service.get("cap_add", [])) - MOCK_CAPABILITIES.get(name, set())
        if extra:
            found.append(f"{name}: cap_add {sorted(extra)}")
        if service.get("network_mode", "service:can-bus") != "service:can-bus":
            found.append(f"{name}: network_mode {service['network_mode']}")
        if service.get("ports", []) != MOCK_PORTS.get(name, []):
            found.append(f"{name}: ports {service.get('ports')}")
        for volume in service.get("volumes", []):
            if not isinstance(volume, str) or not _in_the_mocks_folders(volume.partition(":")[0]):
                found.append(f"{name}: volume {volume}")
            elif not volume.endswith(":ro") and not _in_the_mocks_folders(
                volume.partition(":")[0], ("data/mock",)
            ):
                found.append(f"{name}: can write to {volume}")
        environment = service.get("environment", {})
        if not isinstance(environment, dict):
            found.append(f"{name}: environment is not a mapping")
            continue
        for key, wanted in MOCK_ENVIRONMENT.items():
            if environment.get(key, wanted) != wanted:
                found.append(f"{name}: environment {key}={environment[key]}")
        image = str(service.get("image", ""))
        if image != "camp-tender:mock" and "@sha256:" not in image:
            found.append(f"{name}: image {image!r} has no digest")
    return found


def _strings(value: object) -> Iterator[str]:
    """Every string in a parsed document, keys included."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


def _in_the_mocks_folders(
    source: str, folders: tuple[str, ...] = ("mock_coach", "configs/homeassistant", "data/mock")
) -> bool:
    """Whether a path in mock_coach/docker-compose.yml really ends up in one of ``folders``."""
    if not source.startswith(("./", "../")):
        return False
    path = posixpath.normpath(posixpath.join("mock_coach", source))
    return any(path == folder or path.startswith(folder + "/") for folder in folders)


def web_problems(name: str, text: str) -> list[str]:
    """The web UI stays on this gateway, and nothing it receives can become markup or code."""
    rules = {
        r"(?:https?|wss?):?//(?!www\.w3\.org/2000/svg\b)[\w.]": "names another host",
        r"""["'(=]//\w""": "names another host",
        r"@import": "loads another style sheet",
        r"\b(?:inner|outer)HTML\b|insertAdjacentHTML|setHTML": "makes markup",
        r"createContextualFragment|\bDOMParser\b|document\.write|\bsrcdoc\b": "makes markup",
        r"\beval\(|\bnew Function\b|\bjavascript:|\bimport\(": "makes code",
        r"Math\.random\(\)": "is not random enough for an ID",
    }
    if name.endswith((".html", ".svg")):
        rules |= {
            r"<script(?![^>]*\ssrc=)": "has an inline script",
            r"<style|\sstyle=": "has an inline style",
            r"\son\w+\s*=": "has an inline handler",
        }
    return [
        f"{name}:{text.count(chr(10), 0, match.start()) + 1} {problem}: {match.group()!r}"
        for pattern, problem in rules.items()
        for match in re.finditer(pattern, text, re.IGNORECASE)
    ]
