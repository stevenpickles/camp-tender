"""The harness itself, on mocks. These run by default and need no hardware."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import can
import pytest
from camp_tender.drivers.ids_can import InterfaceLock, LockHeldError
from can.interfaces.kvaser import canlib

from tests.hil import kvaser_harness as hil
from tests.hil.kvaser_harness import (
    BENCH_ACK,
    Backend,
    Fault,
    HarnessConfig,
    HarnessRefused,
    LinkInfo,
)

LIGHT, MOTOR = 0x01, 0x21


def link(**changes: Any) -> LinkInfo:
    base: dict[str, Any] = {
        "up": True,
        "bitrate": 250_000,
        "listen_only": False,
        "restart_ms": 0,
        "driver": "kvaser_usb",
    }
    return LinkInfo(**(base | changes))


class Factory:
    """Stands in for ``can.Bus`` and records how it was called."""

    opened: ClassVar[list[can.BusABC]] = []
    """Every node made, so that each test's are closed after it, refused or not."""

    def __init__(self, listen_only: bool | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.listen_only = listen_only

    def __call__(self, **kwargs: Any) -> can.BusABC:
        self.calls.append(kwargs)
        applied = kwargs.get("listen_only") if self.listen_only is None else self.listen_only
        node = hil.MockNetwork().node("x:y", listen_only=bool(applied))
        Factory.opened.append(node)
        return node


@pytest.fixture(autouse=True)
def _close_factory_nodes() -> Iterator[None]:
    yield
    while Factory.opened:
        Factory.opened.pop().shutdown()


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Iterator[hil.MockNetwork]:
    fresh = hil.MockNetwork()
    monkeypatch.setattr(hil, "MOCK_NETWORK", fresh)
    yield fresh
    # Tests that open nodes directly do not all close them.
    for nodes in fresh.nodes.values():
        for node in list(nodes):  # shutdown() takes the node out of this list
            node.shutdown()


def bench(**changes: Any) -> HarnessConfig:
    options: dict[str, Any] = {"silent": False, "bench_ack": BENCH_ACK}
    return HarnessConfig(Backend.MOCK, "bench:leaf", **(options | changes))


def relay_on(timestamp: float = 0.0) -> can.Message:
    return can.Message(
        arbitration_id=hil.extended_id(hil.TYPE_COMMAND, 0x01, 0x40, 1), timestamp=timestamp
    )


# --- silent mode and transmit guards ---


def test_silent_is_the_default() -> None:
    assert HarnessConfig(Backend.MOCK, "a:b").silent
    assert not HarnessConfig(Backend.MOCK, "a:b").on_bench


def test_kvaser_backend_asks_for_silent_the_way_python_can_spells_it() -> None:
    factory = Factory()
    hil.open_bus(HarnessConfig(Backend.KVASER, "0"), factory=factory, platform="win32")
    call = factory.calls[0]
    assert call["listen_only"] is True
    assert call["bitrate"] == 250_000
    assert call["accept_virtual"] is False
    # Guards a python-can upgrade: a renamed argument would be swallowed by **kwargs.
    assert "listen_only" in inspect.signature(canlib.KvaserBus.__init__).parameters


def test_kvaser_transmit_mode_is_explicit_not_none() -> None:
    factory = Factory()
    config = HarnessConfig(Backend.KVASER, "0", silent=False, bench_ack=BENCH_ACK)
    hil.open_bus(config, factory=factory, platform="win32")
    assert factory.calls[0]["listen_only"] is False


def test_kvaser_backend_refuses_when_silent_was_not_applied() -> None:
    config = HarnessConfig(Backend.KVASER, "0")
    with pytest.raises(HarnessRefused, match="silent"):
        hil.open_bus(config, factory=Factory(listen_only=False), platform="win32")


def test_canlib_is_refused_on_linux() -> None:
    factory = Factory()
    with pytest.raises(HarnessRefused, match="socketcan"):
        hil.open_bus(HarnessConfig(Backend.KVASER, "0"), factory=factory, platform="linux")
    assert factory.calls == []


@pytest.mark.parametrize("ack", [None, "", "yes", BENCH_ACK.upper(), BENCH_ACK + " "])
def test_transmit_needs_the_exact_acknowledgement(ack: str | None) -> None:
    factory = Factory()
    for backend, channel in ((Backend.KVASER, "0"), (Backend.SOCKETCAN, "can2")):
        config = HarnessConfig(backend, channel, silent=False, bench_ack=ack)
        with pytest.raises(HarnessRefused, match="bench"):
            hil.open_bus(config, factory=factory, link_reader=lambda _: link(), platform="win32")
    assert factory.calls == []


def test_acknowledgement_does_not_leave_silent_mode(network: hil.MockNetwork) -> None:
    ack = network.node("bench:can1")
    with (
        hil.open_bus(bench(silent=True)) as bus,
        pytest.raises(HarnessRefused, match="Silent"),
    ):
        bus.send(relay_on())
    assert ack.queue == []


@pytest.mark.parametrize(
    ("silent", "changes", "why"),
    [
        (True, {"listen_only": False}, "not listen-only"),
        (True, {"listen_only": True, "bitrate": 500_000}, "500000"),
        (True, {"listen_only": True, "bitrate": None}, "None"),
        (True, {"listen_only": True, "up": False}, "down"),
        (False, {"listen_only": True}, "cannot transmit"),
        (False, {"driver": "mcp251x"}, "only the Leaf"),
        (False, {"driver": None}, "only the Leaf"),
        (False, {"restart_ms": 100}, "restart-ms 0"),
        (False, {"restart_ms": None}, "reports None"),
    ],
)
def test_socketcan_refuses_a_link_in_the_wrong_mode(
    silent: bool, changes: dict[str, Any], why: str
) -> None:
    factory = Factory()
    config = HarnessConfig(Backend.SOCKETCAN, "can2", silent=silent, bench_ack=BENCH_ACK)
    with pytest.raises(HarnessRefused, match=why):
        hil.open_bus(config, factory=factory, link_reader=lambda _: link(**changes))
    assert factory.calls == []


def test_socketcan_opens_only_the_leaf_even_when_silent() -> None:
    """A HAT channel has one owner. Sniffing can0 here would bypass its lock."""
    factory = Factory()
    with pytest.raises(HarnessRefused, match="camp-tenderctl capture"):
        hil.open_bus(
            HarnessConfig(Backend.SOCKETCAN, "can0"),
            factory=factory,
            link_reader=lambda _: link(listen_only=True, driver="mcp251x"),
        )
    assert factory.calls == []
    hil.open_bus(
        HarnessConfig(Backend.SOCKETCAN, "can2"),
        factory=factory,
        link_reader=lambda _: link(listen_only=True),
    )
    assert factory.calls == [
        {"interface": "socketcan", "channel": "can2", "receive_own_messages": False}
    ]


def test_the_listener_refuses_when_the_lock_folder_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(self: Path) -> bool:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "exists", denied)
    with (
        pytest.raises(hil.HarnessRefused, match="camp-tender group"),
        hil.listener_bus("can0", lock_dir=tmp_path, factory=_Listener),
    ):
        pytest.fail("opened can0 without looking at the lock")


def test_parse_link_reads_the_kernel_mode() -> None:
    details = {
        "ctrlmode": ["LISTEN-ONLY"],
        "restart_ms": 100,
        "bittiming": {"bitrate": 250000},
    }
    raw = [
        {
            "flags": ["NOARP", "UP", "LOWER_UP"],
            "linkinfo": {"info_kind": "can", "info_data": details},
        }
    ]
    assert hil.parse_link(json.dumps(raw), "mcp251x") == link(
        listen_only=True, restart_ms=100, driver="mcp251x"
    )


def test_parse_link_without_can_details_is_not_listen_only() -> None:
    """vcan reports no ctrlmode; that must read as unknown, not as safe."""
    parsed = hil.parse_link('[{"flags": ["UP"]}]', None)
    assert not parsed.listen_only
    assert parsed.bitrate is None
    assert parsed.restart_ms is None


def test_interface_name_cannot_smuggle_an_option() -> None:
    with pytest.raises(HarnessRefused):
        hil.read_link("-help")


# --- three-node bench ---


def test_three_node_bench(network: hil.MockNetwork) -> None:
    network.node("bench:can1")
    listener = network.node("bench:can0", listen_only=True)
    with hil.open_bus(bench()) as leaf:
        result = hil.three_node_check(leaf, listener, count=50)
    assert result == hil.NodeCheck(sent=50, received=50, mismatched=0)
    assert result.passed


def test_three_node_bench_fails_without_the_acknowledging_node(network: hil.MockNetwork) -> None:
    listener = network.node("bench:can0", listen_only=True)
    with hil.open_bus(bench()) as leaf, pytest.raises(can.CanOperationError, match="ack"):
        hil.three_node_check(leaf, listener)
    assert leaf.sent == 0


def test_three_node_bench_notices_a_deaf_listener(network: hil.MockNetwork) -> None:
    network.node("bench:can1")
    deaf = network.node("elsewhere:can0", listen_only=True)
    with hil.open_bus(bench()) as leaf:
        assert not hil.three_node_check(leaf, deaf, count=5).passed


# --- replay ---


def test_may_command_covers_every_header() -> None:
    """Sweep all 32 on-wire type codes: only RESPONSE and EXT_STATUS are harmless."""
    harmless = set()
    for kind in range(0x20):
        msg = can.Message(arbitration_id=hil.extended_id(kind, 1, 2, 0))
        if not hil.may_command(msg):
            harmless.add(kind)
    assert harmless == {0x01, 0x03}


def test_header_matches_the_documented_captured_frame() -> None:
    # "0x02145C11 #00:2B -> read PID 43" in the IDS-CAN notes
    assert hil.extended_id(hil.TYPE_REQUEST, 0x85, 0x5C, 17) == 0x02145C11
    assert hil.message_type(0x02145C11) == hil.TYPE_REQUEST


@pytest.mark.parametrize("allow", [True, False])
def test_replay_refuses_commands_off_the_bench(network: hil.MockNetwork, allow: bool) -> None:
    ack = network.node("bench:can1")
    status = hil.announcement(0x40, LIGHT)
    with hil.open_bus(bench(silent=True, bench_ack=None)) as bus:
        with pytest.raises(HarnessRefused, match="could command"):
            hil.replay(bus, [status, relay_on()], allow_commands=allow)
        assert bus.sent == 0
    assert ack.queue == [], "the harmless leading frame must not go out either"


def test_replay_on_the_bench_still_needs_allow_commands(network: hil.MockNetwork) -> None:
    ack = network.node("bench:can1")
    with hil.open_bus(bench()) as bus:
        with pytest.raises(HarnessRefused, match="allow-commands"):
            hil.replay(bus, [relay_on()])
        assert ack.queue == []
        report = hil.replay(bus, [relay_on()], allow_commands=True)
    assert report == hil.ReplayReport(total=1, sent=1, command_capable=1)
    assert len(ack.queue) == 1


def test_replay_keeps_the_original_spacing(network: hil.MockNetwork) -> None:
    network.node("bench:can1")
    now = [100.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    trace = [hil.announcement(1, LIGHT, timestamp=t) for t in (50.0, 50.25, 51.0)]
    with hil.open_bus(bench()) as bus:
        hil.replay(bus, trace, clock=lambda: now[0], sleep=sleep)
    assert slept == [0.25, 0.75]


def test_dry_run_plans_but_never_sends(network: hil.MockNetwork) -> None:
    ack = network.node("bench:can1")
    with hil.open_bus(bench(silent=True, bench_ack=None, dry_run=True)) as bus:
        report = hil.replay(bus, [relay_on(), relay_on(5.0)])
        assert (report.sent, report.command_capable, len(bus.planned)) == (0, 2, 2)
    assert ack.queue == []


def test_sniffer_only_runs_silent(network: hil.MockNetwork) -> None:
    with hil.open_bus(bench()) as bus, pytest.raises(HarnessRefused, match="Silent"):
        next(hil.sniff(bus, seconds=1))


def test_sniffer_yields_until_the_deadline(network: hil.MockNetwork) -> None:
    now = [0.0]

    def clock() -> float:
        now[0] += 0.1
        return now[0]

    with hil.open_bus(HarnessConfig(Backend.MOCK, "bench:leaf")) as bus:
        can1 = network.node("bench:can1")
        network.node("bench:other")  # something must acknowledge can1's frames
        for address in range(3):
            can1.send(hil.announcement(address, LIGHT))
        seen = [msg.arbitration_id for msg in hil.sniff(bus, seconds=2, clock=clock)]
    assert seen == [0x200, 0x201, 0x202]


# --- fault injection ---


@pytest.mark.parametrize("fault", list(Fault))
def test_no_fault_scenario_can_command_a_node(fault: Fault) -> None:
    frames = hil.fault_frames(fault, address=0x40, light_type=LIGHT, motor_type=MOTOR)
    assert frames
    assert not any(map(hil.may_command, frames))
    assert not any(msg.is_extended_id for msg in frames)


# --- command line ---


def test_cli_refuses_to_transmit_without_acknowledgement(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], network: hil.MockNetwork
) -> None:
    trace = tmp_path / "trace.log"
    trace.write_text("(0.000000) can0 240#1234000100010000\n")
    args = ["replay", str(trace), "--backend", "mock", "--channel", "bench:leaf"]
    assert hil.main(args) == 2
    assert "bench" in capsys.readouterr().err
    assert hil.main([*args, "--dry-run"]) == 0
    assert "sent=0" in capsys.readouterr().out


def test_cli_sniff_writes_a_candump_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network: hil.MockNetwork
) -> None:
    out = tmp_path / "trace.log"
    msg = hil.announcement(0x40, LIGHT, timestamp=1.5)
    monkeypatch.setattr(hil, "sniff", lambda bus, seconds: iter([msg]))
    args = ["sniff", "--backend", "mock", "--channel", "bench:leaf", "--out", str(out)]
    assert hil.main(args) == 0
    assert out.read_text().split()[2].upper() == "240#1234000100010000"


class _Listener:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.closed = False

    def shutdown(self) -> None:
        self.closed = True


def test_the_listener_refuses_while_the_gateway_holds_the_lock(tmp_path: Path) -> None:
    """One process owns can0: the bench test must not open it beside the gateway."""
    (tmp_path / "can0.lock").touch()  # tmpfiles makes it on the Pi
    gateway = InterfaceLock(tmp_path / "can0.lock")
    gateway.acquire()
    try:
        with (
            pytest.raises(hil.HarnessRefused, match="Stop the gateway first"),
            hil.listener_bus("can0", lock_dir=tmp_path, factory=_Listener),
        ):
            pytest.fail("opened can0 beside the gateway")
    finally:
        gateway.release()


def test_the_listener_refuses_without_the_lock_file_tmpfiles_makes(tmp_path: Path) -> None:
    """Made here, it would have the wrong owner and mode for the gateway's user."""
    with (
        pytest.raises(hil.HarnessRefused, match="tmpfiles"),
        hil.listener_bus("can1", lock_dir=tmp_path, factory=_Listener),
    ):
        pytest.fail("opened a channel with no lock file")
    assert not (tmp_path / "can1.lock").exists()


def test_bench_paths_open_the_hat_only_through_the_locked_listener() -> None:
    """Opening can0 directly would skip the lock again, with every test above still green."""
    here = Path(__file__).parent
    for name in ("test_bench.py", "kvaser_harness.py"):
        text = (here / name).read_text(encoding="utf-8")
        assert not re.search(r"\bBus\(|import Bus\b", text), name


def test_the_listener_holds_the_lock_while_open_and_releases_it(tmp_path: Path) -> None:
    (tmp_path / "can0.lock").touch()
    with hil.listener_bus("can0", lock_dir=tmp_path, factory=_Listener) as bus:
        assert isinstance(bus, _Listener)
        assert bus.kwargs == {"interface": "socketcan", "channel": "can0"}
        other = InterfaceLock(tmp_path / "can0.lock")
        with pytest.raises(LockHeldError):
            other.acquire()
    assert bus.closed
    other.acquire()
    other.release()
