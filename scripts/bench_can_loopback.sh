#!/usr/bin/env bash
# M1B bench test: send frames can0 -> can1, then can1 -> can0, and check every one.
#
#   sudo scripts/bench_can_loopback.sh --bench-not-connected-to-the-coach [--frames N]
#
# THIS TRANSMITS. Never run it with either channel connected to the coach.
#
# Wiring: CAN_0 H to CAN_1 H and CAN_0 L to CAN_1 L, nothing else on the pair, both
# HAT 120-ohm jumpers ON (about 60 ohm across H and L, measured with the power off).
#
# N frames go each way (default 100000, about a minute): 250 kbit/s, standard and
# extended, DLC 0 to 8. Every frame must arrive once, in order and unchanged, and no
# error counter may move.
#
# On any exit both links go down first, which discards a frame still being retried
# (the driver has no one-shot mode), and only then is can0 set back to listen-only,
# by restarting camp-tender-can0 (M1 B0), which also checks can0's SPI device.

set -euo pipefail
export LC_ALL=C

readonly LOCK=/run/camp-tender/can0.lock
readonly BITRATE=250000
readonly QUIET_SECONDS=5

die() { echo "bench_can_loopback: $*" >&2; exit 1; }

confirmed=no
frames=100000
while [ $# -gt 0 ]; do
    case $1 in
        --bench-not-connected-to-the-coach) confirmed=yes ;;
        --frames)
            [[ ${2:-} =~ ^[1-9][0-9]{0,6}$ ]] || die "--frames needs a number from 1 to 9999999"
            frames=$2
            shift
            ;;
        *) die "unknown argument: $1" ;;
    esac
    shift
done
[ "$confirmed" = yes ] || die "refusing to transmit. Disconnect BOTH channels from the coach," \
    "then add --bench-not-connected-to-the-coach"
[ "$(id -u)" -eq 0 ] || die "needs root"
for iface in can0 can1; do
    [ -e "/sys/class/net/$iface" ] || die "no $iface"
done
# Checked before anything changes, because the exit puts can0 back through this unit.
# Active means its script has checked can0's SPI device and listen-only (M1 B0).
systemctl is-active --quiet camp-tender-can0 \
    || die "camp-tender-can0 is not active; finish M1 B0 and start it first"

# The gateway and camp-tenderctl take the same lock. Append mode does not truncate it.
exec 9>> "$LOCK" || die "cannot open $LOCK (see host/camp-tender.tmpfiles.conf)"
flock --nonblock 9 || die "something else owns can0; stop camp-tender first"

sender=
# shellcheck disable=SC2329  # called by the EXIT trap
restore() {
    local status=$?
    trap - EXIT
    trap '' INT TERM HUP
    if [ -n "$sender" ]; then kill "$sender" 2> /dev/null || true; fi
    local iface
    for iface in can0 can1; do
        ip link set "$iface" down || {
            echo "bench_can_loopback: could NOT take $iface down; unplug it" >&2
            status=1
        }
    done
    # Listen-only again while down, so that if the unit fails below, bringing can0 up
    # by hand cannot transmit.
    ip link set can0 type can bitrate "$BITRATE" restart-ms 0 listen-only on || {
        echo "bench_can_loopback: could NOT set can0 back to listen-only" >&2
        status=1
    }
    # Then through the unit, which carries CAN0_SPI_DEVICE, so a swapped can0/can1 is
    # still caught. Its script leaves can0 down if it cannot confirm listen-only.
    systemctl restart camp-tender-can0 || {
        echo "bench_can_loopback: camp-tender-can0 failed. Its log:" >&2
        journalctl -u camp-tender-can0 -n 20 --no-pager >&2 || true
        ip -details link show can0 >&2 || true
        status=1
    }
    exit "$status"
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

configure() { # $1: on or off, for listen-only
    local iface
    for iface in can0 can1; do ip link set "$iface" down; done
    for iface in can0 can1; do
        ip link set "$iface" type can bitrate "$BITRATE" restart-ms 0 \
            listen-only "$1" loopback off triple-sampling off
        ip link set "$iface" txqueuelen 100
    done
    for iface in can0 can1; do ip link set "$iface" up; done
}

counters() {
    local iface
    for iface in can0 can1; do
        ip -details -statistics -json link show dev "$iface" | python3 -I -c '
import json, sys
link = json.load(sys.stdin)[0]
print(link["ifname"], "state", link["linkinfo"]["info_data"].get("state"))
print(link["ifname"], json.dumps(link["linkinfo"].get("info_xstats", {}), sort_keys=True))
'
        for name in rx_errors tx_errors rx_dropped tx_dropped rx_over_errors rx_crc_errors; do
            echo "$iface $name $(cat "/sys/class/net/$iface/statistics/$name")"
        done
    done
}

# The coach bus is never quiet: its nodes broadcast about once a second. So listen
# first, without transmitting. This backs up the flag, it does not replace it: a coach
# that is switched off is quiet too.
configure on
echo "Listening for ${QUIET_SECONDS}s: the bench bus must be silent."
python3 -I - "$QUIET_SECONDS" << 'EOF_PY' || die "the bus is not a quiet bench bus"
import select, socket, sys

socks = []
for name in ("can0", "can1"):
    sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
    # Error frames count as traffic: another node may be on the bus at another bit rate.
    sock.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_ERR_FILTER, 0x1FFFFFFF)
    sock.bind((name,))
    socks.append(sock)
ready = select.select(socks, [], [], float(sys.argv[1]))[0]
if ready:
    name = ready[0].getsockname()[0]
    sys.exit(f"traffic on {name}: something else is connected. Nothing was sent.")
EOF_PY

configure off
before=$(counters)
result=0
# In the background, because bash runs a trap only after a foreground command ends: a
# SIGTERM to this script would otherwise not stop the transmitting.
python3 -I - "$frames" << 'EOF_PY' &
import errno, random, socket, struct, sys, threading, time

FRAME = struct.Struct("=IB3x8s")
RECV_TIMEOUT_S = 3.0


def frames(seed, count):
    rng = random.Random(seed)
    for i in range(count):
        extended = i % 2 == 1
        can_id = rng.getrandbits(29) | socket.CAN_EFF_FLAG if extended else rng.getrandbits(11)
        size = i // 2 % 9
        yield FRAME.pack(can_id, size, rng.randbytes(size))


def open_can(name):
    sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind((name,))
    return sock


def receive(sock, seed, count, outcome):
    sock.settimeout(RECV_TIMEOUT_S)
    for i, expected in enumerate(frames(seed, count)):
        try:
            actual = sock.recv(FRAME.size)
        except TimeoutError:
            outcome.append(f"frame {i} never arrived")
            return
        except OSError as error:
            outcome.append(f"receive failed at frame {i}: {error}")
            return
        if actual != expected:
            outcome.append(f"frame {i}: sent {expected.hex()}, got {actual.hex()}")
            return


def run(source, target, seed, count):
    tx, rx, outcome = open_can(source), open_can(target), []
    receiver = threading.Thread(target=receive, args=(rx, seed, count, outcome))
    started = time.monotonic()
    receiver.start()
    for frame in frames(seed, count):
        # A full queue is normal. The receiver ends if frames stop getting through.
        while receiver.is_alive():
            try:
                tx.send(frame)
                break
            except OSError as error:
                if error.errno != errno.ENOBUFS:
                    outcome.append(f"send failed: {error}")
                    break
                time.sleep(0.002)
        if outcome or not receiver.is_alive():
            break
    receiver.join()
    took = time.monotonic() - started
    print(f"{source} -> {target}: {outcome[0] if outcome else f'{count} frames OK'} ({took:.0f}s)")
    return not outcome


count = int(sys.argv[1])
print(f"Sending {count} frames each way.", flush=True)
sys.exit(0 if run("can0", "can1", 1, count) and run("can1", "can0", 2, count) else 1)
EOF_PY
sender=$!
wait "$sender" || result=1
sender=

after=$(counters)
echo "$after"
if [ "$before" != "$after" ]; then
    echo "bench_can_loopback: state or error counters changed:" >&2
    diff <(echo "$before") <(echo "$after") >&2 || true
    result=1
fi
if [ "$result" -eq 0 ]; then echo "PASS"; else echo "FAIL"; fi
exit "$result"
