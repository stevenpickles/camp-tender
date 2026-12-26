"""The publisher against a real mosquitto with the shipped configuration and ACL.

Opt-in, because it starts a container: ``pytest -m docker``. Skips without Docker.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import subprocess
from collections.abc import Coroutine, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import aiomqtt
import pytest
import yaml
from camp_tender.drivers.base import Sample
from camp_tender.drivers.home_assistant import (
    READINGS_TOPIC,
    HomeAssistantDriver,
    readings_client_factory,
)
from camp_tender.models import Source
from camp_tender.mqtt_pub import MqttPublisher, TelemetryEntity, publish_client_factory
from camp_tender.state_store import StateStore

pytestmark = pytest.mark.docker

REPO = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
# Tag and digest, as shipped. A pull by digest stores no tag, so the tag alone may be unknown.
IMAGE: str = COMPOSE["services"]["mosquitto"]["image"]
PASSWORD = "throwaway"


def docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)  # noqa: S603, S607
    if done.returncode:
        raise RuntimeError(f"docker {args[0]}: {done.stderr.strip()}")
    return done.stdout.strip()


@pytest.fixture(scope="module")
def broker() -> Iterator[int]:
    """The port of a broker running the shipped mosquitto.conf and acl.example."""
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    try:
        docker("image", "inspect", IMAGE)
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        pytest.skip(f"no Docker, or run `docker pull {IMAGE}` first: {error}")
    name = f"camp-tender-test-{secrets.token_hex(4)}"
    config = REPO / "configs" / "mosquitto"
    users = " && ".join(
        f"mosquitto_passwd -b /mosquitto/config/passwd {user} {PASSWORD}"
        for user in ("camp-tender", "homeassistant")
    )
    start = (
        f"cd /mosquitto/config && touch passwd && {users} && chown mosquitto passwd acl"
        " && chmod 0600 passwd acl && exec mosquitto -c mosquitto.conf"
    )
    docker("create", "--name", name, "-p", "127.0.0.1::1883", IMAGE, "sh", "-c", start)
    try:
        docker("cp", str(config / "mosquitto.conf"), f"{name}:/mosquitto/config/mosquitto.conf")
        docker("cp", str(config / "acl.example"), f"{name}:/mosquitto/config/acl")
        docker("start", name)
        port = int(docker("port", name, "1883/tcp").splitlines()[0].rpartition(":")[2])

        async def wait() -> None:
            async with asyncio.timeout(20):
                while True:
                    with suppress(aiomqtt.MqttError):
                        async with client(port, "homeassistant"):
                            return
                    await asyncio.sleep(0.1)

        run(wait())
        yield port
    finally:
        docker("rm", "-f", name)


def client(port: int, user: str, **options: Any) -> aiomqtt.Client:
    return aiomqtt.Client("127.0.0.1", port, username=user, password=PASSWORD, **options)


def run(main: Coroutine[Any, Any, None]) -> None:
    # aiomqtt needs a selector loop, which is not the default on Windows.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(main)


async def collect(source: aiomqtt.Client, into: list[aiomqtt.Message]) -> None:
    async for message in source.messages:
        into.append(message)


def make_publisher(port: int) -> tuple[StateStore, MqttPublisher]:
    store = StateStore()
    store.register("power.l1", primary=Source.WATCHDOG)
    factory = publish_client_factory(
        "127.0.0.1", port, prefix="camp-tender", username="camp-tender", password=PASSWORD
    )
    entity = TelemetryEntity("power.l1", "L1 power", unit="W")
    return store, MqttPublisher(store=store, client_factory=factory, entities=[entity])


def test_home_assistant_sees_telemetry_and_nothing_is_retained(broker: int) -> None:
    async def scenario() -> None:
        store, publisher = make_publisher(broker)
        store.apply(
            Sample(
                logical_device_id="power.l1",
                value=120.0,
                source=Source.WATCHDOG,
                rx_monotonic=store._clock(),
            )
        )
        seen: list[aiomqtt.Message] = []
        async with client(broker, "homeassistant") as home:
            await home.subscribe("camp-tender/#")
            await home.subscribe("homeassistant/#")
            listening = asyncio.create_task(collect(home, seen))
            publishing = asyncio.create_task(publisher.run())
            async with asyncio.timeout(10):
                while len({str(m.topic) for m in seen}) < 3:  # noqa: ASYNC110 - network
                    await asyncio.sleep(0.02)
            publishing.cancel()
            with suppress(asyncio.CancelledError):
                await publishing
            async with asyncio.timeout(10):
                while seen[-1].payload != b"offline":  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            listening.cancel()
        assert not any(message.retain for message in seen)
        assert {message.qos for message in seen} == {0}
        readings = [json.loads(m.payload) for m in seen if "/state/" in str(m.topic)]
        assert readings[0]["value"] == 120.0

        late: list[aiomqtt.Message] = []
        async with client(broker, "homeassistant") as home:
            await home.subscribe("#")
            listening = asyncio.create_task(collect(home, late))
            await asyncio.sleep(0.5)  # nothing to wait for: the point is that nothing comes
            listening.cancel()
        assert late == []

    run(scenario())


def test_command_looking_messages_change_nothing(broker: int) -> None:
    """Retained and QoS 1 messages on every topic a command might use, from both accounts."""

    async def scenario() -> None:
        store, publisher = make_publisher(broker)
        before = store.state_revision
        publishing = asyncio.create_task(publisher.run())
        async with asyncio.timeout(10):
            while not publisher.connected:  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        for user in ("homeassistant", "camp-tender"):
            for topic in ("camp-tender/light/kitchen/set", "camp-tender/state/power.l1"):
                for retain in (False, True):
                    # The broker may drop the client for a forbidden or retained publish.
                    with suppress(aiomqtt.MqttError):
                        async with client(broker, user) as sender:
                            await sender.publish(
                                topic, b'{"value": 1}', qos=1, retain=retain, timeout=2
                            )
        await asyncio.sleep(0.3)
        assert publisher.connected
        assert store.state_revision == before
        publishing.cancel()
        with suppress(asyncio.CancelledError):
            await publishing

    run(scenario())


def test_shipped_acl_lets_nobody_command(broker: int) -> None:
    async def scenario() -> None:
        seen: list[aiomqtt.Message] = []
        async with client(broker, "homeassistant") as home:
            await home.subscribe("#")
            listening = asyncio.create_task(collect(home, seen))
            with suppress(aiomqtt.MqttError):
                async with client(broker, "homeassistant") as sender:
                    await sender.publish("camp-tender/light/set", b"ON", qos=1, timeout=2)
            async with client(broker, "camp-tender") as gateway:
                for topic in ("homeassistant/switch/x/config", "homeassistant/light/x/config"):
                    await gateway.publish(topic, b"{}")
                await gateway.publish("camp-tender/probe", b"allowed")
            async with asyncio.timeout(5):
                while not seen:  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            await asyncio.sleep(0.2)
            listening.cancel()
        assert [str(message.topic) for message in seen] == ["camp-tender/probe"]

    run(scenario())


def test_readings_go_from_home_assistant_to_the_gateway_and_no_other_way(broker: int) -> None:
    """The gateway's own driver, against the shipped permissions."""
    body = b'{"tank.fresh": {"value": 80, "age": 0}}'

    async def scenario() -> None:
        samples: list[Sample] = []
        driver = HomeAssistantDriver(
            client_factory=readings_client_factory(
                "127.0.0.1", broker, username="camp-tender", password=PASSWORD
            ),
            sink=samples.append,
            on_link=lambda source, up: None,
        )
        reading = asyncio.create_task(driver.run())
        async with asyncio.timeout(10):
            while not driver.connected:  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        # The gateway's account may not write the topic, and a retained one is refused too.
        async with client(broker, "camp-tender") as gateway:
            await gateway.publish(READINGS_TOPIC, body)
        with suppress(aiomqtt.MqttError):
            async with client(broker, "homeassistant") as home:
                await home.publish(READINGS_TOPIC, body, qos=1, retain=True, timeout=2)
        async with client(broker, "homeassistant") as home:
            await home.publish("camp-tender-ha/other", body)
            await asyncio.sleep(0.3)
            assert samples == []
            await home.publish(READINGS_TOPIC, body)
            async with asyncio.timeout(5):
                while not samples:  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
        assert [(s.logical_device_id, s.value) for s in samples] == [("tank.fresh", 80.0)]
        reading.cancel()
        with suppress(asyncio.CancelledError):
            await reading

    run(scenario())


def test_anonymous_clients_are_refused(broker: int) -> None:
    async def scenario() -> None:
        with pytest.raises(aiomqtt.MqttError):
            async with aiomqtt.Client("127.0.0.1", broker):
                pass

    run(scenario())
