"""Process entry point: builds the parts, supervises them, and shuts down in a safe order.

Failure rules:

- A telemetry transport that fails loses only its own data and is restarted.
- If the CAN driver ever stops, commands stay inhibited until an operator acts. It is not
  restarted here, and the process stays up, because a restart would clear the latch.
- If the API or the ageing loop fails, the whole process stops with an error.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import socket
import sys
from collections.abc import Awaitable, Callable, Generator, Iterable

import uvicorn

from camp_tender.api import MAX_MESSAGE_BYTES, create_app
from camp_tender.config import ConfigError, Settings, load_allowlist
from camp_tender.devices import DeviceFileError, DeviceRegistry
from camp_tender.drivers.base import Sample
from camp_tender.drivers.home_assistant import (
    HA_FIELDS,
    PERIOD_S,
    HomeAssistantDriver,
    readings_client_factory,
)
from camp_tender.drivers.ids_can import IdsCanDriver, SocketCanBus
from camp_tender.drivers.victron_gx import (
    GX_FIELDS,
    KEEPALIVE_INTERVAL_S,
    VictronGxDriver,
    gx_client_factory,
)
from camp_tender.gatekeeper import Gatekeeper
from camp_tender.models import AllowlistEntry, Source
from camp_tender.mqtt_pub import MqttPublisher, TelemetryEntity, publish_client_factory
from camp_tender.protocol.ids_can_codec import NodeInventory
from camp_tender.state_store import StateStore

logger = logging.getLogger(__name__)

HOUSEKEEPING_S = 0.25
RESTART_DELAY_S = 5.0
STOP_TIMEOUT_S = 5.0


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        """Leave signals to this module: commands must be inhibited before the API stops."""
        yield


def fitted(names: Iterable[str], not_fitted: Iterable[str]) -> frozenset[str]:
    """``names`` without what the coach does not have. An entry that matches nothing is refused:
    a typing mistake there would leave the real field warning, and nobody would know why."""
    left = set(names)
    for entry in not_fitted:
        gone = {name for name in names if name == entry or name.startswith(f"{entry}.")}
        if not gone:
            raise ConfigError(f"NOT_FITTED names {entry!r}, which is not a field")
        left -= gone
    return frozenset(left)


class Gateway:
    """The wired-up parts of one process."""

    mock = False
    """True if the readings are pretend. Every client is told, and must say so on screen."""

    def __init__(self, settings: Settings, allowlist: tuple[AllowlistEntry, ...]) -> None:
        self._settings = settings
        self.store = StateStore()
        self.inventory = self._make_inventory()
        self.gatekeeper = Gatekeeper(allowlist=allowlist, inventory=self.inventory)

        self.can: IdsCanDriver | None = None
        if settings.can_enabled:
            self.can = self._make_can()

        names = [f.logical_device_id for f in HA_FIELDS] + [f.logical_device_id for f in GX_FIELDS]
        here = fitted(names, settings.not_fitted)
        gx_fields = [f for f in GX_FIELDS if f.logical_device_id in here]
        ha_fields = [f for f in HA_FIELDS if f.logical_device_id in here]

        self.gx: VictronGxDriver | None = None
        entities: list[TelemetryEntity] = []
        if settings.gx_enabled and settings.gx_host and settings.gx_portal_id:
            for field in gx_fields:
                self.store.register(
                    field.logical_device_id,
                    primary=field.primary,
                    secondary=None if field.primary is Source.GX else Source.GX,
                    period_s=KEEPALIVE_INTERVAL_S,
                )
                entities.append(
                    TelemetryEntity(
                        field.logical_device_id,
                        field.name,
                        unit=field.unit,
                        device_class=field.device_class,
                    )
                )
            self.gx = VictronGxDriver(
                portal_id=settings.gx_portal_id,
                client_factory=gx_client_factory(settings.gx_host, settings.gx_port),
                sink=self._on_sample,
                on_link=self._on_link,
                fields=gx_fields,
            )

        password = settings.mqtt_password
        self.ha: HomeAssistantDriver | None = None
        if settings.ha_readings_enabled:
            for reading in ha_fields:
                primary = reading.primary or reading.source
                self.store.register(
                    reading.logical_device_id,
                    primary=primary,
                    secondary=None if primary is reading.source else reading.source,
                    period_s=PERIOD_S,
                )
            self.ha = HomeAssistantDriver(
                client_factory=readings_client_factory(
                    settings.mqtt_host,
                    settings.mqtt_port,
                    username=settings.mqtt_username,
                    password=password.get_secret_value() if password else None,
                ),
                sink=self._on_sample,
                on_link=self._on_link,
                fields=ha_fields,
            )

        # Down until its driver says otherwise. Without this, a source would not be listed until
        # its first connection ended, which takes a silent GX a minute, and nothing would warn.
        expected = [Source.IDS_CAN] if self.can else []
        expected += [Source.GX] if self.gx else []
        expected += {f.source for f in ha_fields} if self.ha else []
        for source in expected:
            self.store.set_link(source, False)

        self.publisher: MqttPublisher | None = None
        if settings.mqtt_enabled:
            self.publisher = MqttPublisher(
                store=self.store,
                client_factory=publish_client_factory(
                    settings.mqtt_host,
                    settings.mqtt_port,
                    prefix=settings.mqtt_topic_prefix,
                    username=settings.mqtt_username,
                    password=password.get_secret_value() if password else None,
                ),
                prefix=settings.mqtt_topic_prefix,
                entities=entities,
                skip=[f.logical_device_id for f in ha_fields] if self.ha else (),
            )

        self.devices = DeviceRegistry(settings.devices_path)
        self.app = create_app(
            store=self.store,
            gatekeeper=self.gatekeeper,
            command_driver=self.can,
            token=settings.api_token.get_secret_value(),
            mock=self.mock,
            devices=self.devices,
        )

    def _make_inventory(self) -> NodeInventory:
        return NodeInventory()

    def _make_can(self) -> IdsCanDriver:
        """Listen-only: ``Settings`` refuses anything else. A subclass may differ."""
        settings = self._settings
        return IdsCanDriver(
            bus_factory=lambda: SocketCanBus(
                settings.can_interface, listen_only=settings.can_listen_only
            ),
            inventory=self.inventory,
            gatekeeper=self.gatekeeper,
            sink=self._on_sample,
            on_link=self._on_link,
            lock_path=settings.can_lock_path,
            listen_only=settings.can_listen_only,
        )

    async def run(self, sock: socket.socket, stop: asyncio.Event) -> None:
        """Serve on ``sock`` until ``stop`` is set or a critical part fails."""
        server = _Server(
            uvicorn.Config(
                self.app,
                log_config=None,
                access_log=False,  # a client that wrongly puts a token in a URL must not log it
                lifespan="off",
                proxy_headers=False,
                server_header=False,
                limit_concurrency=64,
                timeout_graceful_shutdown=3,
                ws_max_size=MAX_MESSAGE_BYTES,
                ws_per_message_deflate=False,
            )
        )
        drivers: list[asyncio.Task[None]] = []
        if self.can is not None:
            drivers.append(asyncio.create_task(self._run_can(self.can), name="can"))
        if self.gx is not None:
            drivers.append(
                asyncio.create_task(self._run_telemetry("GX", self.gx.run, Source.GX), name="gx")
            )
        if self.ha is not None:
            # It takes its own links down whenever it stops.
            drivers.append(
                asyncio.create_task(self._run_telemetry("Home Assistant", self.ha.run), name="ha")
            )
        if self.publisher is not None:
            drivers.append(
                asyncio.create_task(self._run_telemetry("MQTT", self.publisher.run), name="mqtt")
            )
        api = asyncio.create_task(server.serve([sock]), name="api")
        housekeeping = asyncio.create_task(self._housekeeping(), name="housekeeping")
        stopping = asyncio.create_task(stop.wait(), name="stop")
        try:
            await asyncio.wait({api, housekeeping, stopping}, return_when=asyncio.FIRST_COMPLETED)
            if not stop.is_set():
                logger.error("a critical part stopped; shutting down")
        finally:
            # The order matters: no new command, then no transport, then no API.
            self.gatekeeper.inhibit("shutting down")
            await _cancel(*drivers)
            server.should_exit = True
            await asyncio.wait({api}, timeout=STOP_TIMEOUT_S)
            await _cancel(api, housekeeping, stopping)
            await self.devices.settle(STOP_TIMEOUT_S)
        if not stop.is_set():
            for task in (api, housekeeping):
                if not task.cancelled():
                    task.result()
            raise RuntimeError("a critical part stopped without an error")

    def _on_sample(self, sample: Sample) -> None:
        self._sync_epochs()
        self.store.apply(sample)

    def _on_link(self, source: Source, up: bool) -> None:
        self._sync_epochs()
        self.store.set_link(source, up)

    def _sync_epochs(self) -> None:
        self.store.set_connection_epoch(self.gatekeeper.connection_epoch)
        self.store.set_inventory_epoch(self.inventory.inventory_epoch)

    async def _housekeeping(self) -> None:
        while True:
            self._sync_epochs()
            self.store.age()
            await asyncio.sleep(HOUSEKEEPING_S)

    async def _run_can(self, driver: IdsCanDriver) -> None:
        try:
            await driver.run()
            logger.error("the CAN driver stopped")
        except Exception:
            logger.exception("the CAN driver failed; fix the cause, then restart the gateway")
        finally:
            self.gatekeeper.inhibit("CAN driver stopped")
            self.store.set_link(Source.IDS_CAN, False)

    async def _run_telemetry(
        self, name: str, run: Callable[[], Awaitable[None]], source: Source | None = None
    ) -> None:
        while True:
            try:
                await run()
                logger.error("%s stopped; restarting", name)
            except Exception:
                logger.exception("%s failed; restarting", name)
            if source is not None:
                self.store.set_link(source, False)
            await asyncio.sleep(RESTART_DELAY_S)


async def _cancel(*tasks: asyncio.Task[None] | asyncio.Task[bool]) -> None:
    for task in tasks:
        task.cancel()
    if tasks:
        _, stuck = await asyncio.wait(tasks, timeout=STOP_TIMEOUT_S)
        for task in stuck:
            logger.error("%s did not stop in time", task.get_name())


def _stop_on_signals(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for number in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(number, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(number, lambda *_: loop.call_soon_threadsafe(stop.set))


def _listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family)


async def _main(
    settings: Settings,
    allowlist: tuple[AllowlistEntry, ...],
    build: Callable[[Settings, tuple[AllowlistEntry, ...]], Gateway],
) -> None:
    gateway = build(settings, allowlist)
    stop = asyncio.Event()
    _stop_on_signals(stop)
    # Bind first: a port in use must fail before any driver starts.
    with _listen(settings.api_host, settings.api_port) as sock:
        await gateway.run(sock, stop)


def run(
    build: Callable[[Settings, tuple[AllowlistEntry, ...]], Gateway] | None = None,
) -> None:
    """The installed program never passes ``build``: it always runs the real ``Gateway``."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        settings = Settings.from_env()
        allowlist = load_allowlist(settings.allowlist_path)
        # aiomqtt needs a selector loop, which is not the default on Windows.
        asyncio.run(
            _main(settings, allowlist, build or Gateway), loop_factory=asyncio.SelectorEventLoop
        )
    except (ConfigError, DeviceFileError, OSError) as exc:
        logger.error("cannot start: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    run()
