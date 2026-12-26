#!/usr/bin/env bash
# Watch the Pi's supply and temperature for a while (M1A). Read-only.
#
#   scripts/bench_power_check.sh [seconds]     default 60, at most 3600
#
# Exit status: 0 no problem seen, 1 under-voltage or throttling, 2 could not check.

set -euo pipefail
export LC_ALL=C

readonly INTERVAL=5
duration=${1:-60}
[[ $duration =~ ^[1-9][0-9]{0,3}$ ]] && [ "$duration" -le 3600 ] || {
    echo "usage: $0 [seconds, 1 to 3600]" >&2
    exit 2
}
command -v vcgencmd > /dev/null || { echo "vcgencmd not found: run this on the Pi" >&2; exit 2; }

throttled() {
    local out
    out=$(vcgencmd get_throttled) || return 1
    [[ $out =~ ^throttled=0x[0-9a-fA-F]+$ ]] || return 1
    echo "${out#throttled=}"
}

# Bits as documented by Raspberry Pi: 0-3 are now, 16-19 are since boot.
decode() {
    local value=$(($1)) bit
    local -A names=(
        [0]="under-voltage NOW" [1]="ARM frequency capped NOW"
        [2]="throttled NOW" [3]="soft temperature limit NOW"
        [16]="under-voltage since boot" [17]="ARM frequency capped since boot"
        [18]="throttled since boot" [19]="soft temperature limit since boot"
    )
    for bit in 0 1 2 3 16 17 18 19; do
        if ((value >> bit & 1)); then echo "    bit $bit: ${names[$bit]}"; fi
    done
}

cat << 'NOTES'
A Pi 4 cannot measure its own 5 V rail or its current. It only flags under-voltage,
at roughly 4.63 V. Measure with a meter and write down:
  - volts at the header, pin 2 or 4 (5V) to pin 6 (GND), idle and under load
  - amps into the 12 V to 5 V converter, at its input
TODO(M1B): no current limit is set yet. M1A is being rewritten for the converter
that feeds the Pi's USB-C (as far as its wiki shows, the 2-CH CAN HAT has no
power input of its own).
One supply only: the converter into USB-C. Nothing else may feed the 5 V pins.

NOTES

seen=0
end=$((SECONDS + duration))
while :; do
    flags=$(throttled) || { echo "cannot read get_throttled" >&2; exit 2; }
    seen=$((seen | flags))
    printf '%4ss  throttled=%s  %s  core %s\n' "$SECONDS" "$flags" \
        "$(vcgencmd measure_temp)" "$(vcgencmd measure_volts core)"
    remaining=$((end - SECONDS))
    [ "$remaining" -gt 0 ] || break
    sleep "$((remaining < INTERVAL ? remaining : INTERVAL))"
done

if [ "$seen" -ne 0 ]; then
    printf '\nFAIL: 0x%x\n' "$seen"
    decode "$seen"
    echo "The since-boot bits clear only at a reboot."
    exit 1
fi
echo
echo "PASS: no under-voltage or throttling since boot. The meter readings are still needed."
