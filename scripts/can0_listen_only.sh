#!/usr/bin/env bash
# Bring can0 up in listen-only mode at 250 kbit/s, or leave it down.
#
# Run only through host/camp-tender-can0.service, which sets CAN0_SPI_DEVICE:
# `sudo systemctl restart camp-tender-can0`. bench_can_loopback.sh does the same to
# put can0 back. Needs root.
#
# What this proves: the kernel accepted listen-only and reports it. It does not
# prove that the MCP2515 obeys. TODO(M1B): on the bench, with the Kvaser as the only
# other node, send one frame. The Kvaser must report a missing ACK.
#
# There is no `one-shot on`: the mcp251x driver does not support it (its
# ctrlmode_supported is 3_SAMPLES, LOOPBACK and LISTENONLY, checked in rpi-6.12.y,
# rpi-6.18.y and mainline on 2026-12-21). Asking for it fails with EOPNOTSUPP, and
# can0 would never come up. It costs nothing while can0 is listen-only, because
# nothing is sent. It blocks M5: without one-shot, the controller repeats an
# unacknowledged frame until the link is taken down.

set -euo pipefail
export LC_ALL=C

readonly IFACE=can0
readonly BITRATE=250000

fail() {
    echo "can0_listen_only: $*" >&2
    if ip link set "$IFACE" down; then
        echo "can0_listen_only: $IFACE is DOWN" >&2
    else
        echo "can0_listen_only: could NOT take $IFACE down; unplug it from the bus" >&2
    fi
    exit 1
}

# $1 is the state to require: DOWN, or UP.
verify() {
    ip -details -json link show dev "$IFACE" | python3 -I -c '
import json, sys
want_up, bitrate = sys.argv[1] == "UP", int(sys.argv[2])
link = json.load(sys.stdin)[0]
can = link.get("linkinfo", {}).get("info_data", {})
found = {
    "ctrlmode": can.get("ctrlmode"),
    "bitrate": can.get("bittiming", {}).get("bitrate"),
    "restart_ms": can.get("restart_ms"),
    "txqlen": link.get("txqlen"),
    "up": "UP" in link.get("flags", []),
}
wanted = {
    "ctrlmode": ["LISTEN-ONLY"],
    "bitrate": bitrate,
    "restart_ms": 0,
    "txqlen": 1,
    "up": want_up,
}
if found != wanted:
    sys.exit(f"wanted {wanted}\nfound  {found}")
' "$1" "$BITRATE"
}

[ -e "/sys/class/net/$IFACE" ] || { echo "can0_listen_only: no $IFACE" >&2; exit 1; }

# Set by the systemd unit, so a swapped can0/can1 is caught. See 99-can-spi.rules.
# Required: run without it, the check would be skipped and a swap would pass.
[ -n "${CAN0_SPI_DEVICE:-}" ] || fail "CAN0_SPI_DEVICE is not set; use: systemctl restart camp-tender-can0"
actual=$(basename "$(readlink -f "/sys/class/net/$IFACE/device")")
[ "$actual" = "$CAN0_SPI_DEVICE" ] \
    || fail "$IFACE is on '$actual', expected CAN0_SPI_DEVICE='$CAN0_SPI_DEVICE'"

ip link set "$IFACE" down || fail "cannot take $IFACE down"
# One command, so there is never a moment with the bit rate set and listen-only not.
ip link set "$IFACE" type can bitrate "$BITRATE" restart-ms 0 \
    listen-only on loopback off triple-sampling off || fail "cannot configure $IFACE"
# Nothing should queue for transmit. 1 is the smallest queue; 0 would mean no limit.
ip link set "$IFACE" txqueuelen 1 || fail "cannot set the queue length"
verify DOWN || fail "wrong settings before bringing $IFACE up"
ip link set "$IFACE" up || fail "cannot bring $IFACE up"
verify UP || fail "wrong settings after bringing $IFACE up"
echo "can0_listen_only: $IFACE is up, listen-only, $BITRATE bit/s, no automatic restart"
