"""Runs inside a throwaway container, not under pytest: see test_dbus_proxy.py.

Starts a private bus with a stand-in BlueZ and a stand-in systemd, runs the given proxy
command, and makes the same calls directly and through the proxy. Prints one JSON line.
"""
# ruff: noqa: F821 - D-Bus signatures are string annotations

import asyncio
import contextlib
import json
import os
import socket as socketlib
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from dbus_fast import Message, MessageType
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, method, signal

HOST_SOCKET = Path("/run/dbus/system_bus_socket")
PROXY_SOCKET = Path("/run/camp-tender-dbus/system_bus_socket")
# Allows everything, so that a refusal can only have come from the proxy.
BUS_CONFIG = f"""<busconfig><type>system</type><listen>unix:path={HOST_SOCKET}</listen>
<auth>EXTERNAL</auth><policy context="default"><allow send_destination="*" eavesdrop="true"/>
<allow eavesdrop="true"/><allow own="*"/></policy></busconfig>"""

BLUEZ = ("org.bluez", "/org/bluez", "org.bluez.Test")
SYSTEMD = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.Test")
DBUS = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")


class Bluez(ServiceInterface):
    def __init__(self, bus: Any) -> None:
        super().__init__(BLUEZ[2])
        self.bus = bus

    @method()
    def Ping(self) -> "s":
        return "bluez"

    @method()
    def OpenFd(self) -> "h":
        """BlueZ hands out file descriptors for notifications."""
        read, write = os.pipe()
        os.write(write, b"fd works")
        os.close(write)
        return read

    @method()
    async def PairWith(self, agent: "s") -> "s":
        """Call back into the client, as BlueZ does while pairing."""
        reply = await self.bus.call(
            Message(
                destination=agent,
                path="/agent",
                interface="org.bluez.Agent1",
                member="RequestPasskey",
                signature="o",
                body=["/device"],
            )
        )
        return str(reply.body[0])

    @method()
    def Emit(self) -> None:
        self.FromBluez()

    @signal()
    def FromBluez(self) -> "s":
        return "seen"


class Agent(ServiceInterface):
    def __init__(self) -> None:
        super().__init__("org.bluez.Agent1")

    @method()
    def RequestPasskey(self, device: "o") -> "u":
        return 123456


class Systemd(ServiceInterface):
    def __init__(self) -> None:
        super().__init__(SYSTEMD[2])
        self.started = 0

    @method()
    def StartUnit(self) -> None:
        self.started += 1

    @method()
    def Emit(self) -> None:
        self.FromSystemd()

    @signal()
    def FromSystemd(self) -> "s":
        return "seen"


async def ask(
    bus: Any, target: tuple[str, str, str], member: str, sig: str = "", *body: Any
) -> Any:
    destination, path, interface = target
    message = Message(
        destination=destination,
        path=path,
        interface=interface,
        member=member,
        signature=sig,
        body=list(body),
    )
    return await asyncio.wait_for(bus.call(message), 5)


async def allowed(*args: Any) -> bool:
    return (await ask(*args)).message_type is not MessageType.ERROR


async def connect(socket: Path) -> Any:
    return await MessageBus(bus_address=f"unix:path={socket}", negotiate_unix_fd=True).connect()


async def probe(socket: Path, systemd: Systemd, systemd_unique: str) -> dict[str, Any]:
    bus = await connect(socket)
    signals: list[str] = []
    bus.add_message_handler(
        lambda m: signals.append(m.member) if m.message_type is MessageType.SIGNAL else None
    )
    bus.export("/agent", Agent())
    await ask(bus, DBUS, "AddMatch", "s", "type='signal'")
    before = systemd.started
    fd = await ask(bus, BLUEZ, "OpenFd")
    result: dict[str, Any] = {
        "bluez_call": await allowed(bus, BLUEZ, "Ping"),
        "bluez_fd": os.read(fd.unix_fds[0], 20).decode(),
        "bluez_pairing": (await ask(bus, BLUEZ, "PairWith", "s", bus.unique_name)).body,
        "systemd_call": await allowed(bus, SYSTEMD, "StartUnit"),
        # A filter on names alone could be walked around with the connection's own number.
        "systemd_call_by_unique_name": await allowed(
            bus, (systemd_unique, *SYSTEMD[1:]), "StartUnit"
        ),
        "own_a_bluez_name": await allowed(bus, DBUS, "RequestName", "su", "org.bluez.fake", 0),
        "sees_systemd": await allowed(bus, DBUS, "GetNameOwner", "s", SYSTEMD[0]),
    }
    result["units_started"] = systemd.started - before
    outsider = await connect(HOST_SOCKET)
    # systemd first: once BlueZ's signal is here, systemd's would have been too.
    await ask(outsider, SYSTEMD, "Emit")
    await ask(outsider, BLUEZ, "Emit")
    # Signals keep their order, so this reply also means every earlier signal has arrived.
    await ask(bus, BLUEZ, "Ping")
    heard: list[str] = []
    outsider.add_message_handler(lambda m: heard.append(m.member))
    await ask(outsider, DBUS, "AddMatch", "s", "type='signal'")
    await bus.send(Message.new_signal("/any", "org.example.Any", "Broadcast"))
    await ask(bus, BLUEZ, "Ping")
    await ask(outsider, BLUEZ, "Ping")
    result["broadcast_reaches_others"] = "Broadcast" in heard
    result["signals"] = sorted(s for s in signals if s.startswith("From"))
    monitoring = (DBUS[0], DBUS[1], "org.freedesktop.DBus.Monitoring")
    result["monitor_the_bus"] = await allowed(bus, monitoring, "BecomeMonitor", "asu", [], 0)
    return result


def start(command: list[str], socket: Path) -> "subprocess.Popen[bytes]":
    """Start a server and wait until it accepts connections."""
    process = subprocess.Popen(command)  # noqa: S603 - the command comes from the repository
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with contextlib.suppress(OSError), socketlib.socket(socketlib.AF_UNIX) as probe_socket:
            probe_socket.connect(str(socket))
            return process
        time.sleep(0.02)
    raise TimeoutError(f"{command[0]} does not answer on {socket}")


async def main() -> None:
    bluez_bus, systemd_bus = await connect(HOST_SOCKET), await connect(HOST_SOCKET)
    systemd = Systemd()
    bluez_bus.export(BLUEZ[1], Bluez(bluez_bus))
    systemd_bus.export(SYSTEMD[1], systemd)
    await bluez_bus.request_name(BLUEZ[0])
    await systemd_bus.request_name(SYSTEMD[0])
    unique = systemd_bus.unique_name
    result = {
        "host_socket": await probe(HOST_SOCKET, systemd, unique),
        "proxy": await probe(PROXY_SOCKET, systemd, unique),
    }
    print("RESULT " + json.dumps(result), flush=True)


config = Path("/run/bus.conf")
config.write_text(BUS_CONFIG)
HOST_SOCKET.parent.mkdir(exist_ok=True)
PROXY_SOCKET.parent.mkdir()
start(["dbus-daemon", f"--config-file={config}", "--nofork"], HOST_SOCKET)
# Killed and started again, because systemd restarts it over the socket it left behind.
first = start(sys.argv[1:], PROXY_SOCKET)
first.kill()
first.wait()
start(sys.argv[1:], PROXY_SOCKET)
asyncio.run(asyncio.wait_for(main(), 45))
