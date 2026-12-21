"""camp-tenderctl on synthetic captures."""

from __future__ import annotations

import io
from collections.abc import Iterable
from pathlib import Path

import pytest
from camp_tender import cli
from camp_tender.drivers.ids_can import CanLinkError, InterfaceLock

from tests.helpers.fakes import FakeBus, FakeClock, announce, directed

START = 1_700_000_000.0
type Row = tuple[float, str, str]


def write(path: Path, rows: Iterable[Row]) -> str:
    path.write_text("".join(f"({at:.6f}) can0 {can_id}#{data}\n" for at, can_id, data in rows))
    return str(path)


def traffic(count: int = 300, *, offset: float = 0.0, drift: float = 0.0) -> list[Row]:
    """Mixed 11 and 29-bit frames, every one different, 5 ms apart."""
    return [
        (
            START + offset + n * 0.005 * (1 + drift),
            f"{0x300 | n % 7:03X}" if n % 3 else "02145C11",
            f"{n:08X}",
        )
        for n in range(count)
    ]


# --- frame-diff ---


def test_frame_diff_names_the_id_and_byte_that_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = write(tmp_path / "a.log", [(START, "340", "0011"), (START, "341", "AA")])
    after = write(
        tmp_path / "b.log", [(START, "340", "0111"), (START, "341", "AA"), (START, "342", "01")]
    )
    assert cli.main(["frame-diff", before, after]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if "340" in line and "byte 0" in line and "01" in line]
    assert [line for line in lines if "342" in line and "only in after" in line]
    assert not [line for line in lines if "341" in line]


def test_frame_diff_of_the_same_traffic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = write(tmp_path / "a.log", traffic())
    after = write(tmp_path / "b.log", reversed(traffic()))
    assert cli.main(["frame-diff", before, after]) == 0
    assert "no differences" in capsys.readouterr().out


def test_frame_diff_keeps_11_and_29_bit_ids_apart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = write(tmp_path / "a.log", [(START, "123", "00")])
    after = write(tmp_path / "b.log", [(START, "00000123", "00")])
    cli.main(["frame-diff", before, after])
    out = capsys.readouterr().out
    assert "only in before" in out
    assert "only in after" in out


@pytest.mark.parametrize("bad", ["", "garbage\n", "(1.0) can0 340#0\n", "(1.0) can0 FFFFFFFF#00\n"])
def test_bad_input_is_an_error_not_an_empty_result(tmp_path: Path, bad: str) -> None:
    good = write(tmp_path / "good.log", [(START, "340", "00")])
    broken = tmp_path / "bad.log"
    broken.write_text(bad)
    assert cli.main(["frame-diff", good, str(broken)]) == 2
    assert cli.main(["trace-compare", good, str(broken)]) == 2
    assert cli.main(["frame-diff", good, str(tmp_path / "absent.log")]) == 2


# --- trace-compare ---


def compare(tmp_path: Path, golden: list[Row], gateway: list[Row], *options: str) -> int:
    return cli.main(
        [
            "trace-compare",
            write(tmp_path / "golden.log", golden),
            write(tmp_path / "gateway.log", gateway),
            *options,
        ]
    )


@pytest.mark.parametrize("offset", [0.0, 12.5, -3600.0])
def test_identical_traffic_on_different_clocks_passes(tmp_path: Path, offset: float) -> None:
    gateway = traffic(offset=offset, drift=20e-6)
    assert compare(tmp_path, traffic(), gateway) == 0


def test_a_missing_extra_changed_or_reordered_frame_fails(tmp_path: Path) -> None:
    golden = traffic()
    missing = golden[:150] + golden[151:]
    at, can_id, _ = golden[150]
    changed = [*golden[:150], (at, can_id, "DEADBEEF"), *golden[151:]]
    extra = [*golden[:150], (at, "7FF", "00"), *golden[150:]]
    swapped = list(golden)
    swapped[150] = (golden[150][0], *golden[151][1:])
    swapped[151] = (golden[151][0], *golden[150][1:])
    assert int(can_id, 16) & 0x7FF == 0x411
    truncated_id = [*golden[:150], (at, "411", golden[150][2]), *golden[151:]]
    for gateway in (missing, changed, extra, swapped, truncated_id):
        assert compare(tmp_path, golden, gateway) == 1
    assert compare(tmp_path, golden, golden) == 0


def test_reports_the_counts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    golden = traffic()
    compare(tmp_path, golden, golden[:100] + golden[103:])
    out = capsys.readouterr().out
    assert "missing 3" in out
    assert "extra 0" in out


# --- capture ---


def test_capture_only_receives_and_round_trips(clock: FakeClock, tmp_path: Path) -> None:
    bus = FakeBus()
    frames = [announce(0x40, 30, at=0.0), directed(0x82, 0x40, 1), directed(0x80, 1, 17, b"\0+")]
    for frame in frames:
        bus.incoming.put(frame)
    out = io.StringIO()
    result = cli.capture(bus, out, "can0", duration_s=None, count=3, clock=clock)
    assert (result.frames, result.error_frames, result.dropped) == (3, 0, 0)
    assert bus.sent == []
    path = tmp_path / "capture.log"
    path.write_text(out.getvalue())
    read = [(f.can_id, f.extended, f.data) for f in cli.read_log(path)]
    assert read == [(f.arbitration_id, f.is_extended, f.data) for f in frames]


@pytest.mark.parametrize(
    ("dropped", "code", "says"), [(0, 0, "0 dropped"), (3, 1, "3"), (None, 1, "unknown")]
)
def test_capture_with_lost_or_uncounted_frames_is_not_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    dropped: int | None,
    code: int,
    says: str,
) -> None:
    bus = FakeBus()
    bus.rx_dropped = dropped
    bus.incoming.put(announce(0x40, 30, at=0.0))
    opened: list[dict[str, object]] = []

    def fake_bus(interface: str, **options: object) -> FakeBus:
        opened.append(options)
        return bus

    monkeypatch.setattr(cli, "SocketCanBus", fake_bus)
    out = tmp_path / "capture.log"
    args = ["capture", str(out), "--count", "1", "--lock-path", str(tmp_path / "lock")]
    assert cli.main(args) == code
    assert says in "".join(capsys.readouterr())
    assert opened[0]["listen_only"] is True
    assert opened[0]["kernel_listen_only"] is True
    assert bus.log == ["shutdown"]
    assert cli.main(args) == 2, "an earlier capture must never be overwritten"


def test_capture_respects_the_gateways_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_open(*_: object, **__: object) -> FakeBus:
        raise AssertionError("opened the bus without the lock")

    monkeypatch.setattr(cli, "SocketCanBus", must_not_open)
    lock = InterfaceLock(tmp_path / "lock")
    lock.acquire()
    try:
        out = tmp_path / "capture.log"
        args = ["capture", str(out), "--count", "1", "--lock-path", str(tmp_path / "lock")]
        assert cli.main(args) == 2
        assert not out.exists()
    finally:
        lock.release()


def test_capture_reports_a_bus_that_will_not_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> FakeBus:
        raise CanLinkError("no interface named can0")

    monkeypatch.setattr(cli, "SocketCanBus", broken)
    args = ["capture", str(tmp_path / "x"), "--count", "1", "--lock-path", str(tmp_path / "lock")]
    assert cli.main(args) == 2
