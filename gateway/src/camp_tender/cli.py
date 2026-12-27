"""``camp-tenderctl``: receive-only capture, capture comparison, and pairing a first device.

Exit codes: 0 success, 1 frames were lost or the traces differ, 2 bad input or no bus.

Captures use the candump log format, ``(1700000000.123456) can0 123#0102``. Export a
CanKing or Kvaser trace to that format before comparing it.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import re
import sys
import time
from bisect import bisect_left, bisect_right
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import chain, islice
from pathlib import Path
from typing import NamedTuple, TextIO

import segno

from camp_tender.config import ConfigError, Settings
from camp_tender.drivers.ids_can import (
    CanBus,
    CanLinkError,
    InterfaceLock,
    LinkModeError,
    LockHeldError,
    SocketCanBus,
)
from camp_tender.protocol.ids_can_codec import CanFrame, decode_broadcast, decode_directed

EXIT_OK = 0
EXIT_DIFFERENT = 1
EXIT_ERROR = 2

_ERROR_FLAG = 0x2000_0000
_MAX_LINE = 512
_MAX_DISTINCT_IDS = 65_536


class InputError(Exception):
    """Bad input, reported in one line without a stack trace."""


# --- candump log format ----------------------------------------------------------------


type FrameKey = tuple[int, bool, bool, bytes]


class LogFrame(NamedTuple):
    timestamp: float
    can_id: int
    extended: bool
    remote: bool
    error: bool
    data: bytes

    @property
    def key(self) -> FrameKey:
        return self.can_id, self.extended, self.remote, self.data


_LINE = re.compile(
    r"\((\d{1,12}(?:\.\d{1,9})?)\)\s+\S+\s+"
    r"([0-9A-Fa-f]{3}|[0-9A-Fa-f]{8})#(?:(R)[0-8]?|((?:[0-9A-Fa-f]{2}){0,8}))(?:\s+[TR])?\s*"
)


def format_log_line(frame: CanFrame, interface: str) -> str:
    timestamp = frame.host_timestamp if frame.host_timestamp is not None else time.time()
    if frame.is_error:
        can_id = f"{frame.arbitration_id | _ERROR_FLAG:08X}"
    else:
        can_id = f"{frame.arbitration_id:0{8 if frame.is_extended else 3}X}"
    payload = "R" if frame.is_remote else frame.data.hex().upper()
    return f"({timestamp:.6f}) {interface} {can_id}#{payload}\n"


def read_log(path: Path) -> Iterator[LogFrame]:
    """Yield frames one at a time, so that a capture of any size fits in memory."""
    try:
        with path.open(encoding="ascii", errors="replace") as file:
            number = 0
            while line := file.readline(_MAX_LINE):
                number += 1
                if not line.strip():
                    continue
                match = _LINE.fullmatch(line)
                if match is None:
                    raise InputError(f"{path}, line {number}: not a candump log line")
                stamp, digits, remote, payload = match.groups()
                raw = int(digits, 16)
                extended = len(digits) == 8
                error = extended and bool(raw & _ERROR_FLAG)
                can_id = raw & 0x1FFF_FFFF
                if raw >= 1 << 30 or (not extended and raw > 0x7FF):
                    raise InputError(f"{path}, line {number}: CAN ID out of range")
                yield LogFrame(
                    float(stamp),
                    can_id,
                    extended,
                    remote is not None,
                    error,
                    bytes.fromhex(payload or ""),
                )
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc.strerror or exc}") from exc


# --- capture ---------------------------------------------------------------------------


@dataclass
class CaptureResult:
    frames: int = 0
    error_frames: int = 0
    dropped: int | None = None
    """None means the kernel did not say, so loss cannot be ruled out."""


def capture(
    bus: CanBus,
    out: TextIO,
    interface: str,
    *,
    duration_s: float | None,
    count: int | None,
    clock: Callable[[], float] = time.monotonic,
) -> CaptureResult:
    """Write frames until a limit is reached or Ctrl+C. Never sends."""
    result = CaptureResult()
    deadline = math.inf if duration_s is None else clock() + duration_s
    try:
        while count is None or result.frames + result.error_frames < count:
            remaining = deadline - clock()
            if remaining <= 0:
                break
            frame = bus.recv(min(0.5, remaining))
            if frame is None:
                continue
            out.write(format_log_line(frame, interface))
            if frame.is_error:
                result.error_frames += 1
            else:
                result.frames += 1
    except KeyboardInterrupt:
        pass  # A normal way to finish. What was received is already written.
    result.dropped = getattr(bus, "rx_dropped", 0)
    return result


def _cmd_capture(args: argparse.Namespace) -> int:
    if args.duration is None and args.count is None:
        raise InputError("give --duration, --count or both")
    lock = InterfaceLock(args.lock_path or Path(f"/run/camp-tender/{args.interface}.lock"))
    lock.acquire()
    try:
        bus = SocketCanBus(
            args.interface, listen_only=True, kernel_listen_only=not args.bench_normal_mode
        )
        try:
            # Mode "x" so that an earlier capture is never overwritten.
            with args.output.open("x", encoding="ascii", newline="\n") as out:
                result = capture(
                    bus, out, args.interface, duration_s=args.duration, count=args.count
                )
        except OSError as exc:
            raise InputError(f"cannot write {args.output}: {exc.strerror or exc}") from exc
        finally:
            bus.shutdown()
    finally:
        lock.release()
    print(
        f"{result.frames} frames, {result.error_frames} error frames, "
        f"{'unknown' if result.dropped is None else result.dropped} dropped: {args.output}"
    )
    if result.dropped is None:
        print("frames may have been lost, do not use this capture as evidence", file=sys.stderr)
        return EXIT_DIFFERENT
    if result.dropped:
        print("frames were lost, do not use this capture as evidence", file=sys.stderr)
        return EXIT_DIFFERENT
    return EXIT_OK


# --- frame-diff ------------------------------------------------------------------------


@dataclass
class IdSummary:
    """Every value each payload byte took, as a 256-bit set per byte position."""

    count: int = 0
    lengths: set[int] = field(default_factory=set)
    values: list[int] = field(default_factory=lambda: [0] * 8)


type IdKey = tuple[bool, int]


def summarize(frames: Iterable[LogFrame]) -> dict[IdKey, IdSummary]:
    summary: dict[IdKey, IdSummary] = {}
    for frame in frames:
        if frame.error or frame.remote:
            continue
        key = (frame.extended, frame.can_id)
        entry = summary.get(key)
        if entry is None:
            if len(summary) >= _MAX_DISTINCT_IDS:
                raise InputError(f"more than {_MAX_DISTINCT_IDS} distinct IDs: not a coach capture")
            entry = summary[key] = IdSummary()
        entry.count += 1
        entry.lengths.add(len(frame.data))
        for position, value in enumerate(frame.data):
            entry.values[position] |= 1 << value
    return summary


def _describe_id(key: IdKey) -> str:
    extended, can_id = key
    frame = CanFrame(can_id, extended, b"", 0.0)
    broadcast, directed = decode_broadcast(frame), decode_directed(frame)
    if broadcast is not None:
        return f"{can_id:03X} (type {broadcast.message_type}, from {broadcast.source:02X})"
    if directed is not None:
        return (
            f"{can_id:08X} (type {directed.message_type}, {directed.source:02X} to "
            f"{directed.target:02X}, data {directed.message_data:02X})"
        )
    return f"{can_id:X}"


def _describe_values(bits: int) -> str:
    values = [value for value in range(256) if bits >> value & 1]
    text = " ".join(f"{value:02X}" for value in values[:16])
    if len(values) > 16:
        text += f" and {len(values) - 16} more"
    return text or "-"


def diff_summaries(before: dict[IdKey, IdSummary], after: dict[IdKey, IdSummary]) -> list[str]:
    lines = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        name = _describe_id(key)
        if old is None or new is None:
            side, only = ("after", new) if old is None else ("before", old)
            if only is not None:
                lines.append(f"{name}: only in {side}, {only.count} frames")
            continue
        if old.lengths != new.lengths:
            lines.append(
                f"{name}: length {sorted(old.lengths)} before, {sorted(new.lengths)} after"
            )
        for position, (was, now) in enumerate(zip(old.values, new.values, strict=True)):
            if was != now:
                lines.append(
                    f"{name}: byte {position}: only before {_describe_values(was & ~now)}, "
                    f"only after {_describe_values(now & ~was)}"
                )
    return lines


def _cmd_frame_diff(args: argparse.Namespace) -> int:
    before, after = summarize(read_log(args.before)), summarize(read_log(args.after))
    for path, summary in ((args.before, before), (args.after, after)):
        if not summary:
            raise InputError(f"{path} contains no data frames")
    lines = diff_summaries(before, after)
    print("\n".join(lines) if lines else "no differences")
    return EXIT_OK


# --- trace-compare ---------------------------------------------------------------------

_HEAD_FRAMES = 2000
_MAX_REPEATS = 200
_BIN_S = 0.005
_MAX_PENDING = 100_000


@dataclass
class Spread:
    """Running mean and deviation (Welford), so nothing needs to be kept."""

    count: int = 0
    mean: float = 0.0
    low: float = math.inf
    high: float = -math.inf
    _squares: float = 0.0

    def add(self, value: float) -> None:
        self.count += 1
        delta = value - self.mean
        self.mean += delta / self.count
        self._squares += delta * (value - self.mean)
        self.low = min(self.low, value)
        self.high = max(self.high, value)

    @property
    def deviation(self) -> float:
        return math.sqrt(self._squares / self.count) if self.count else 0.0


@dataclass
class CompareResult:
    golden: int = 0
    gateway: int = 0
    matched: int = 0
    missing: int = 0
    extra: int = 0
    reordered: int = 0
    outside: int = 0
    first_offset: float = 0.0
    last_offset: float = 0.0
    residual: Spread = field(default_factory=Spread)
    """How far each match was from the clock offset at that moment."""

    @property
    def clean(self) -> bool:
        return self.matched > 0 and not (self.missing or self.extra or self.reordered)


class _Pending:
    """An unresolved frame. ``partner`` is the matching frame's position in the gateway."""

    __slots__ = ("frame", "partner", "position")

    def __init__(self, frame: LogFrame, position: int) -> None:
        self.frame = frame
        self.position = position
        self.partner: int | None = None


type Waiting = dict[FrameKey, deque[_Pending]]


def estimate_offset(golden: Sequence[LogFrame], gateway: Sequence[LogFrame]) -> float:
    """Gateway clock minus golden clock, from the first frames of each trace.

    The bus is mostly periodic, so shifting by a whole period also lines up most frames.
    The true offset is the one that explains nearly every frame in the overlap, with the
    least jitter; the number of pairs alone would favour a wrong shift with more overlap.
    """
    times: dict[FrameKey, list[float]] = {}
    for frame in gateway:
        times.setdefault(frame.key, []).append(frame.timestamp)
    # Content repeated more often than the limit says little about the alignment.
    pairs = sorted(
        timestamp - frame.timestamp
        for frame in golden
        for timestamp in times.get(frame.key, [])[:_MAX_REPEATS]
    )
    if not pairs:
        raise InputError("the traces have no frame in common at their start")
    votes = Counter(math.floor(delta / _BIN_S) for delta in pairs)
    # Two neighbouring bins, so that a cluster on a boundary is not split.
    support = {b: votes[b] + votes.get(b + 1, 0) for b in votes}
    enough = max(support.values()) / 2
    golden_times = sorted(frame.timestamp for frame in golden)
    gateway_times = sorted(frame.timestamp for frame in gateway)

    def score(candidate: int) -> tuple[float, float, int, float]:
        cluster, offset = _cluster(pairs, candidate)
        overlap = bisect_right(golden_times, gateway_times[-1] - offset + _BIN_S) - bisect_left(
            golden_times, gateway_times[0] - offset - _BIN_S
        )
        explained = min(1.0, len(cluster) / max(1, overlap))
        middle = cluster[len(cluster) // 10 : len(cluster) - len(cluster) // 10]
        jitter = middle[-1] - middle[0]
        return round(explained, 2), -round(jitter, 4), len(cluster), -abs(offset)

    candidates = [b for b, count in support.items() if count >= enough]
    return _cluster(pairs, max(candidates, key=score))[1]


def _cluster(pairs: Sequence[float], first_bin: int) -> tuple[Sequence[float], float]:
    """The time differences in two neighbouring bins, and their median."""
    low = bisect_left(pairs, first_bin, key=lambda d: math.floor(d / _BIN_S))
    high = bisect_right(pairs, first_bin + 1, key=lambda d: math.floor(d / _BIN_S))
    cluster = pairs[low:high]
    return cluster, cluster[len(cluster) // 2]


class TraceComparer:
    """Match two traces in time order, holding only frames within the tolerance."""

    def __init__(self, offset: float, tolerance_s: float, *, ignore_edges: bool = False) -> None:
        self.result = CompareResult(first_offset=offset, last_offset=offset)
        self._tolerance = tolerance_s
        self._golden: deque[_Pending] = deque()
        self._gateway: deque[_Pending] = deque()
        self._open_golden: Waiting = {}
        self._open_gateway: Waiting = {}
        self._furthest = -1
        self._ignore_edges = ignore_edges
        # Unmatched frames since the last match. They are only an edge if no match follows.
        self._golden_run = 0
        self._gateway_run = 0
        self._gateway_matched = False

    @property
    def offset(self) -> float:
        return self.result.last_offset

    def add_golden(self, frame: LogFrame) -> None:
        item = _Pending(frame, self.result.golden)
        self.result.golden += 1
        self._golden.append(item)
        other = self._take(self._open_gateway, frame, frame.timestamp + self.offset)
        if other is None:
            self._open_golden.setdefault(frame.key, deque()).append(item)
        else:
            self._pair(item, other)
        self._check_bound()

    def add_gateway(self, frame: LogFrame) -> None:
        item = _Pending(frame, self.result.gateway)
        self.result.gateway += 1
        self._gateway.append(item)
        other = self._take(self._open_golden, frame, frame.timestamp - self.offset)
        if other is None:
            self._open_gateway.setdefault(frame.key, deque()).append(item)
        else:
            self._pair(other, item)
        self._check_bound()

    def settle(self, now: float) -> None:
        """Resolve everything too old to still find a partner. ``now`` is golden time."""
        limit = now - 2 * self._tolerance
        while self._golden:
            item = self._golden[0]
            if item.partner is None:
                if item.frame.timestamp >= limit:
                    break
                self._forget(self._open_golden, item)
                self._golden_run += 1
            else:
                if self._furthest < 0 and self._ignore_edges:
                    self.result.outside += self._golden_run
                else:
                    self.result.missing += self._golden_run
                self._golden_run = 0
                if item.partner < self._furthest:
                    self.result.reordered += 1
                self._furthest = max(self._furthest, item.partner)
            self._golden.popleft()
        while self._gateway:
            item = self._gateway[0]
            if item.partner is None:
                if item.frame.timestamp - self.offset >= limit:
                    break
                self._forget(self._open_gateway, item)
                self._gateway_run += 1
            else:
                if not self._gateway_matched and self._ignore_edges:
                    self.result.outside += self._gateway_run
                else:
                    self.result.extra += self._gateway_run
                self._gateway_matched = True
                self._gateway_run = 0
            self._gateway.popleft()

    def finish(self) -> None:
        """Both traces have ended: resolve what is left."""
        self.settle(math.inf)
        if self._ignore_edges:
            self.result.outside += self._golden_run + self._gateway_run
        else:
            self.result.missing += self._golden_run
            self.result.extra += self._gateway_run
        self._golden_run = self._gateway_run = 0

    def _take(
        self,
        waiting: Waiting,
        frame: LogFrame,
        expected: float,
    ) -> _Pending | None:
        """The oldest waiting frame with this content near enough in time."""
        queue = waiting.get(frame.key, ())
        for item in queue:
            if abs(item.frame.timestamp - expected) <= self._tolerance:
                self._forget(waiting, item)
                return item
        return None

    def _pair(self, golden: _Pending, gateway: _Pending) -> None:
        golden.partner, gateway.partner = gateway.position, golden.position
        self.result.matched += 1
        residual = gateway.frame.timestamp - golden.frame.timestamp - self.offset
        self.result.residual.add(residual)
        # Follow slow drift between the two clocks without chasing single-frame jitter.
        self.result.last_offset += 0.05 * residual

    @staticmethod
    def _forget(waiting: Waiting, item: _Pending) -> None:
        queue = waiting[item.frame.key]
        queue.remove(item)
        if not queue:
            del waiting[item.frame.key]

    def _check_bound(self) -> None:
        if len(self._golden) + len(self._gateway) > _MAX_PENDING:
            raise InputError("too many frames within one tolerance window: check the timestamps")


def compare_traces(
    golden: Iterable[LogFrame],
    gateway: Iterable[LogFrame],
    *,
    tolerance_s: float = 0.05,
    offset: float | None = None,
    ignore_edges: bool = False,
) -> CompareResult:
    golden_frames = (frame for frame in golden if not frame.error)
    gateway_frames = (frame for frame in gateway if not frame.error)
    golden_head = list(islice(golden_frames, _HEAD_FRAMES))
    gateway_head = list(islice(gateway_frames, _HEAD_FRAMES))
    if not golden_head or not gateway_head:
        raise InputError("a trace contains no frames")
    if offset is None:
        offset = estimate_offset(golden_head, gateway_head)
    comparer = TraceComparer(offset, tolerance_s, ignore_edges=ignore_edges)
    left, right = chain(golden_head, golden_frames), chain(gateway_head, gateway_frames)
    g, w = next(left, None), next(right, None)
    while True:
        gateway_time = math.inf if w is None else w.timestamp - comparer.offset
        if g is not None and g.timestamp <= gateway_time:
            now = g.timestamp
            comparer.add_golden(g)
            g = next(left, None)
        elif w is not None:
            now = gateway_time
            comparer.add_gateway(w)
            w = next(right, None)
        else:
            break
        comparer.settle(now)
    comparer.finish()
    return comparer.result


def _cmd_trace_compare(args: argparse.Namespace) -> int:
    result = compare_traces(
        read_log(args.golden),
        read_log(args.gateway),
        tolerance_s=args.tolerance_ms / 1000,
        offset=args.offset,
        ignore_edges=args.ignore_edges,
    )
    print(f"golden {result.golden} frames, gateway {result.gateway}, matched {result.matched}")
    print(f"missing {result.missing}, extra {result.extra}, reordered {result.reordered}")
    if args.ignore_edges:
        print(f"unmatched at the start or end, ignored: {result.outside}")
    if result.matched:
        drift_ms = (result.last_offset - result.first_offset) * 1000
        spread = result.residual
        print(
            f"clock offset {result.first_offset:.6f} s, drift {drift_ms:+.3f} ms; timing error "
            f"ms: mean {spread.mean * 1000:+.3f}, min {spread.low * 1000:+.3f}, "
            f"max {spread.high * 1000:+.3f}, deviation {spread.deviation * 1000:.3f}"
        )
    if not result.clean:
        print("FAIL: the gateway trace does not match the golden trace")
        return EXIT_DIFFERENT
    print("PASS")
    return EXIT_OK


# --- command line ----------------------------------------------------------------------


def _cmd_pair(args: argparse.Namespace) -> int:
    """Ask the running gateway, with its own API token, and show the answer as a QR code."""
    settings = Settings.from_env()
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(settings.api_host, settings.api_host)  # noqa: S104
    connection = http.client.HTTPConnection(host, settings.api_port, timeout=10)
    try:
        connection.request(
            "POST",
            "/api/v1/pairing-codes",
            json.dumps({"origin": args.address.rstrip("/")}),
            {
                "Authorization": f"Bearer {settings.api_token.get_secret_value()}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        status, answer = response.status, json.loads(response.read())
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise InputError(f"the gateway did not answer: {exc}") from exc
    finally:
        connection.close()
    if status != 201:
        raise InputError(f"the gateway refused: {answer.get('detail') or answer.get('reason')}")
    segno.make(answer["url"], error="m", micro=False).terminal(compact=True)
    seconds = answer["expires_in_ms"] // 1000
    print(f"Scan this with the new device within {seconds} s, or open this link there:")
    print(answer["url"])
    return EXIT_OK


def _positive_float(text: str) -> float:
    value = float(text)
    if not 0 < value < math.inf:
        raise ValueError(text)
    return value


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise ValueError(text)
    return value


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="camp-tenderctl", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    record = commands.add_parser(
        "capture", help="record a CAN interface, receive-only; the gateway must be stopped"
    )
    record.add_argument("output", type=Path, help="new file to write")
    record.add_argument("--interface", default="can0")
    record.add_argument("--duration", type=_positive_float, metavar="SECONDS")
    record.add_argument("--count", type=_positive_int, metavar="FRAMES")
    record.add_argument("--lock-path", type=Path, help="default: /run/camp-tender/<interface>.lock")
    record.add_argument(
        "--bench-normal-mode",
        action="store_true",
        help="bench only: expect a controller that is not listen-only and so acknowledges "
        "frames. This command still sends nothing",
    )
    record.set_defaults(run=_cmd_capture)

    diff = commands.add_parser(
        "frame-diff", help="show which IDs and bytes differ, after toggling one thing"
    )
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.set_defaults(run=_cmd_frame_diff)

    compare = commands.add_parser(
        "trace-compare", help="check a gateway capture against a Kvaser golden trace"
    )
    compare.add_argument("golden", type=Path)
    compare.add_argument("gateway", type=Path)
    compare.add_argument("--tolerance-ms", type=_positive_float, default=50.0)
    compare.add_argument(
        "--offset",
        type=_finite_float,
        metavar="SECONDS",
        help="gateway clock minus golden clock; estimated from the first frames if not given",
    )
    compare.add_argument(
        "--ignore-edges",
        action="store_true",
        help="do not count frames from before or after the time both traces cover. Check the "
        "reported number: a gateway that stopped early looks the same",
    )
    compare.set_defaults(run=_cmd_trace_compare)

    pair = commands.add_parser(
        "pair", help="show a QR code that adds a device; run it where the gateway runs"
    )
    pair.add_argument("address", help="where devices open the web UI, such as https://name")
    pair.set_defaults(run=_cmd_pair)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run: Callable[[argparse.Namespace], int] = args.run
    try:
        return run(args)
    except (InputError, ConfigError, CanLinkError, LinkModeError, LockHeldError) as exc:
        print(f"camp-tenderctl: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
