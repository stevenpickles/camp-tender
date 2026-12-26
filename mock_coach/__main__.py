"""Run the pretend coach, or change what is wrong with it.

python -m mock_coach run
python -m mock_coach scenario [name]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

import aiomqtt

from mock_coach import can_nodes, gx, ha
from mock_coach.model import LIGHTS, Coach, Scenario

logger = logging.getLogger("mock_coach")

SCENARIO_FILE = Path("/tmp/scenario")  # noqa: S108 - a private tmpfs in the container
TICK_S = 1.0
LISTEN_S = 0.1
DISCOVERY_REPEAT_S = 30.0


def read_scenario(path: Path) -> Scenario:
    """The requested scenario. No file yet means normal."""
    try:
        return Scenario(path.read_text(encoding="ascii").strip())
    except FileNotFoundError:
        return Scenario.NORMAL


def write_scenario(path: Path, scenario: Scenario) -> None:
    """Replaced in one step, so the running coach never reads a half-written file."""
    new = path.with_suffix(".new")
    new.write_text(scenario.value, encoding="ascii")
    new.replace(path)


async def _publish(client: aiomqtt.Client, messages: list[tuple[str, str]]) -> None:
    for topic, payload in messages:
        await client.publish(topic, payload, qos=0, retain=False)


async def _answer_keepalives(client: aiomqtt.Client, pretend: gx.PretendGx) -> None:
    await client.subscribe(pretend.request_topic, qos=0)
    async for message in client.messages:
        payload = message.payload if isinstance(message.payload, bytes | str) else b""
        await _publish(client, pretend.on_keepalive(payload, time.monotonic()))


def obey(coach: Coach, can_id: int, extended: bool, data: bytes) -> None:
    """Do what a command frame says. A motor moving here would be a serious gateway bug."""
    command = can_nodes.command_target(can_id, extended, data)
    if command is None:
        return
    name, on = command
    swapped = coach.scenario is Scenario.CAN_ADDRESS_SWAP and name == can_nodes.SWAPPED_LIGHT
    if name in LIGHTS and not swapped:
        logger.info("%s told to switch %s", name, "on" if on else "off")
        coach.switch(name, on)
    else:
        logger.error("DANGER: a command reached the address of a motor (%s)", name)


async def _listen(bus: Any, coach: Coach) -> None:
    while True:
        while (message := bus.recv(0)) is not None:
            obey(coach, message.arbitration_id, message.is_extended_id, bytes(message.data))
        await asyncio.sleep(LISTEN_S)


async def _tick(client: aiomqtt.Client, coach: Coach, pretend: gx.PretendGx, bus: Any) -> None:
    import can

    before = time.monotonic()
    discovered = float("-inf")
    while True:
        scenario = read_scenario(SCENARIO_FILE)
        if scenario is not coach.scenario:
            logger.info("scenario: %s", scenario.value)
            coach.scenario = scenario
        now = time.monotonic()
        coach.step(now - before)
        before = now
        if now - discovered >= DISCOVERY_REPEAT_S:
            # Not retained, as in the gateway, so Home Assistant needs it repeated.
            discovered = now
            await _publish(client, ha.discovery())
        await _publish(client, ha.updates(coach) + pretend.changes(now))
        for can_id, data in can_nodes.announcements(scenario):
            bus.send(can.Message(arbitration_id=can_id, is_extended_id=False, data=data))
        await asyncio.sleep(TICK_S)


async def run(broker: str, interface: str, speed: float) -> None:
    bus = can_nodes.open_mock_bus(interface)
    coach = Coach(speed=speed)
    pretend = gx.PretendGx(coach)
    try:
        async with aiomqtt.Client(broker, 1883, clean_session=True) as client:
            logger.info("pretend coach running at %gx on %s", speed, interface)
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(_answer_keepalives(client, pretend))
                tasks.create_task(_tick(client, coach, pretend, bus))
                tasks.create_task(_listen(bus, coach))
    finally:
        bus.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mock_coach", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="run until stopped")
    change = commands.add_parser("scenario", help="show or change what is wrong")
    change.add_argument("name", nargs="?", choices=[s.value for s in Scenario])
    options = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if options.command == "scenario":
        if options.name:
            write_scenario(SCENARIO_FILE, Scenario(options.name))
        print(read_scenario(SCENARIO_FILE).value)
        return 0
    asyncio.run(
        run(os.environ["MOCK_BROKER"], os.environ["MOCK_CAN"], float(os.environ["MOCK_SPEED"]))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
