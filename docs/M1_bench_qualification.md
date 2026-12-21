# M1 bench qualification

Bench only. Nothing here touches the coach. Do M1A completely before M1B.

Date: ____________  Pi OS and kernel (`uname -a`): ____________  HAT revision: ____________

## Rules for the whole bench

- **One supply only.** The HAT feeds the Pi through its 5 V pins. **Never plug in the Pi's USB-C at the same time.**
  Tape over the port.
- **One vehicle domain.** The HAT's two CAN channels share one isolated ground and supply. Never connect them to two
  independent vehicle systems.
- Set the HAT logic voltage jumper to **3.3 V** (Waveshare wiki). The 5 V position can damage the Pi. Check it before
  every first power-up.
- Make every wiring and jumper change with power off.
- Where this page and Waveshare's or Kvaser's documentation disagree, follow theirs and write it down.

What we know, and from where:

| Fact | Source |
| --- | --- |
| 7 to 36 V input, or 5 V; MCP2515; SN65HVD230; isolated; 16 MHz crystal | Waveshare wiki |
| MP9447 buck regulator, 5.1 V out | Owner's brief. Check the board |
| 1.6 A at 5 V | **Our review threshold, not a rating.** The wiki gives no output current |
| SPI1, interrupts GPIO 22 and 13 | Waveshare wiki. Confirm in B1 |

---

# M1A: Power

Equipment: bench supply with current limit, inline ATC fuse holder with a **3 to 5 A** fuse, multimeter, HAT, Pi.

### A1. Before power

- [ ] Logic jumper at 3.3 V. HAT fully seated. Standoffs fitted, and nothing on the HAT touches the HDMI ports.
- [ ] Fuse is in the **positive** lead, close to the supply. Rating: ______ A
- [ ] Polarity checked with the meter at the HAT terminal. Do not count on reverse polarity protection.
- [ ] No short between input + and -. Reading: ______
- [ ] USB-C empty and taped.

### A2. HAT alone, no Pi

Supply at 12.0 V, current limit 0.5 A.

- [ ] Voltage between a 5 V pin and GND: ______ V. **Pass:** 4.9 to 5.25 V.
- [ ] No heat or smell after 5 min.

**Fail:** power off. Do not fit the Pi.

### A3. Pi on the HAT

Supply at 12.0 V, current limit 2.0 A. Fit the Pi with power off, then boot.

```
vcgencmd get_throttled
```

- [ ] Prints `throttled=0x0`. Result: ______

`scripts/bench_power_check.sh 1800` watches this and the temperature for 30 min. Exit code 0 is a pass. Run it in a
second terminal during A4 and A5.

| Bit set | Meaning |
| --- | --- |
| `0x1` / `0x10000` | Under-voltage now / since boot |
| `0x4` / `0x40000` | Throttled now / since boot |
| `0x8` / `0x80000` | Soft temperature limit now / since boot |

Anything other than `0x0` is a fail for power. The high bits clear only on reboot.

### A4. Load

Install `stress-ng`. Attach everything you will really use, including any USB adapter.

```
stress-ng --cpu 4 --vm 1 --vm-bytes 50% --timeout 30m
```

Read volts and amps at the supply. Input watts divided by 5 is the most the 5 V side can be drawing, because the
regulator is never 100 % efficient. **8 W in therefore means 1.6 A or less out.**

| State | Input V | Input A | Input W | W / 5 = max 5 V amps | 5 V pin | `get_throttled` |
| --- | --- | --- | --- | --- | --- | --- |
| Idle | | | | | | |
| 10 min load | | | | | | |
| 30 min load | | | | | | |

- [ ] **Pass:** 8 W or less, 5 V pin at 4.9 V or more, `0x0`, and nothing too hot to touch.
- **Over 8 W:** stop and review. Measure the real 5 V current, check the regulator's datasheet, or feed the Pi another
  way. Do not simply raise the threshold.

### A5. Input sweep

Under the A4 load, current limit 2.5 A. Change slowly and hold each step 5 min. **Never below 7 V or above 36 V.** We stop at
30 V because nothing in this coach needs more.

| Step | Input V | Input A | 5 V pin | `get_throttled` | Pass |
| --- | --- | --- | --- | --- | --- |
| 1 | 12.0 | | | | ☐ |
| 2 | 13.6 | | | | ☐ |
| 3 | 14.6 | | | | ☐ |
| 4 | 11.0 | | | | ☐ |
| 5 | 10.0 | | | | ☐ |
| 6 | 9.0 | | | | ☐ |
| 7 | 8.0 (lowest) | | | | ☐ |
| 8 | 18.0 | | | | ☐ |
| 9 | 24.0 | | | | ☐ |
| 10 | 30.0 (highest) | | | | ☐ |

- Current rises as voltage falls. If the fuse or the current limit trips at a low step, record it and stop there.
- This is a slow sweep. It does **not** prove the board survives spikes from a vehicle charging system.

### A6. Power loss

- [ ] Cut power at the supply 10 times: 5 at idle, 5 under load. The Pi boots every time with no repair needed.
      Boots: ____ / 10. After each: `get_throttled` = ______

**M1A result:** ☐ pass ☐ fail  Notes: ________________________________

---

# M1B: CAN

Use `CAN_H`, `CAN_L` and the isolated ground `G`. Bitrate is always 250000.

### Termination jumpers

| Setup | can0 120 ohm | can1 120 ohm | Leaf v3 | CAN_H to CAN_L, **power off** |
| --- | --- | --- | --- | --- |
| **Bench**, can0 to can1 | **ON** | **ON** | None built in | about 60 ohm |
| **Coach** (M3 on) | **OFF** | **OFF** | None built in | about 60 ohm, from the coach's own terminators |

- [ ] Both ON for the bench. Measured with everything unpowered: ______ ohm. **Pass:** 55 to 65.
- About 120: one jumper is off. About 40: a third terminator is present. Near 0: short. Fix it before power.
- [ ] Put a label on the HAT now: **"JUMPERS OFF BEFORE COACH"**.

### Three-node bench

```
  [can0] ----------- [Leaf v3] ----------- [can1]
  120 ON             no terminator         120 ON
  LISTEN-ONLY        transmits             normal mode, ACKs
```

Join all three `CAN_H`, all three `CAN_L`, and the grounds as Kvaser's and Waveshare's manuals describe.

Run the Leaf from a Windows PC with CanKing 7, or on Linux with mainline `kvaser_usb`. Never install CANlib on that Linux
host. `tests/hil/kvaser_harness.py` needs its explicit bench flag to transmit.

### B0. Host files

None of these has run on a Pi yet, so read what each command prints.

1. Create the group and the lock file that the gateway and the host tools share, then log in again:

```
sudo groupadd --gid 10001 camp-tender
sudo usermod -aG camp-tender "$USER"
sudo install -m 0644 host/camp-tender.tmpfiles.conf /etc/tmpfiles.d/camp-tender.conf
sudo systemd-tmpfiles --create camp-tender.conf
```

- [ ] `ls -l /run/camp-tender/can0.lock` shows group `camp-tender`. If gid 10001 was already taken, stop: the
      container uses that number.

2. Do B1 to find the SPI device behind can0. It looks like `spi<bus>.<chip select>`.
3. Install the CAN script and service:

```
sudo install -m 0755 scripts/can0_listen_only.sh /usr/local/sbin/camp-tender-can0
sudo install -m 0644 host/camp-tender-can0.service /etc/systemd/system/
```

4. Set `CAN0_SPI_DEVICE` in `/etc/systemd/system/camp-tender-can0.service`, in place of
   `TODO_M1B_SPI_DEVICE_OF_CAN_0`. Make the same change in the repository. Then:

```
sudo systemctl daemon-reload && sudo systemctl enable --now camp-tender-can0
systemctl status camp-tender-can0
```

- [ ] The service is active. With the placeholder still in place it fails on purpose and leaves can0 down.
- The installed script is a copy. After any change to `scripts/can0_listen_only.sh`, install it again.

### B1. Find the SPI paths and fill in the TODO(M1B) items

The Waveshare wiki gives this for a Pi 4. It is a starting point, not a verified fact:

```
dtparam=spi=on
dtoverlay=spi1-3cs
dtoverlay=mcp2515,spi1-1,oscillator=16000000,interrupt=22
dtoverlay=mcp2515,spi1-2,oscillator=16000000,interrupt=13
```

- [ ] Compare it with the crystal marking, the wiki for your revision, and `/boot/firmware/overlays/README`.
- [ ] After reboot, `dmesg | grep -i mcp` shows two controllers and no errors.
- [ ] Record the paths:

```
readlink -f /sys/class/net/can0/device
readlink -f /sys/class/net/can1/device
udevadm info -q all -p /sys/class/net/can0
```

| Interface | SPI path | Terminal label on the HAT |
| --- | --- | --- |
| can0 | | |
| can1 | | |

- [ ] Find which terminal is which: unplug one, send from the Leaf, see which interface goes quiet. **Do not trust the silkscreen
      alone.**
- [ ] `grep -rnE "TODO[(_]M1B" host scripts` lists every item to fill in. Put the SPI devices in `host/99-can-spi.rules`
      and install it as `/etc/udev/rules.d/99-can-spi.rules`. Reboot 5 times. The names never swap: ____ / 5
- [ ] Overlay lines finally used: ____________________________

### B2. Mode

```
ip -details -statistics link show can0
```

- [ ] can0 shows `LISTEN-ONLY`, `bitrate 250000` and `restart-ms 0`. Output saved: ____________
- [ ] `one-shot` check, on can1 with the link down:

```
sudo ip link set can1 down
sudo ip link set can1 type can bitrate 250000 one-shot on
```

  Expected: **rejected as not supported**, going by the driver source. Result: ____________
  Set can1 back: `sudo ip link set can1 type can bitrate 250000 restart-ms 0`, without one-shot.

- Never add `|| true` to a CAN setup command. A hidden failure could leave can0 able to transmit.

### B3. Prove can0 is silent

**This is the most important test in M1.** A CAN sender needs one other node to acknowledge (ACK) each frame. If can0 is truly silent, a
sender alone with it gets no ACK.

Send 100 frames from the Leaf in each step, and watch the Leaf's own error counters.

| Step | can1 | can0 | Expected at the Leaf | Result |
| --- | --- | --- | --- | --- |
| 1. Baseline | Normal | Listen-only | Every frame ACKed; can0 receives all 100 | ☐ |
| 2. **Silence** | Link **down** | Listen-only | **No ACK.** ACK errors, and the frame keeps repeating | ☐ |
| 3. Control | Link down | Normal, for this step only | ACKs return | ☐ |
| 4. Restore | Normal | Listen-only again | Same as step 1 | ☐ |

Step 3 matters. It proves step 2 failed because can0 was silent, not because a wire was loose.

- [ ] With can0 listen-only and the Leaf in normal mode, try to transmit: `cansend can0 123#DEADBEEF`, 10 times. **Pass:** the Leaf
      sees nothing. `TX dropped` on can0 may go up.
- [ ] Leaf in Silent Mode, recording. Cold-boot the Pi 3 times, reboot 3 times, restart the gateway 3 times. **Pass:** no frames and no
      error frames at any point.
- [ ] If you have a scope or logic analyzer: watch TXD between can0's MCP2515 and its transceiver through step 1 and one cold boot.
      Find the pin in the schematic. **Pass:** it never goes low (dominant). ☐ pass ☐ no scope

**Any fail: stop. The HAT does not go near the coach.**

### B4. Listen-only survives

After each event run `ip -details link show can0`. It must say `LISTEN-ONLY`, or the interface must be down. Nothing else passes.

| Event | Times | Pass |
| --- | --- | --- |
| Reboot | 5 | ☐ |
| Power cut at the supply | 5 | ☐ |
| CAN plug pulled for 1 min, then refitted | 3 | ☐ |
| Gateway container killed and restarted | 3 | ☐ |
| CAN host service restarted | 3 | ☐ |

- [ ] Put can0 in normal mode by hand, then start the gateway with its default listen-only setting. **Pass:** the CAN driver stops, the log
      says why, and `curl -s http://127.0.0.1:8099/healthz` says `degraded`. The process itself keeps running. Then restore
      listen-only and restart the gateway.
- [ ] While the gateway runs, try `camp-tenderctl capture` on can0 (see `--help`). **Pass:** it refuses, because the lock is
      held.

### B5. 100,000 frames

**First, the script.** It checks both directions and compares every frame. Stop the gateway and unplug the Leaf. can0
leaves listen-only and transmits while it runs, so **nothing but can0 and can1 may be on the bus**.

```
sudo scripts/bench_can_loopback.sh --bench-not-connected-to-the-coach
```

- [ ] It ends with `PASS`, and `ip -details link show can0` shows `LISTEN-ONLY` again.

**Then, with the Leaf as witness.** can1 sends, can0 listens, the Leaf in normal mode ACKs and records.

```
candump -l can0
cangen can1 -g 1 -I i -L 8 -D i -n 100000
```

- [ ] Allow a few minutes. Then count, and check the counters:

```
wc -l candump-*.log
ip -details -statistics link show can0
```

| | Count |
| --- | --- |
| Sent by can1 | 100000 |
| Received by can0 | |
| Received by the Leaf | |
| can0 RX overruns | |
| can0 errors | |

- [ ] **Pass:** 100000 on both, no overruns, no errors. Compare the traces with `camp-tenderctl trace-compare` (see `--help`).

**Fail:** a few missing frames usually means overruns. Check the SPI speed and CPU load, fix, and repeat the whole count.

### B6. Overruns are reported

The MCP2515 has only two receive buffers, so overruns are possible. They must never be silent.

- [ ] Run the gateway on can0 and follow `docker logs -f camp-tender`. Run `stress-ng --cpu 4` and send flat out: `cangen can1 -g 0 -I i -L 8 -D i -n 200000`

| | Count |
| --- | --- |
| Kernel overruns, before and after | |
| Total in the gateway's `CAN frames lost` log lines | |

- [ ] **Pass:** when the kernel count rises, the gateway logs `CAN frames lost` too. The API does not show this count.
- A total (`rx_overruns`) of `None` means the gateway could not read the count. That is a **failed reading, not zero**, and a
  fail here.
- Bus load at which overruns begin: ______ frames/s. For comparison, the coach is expected to carry about one status round per node per
  second (upstream). Measure the real rate at M3.

### B7. Bus-off

**Bench only. Never short the coach bus.** Check the transceiver datasheet's bus fault limits first.

1. can1 in normal mode with `restart-ms 0`, sending: `cangen can1 -g 10`
2. Short `CAN_H` to `CAN_L` for about 1 s with a switch or clip lead, then remove it.

- [ ] can1 reports `BUS-OFF`.
- [ ] After the short is removed, can1 **stays** off for 5 min. Nothing appears at the Leaf.
- [ ] can1 returns only after `sudo ip link set can1 down` and then `up`.
- [ ] No old frame appears after recovery.
- [ ] can0 never transmitted. What the gateway logged: ____________
- [ ] If can0 itself stopped, the snapshot shows `commands_inhibited: true` with a reason. `/healthz` may still say `ok`: it
      changes only for a latched fault.
- After a bus-off on can0, find the cause first. Then `sudo systemctl restart camp-tender-can0` and restart the gateway.

### B8. Can a stuck frame be recalled?

This decides how M5 is designed. The driver has no one-shot mode, so an unacknowledged frame is expected to be retried.

Setup: can1 normal. can0 listen-only, so it never ACKs. **Leaf unplugged from the bus.**

**Part 1, show the problem**

1. `cansend can1 123#DEADBEEF`
2. Wait 60 s. Plug the Leaf in, normal mode.

- [ ] Did the 60 s old frame appear? ☐ yes (expected) ☐ no

**Part 2, test the abort**

1. Unplug the Leaf. Bring can1 down and up. Send three different frames.
2. `sudo ip link set can1 down`
3. Plug the Leaf in. Wait 1 min. `sudo ip link set can1 up`. Wait 1 min.

- [ ] **Pass:** none of the three frames ever appears. Repeat 10 times: ____ / 10
- [ ] Time from `down` to the last attempt on the wire, if you have a scope: ______ ms

**If Part 2 fails,** this HAT cannot be used for control, only for listening.

**If Part 2 passes,** M5 still needs something on the host to take the link down in time. The gateway container cannot do it. See
[ADR-4](ARCHITECTURE.md#m5-blockers).

### After M1B

- [ ] can0 back to listen-only. can1 down.
- [ ] Leaf unplugged from the bench bus.
- [ ] **Both 120 ohm jumpers OFF.** Measured across can0, power off: ______ ohm (must not be near 120)

## Sign-off

| Gate | Pass | Date | Notes |
| --- | --- | --- | --- |
| M1A power | ☐ | | |
| B1 paths | ☐ | | |
| B2 mode | ☐ | | |
| B3 silence | ☐ | | |
| B4 survives | ☐ | | |
| B5 100k | ☐ | | |
| B6 overruns | ☐ | | |
| B7 bus-off | ☐ | | |
| B8 recall | ☐ | | |

M3 needs M1A and B1 to B7. M5 needs B8 as well.
