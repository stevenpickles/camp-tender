# M1 bench qualification

Bench only. Nothing here touches the coach. Do M1A completely before M1B.

**Exception, the owner's decision on 2026-12-26:** M1B bench work may go ahead on converter power before M1A is
finished, with nothing connected to the coach. It needs the A1 fuse, or a bench supply with its current limit set and
somebody there. M3 still waits for M1A.

Date: ____________  Pi OS and kernel (`uname -a`): ____________  HAT revision: ____________

## Rules for the whole bench

- **One supply only.** The 12 V to 5 V converter feeds the Pi's USB-C, and the HAT runs from the Pi's 5 V header.
  **Nothing else may feed the 5 V pins.** The 2-CH CAN HAT has no power input of its own (schematic). Its 9-pin breakout
  header, P12, brings the Pi's 5 V out on pin 1: never feed 5 V in there.
- **One vehicle domain.** The HAT's two CAN channels share one isolated ground and one isolated supply (schematic: `SGND`
  and U6). Never connect them to two independent vehicle systems.
- Set the HAT logic voltage jumper to **3.3 V** (Waveshare wiki). In the 5 V position the controllers run at 5 V and drive
  5 V into the Pi's pins (schematic: P11), which can damage it. Check it before every first power-up.
- Make every wiring and jumper change with power off. **The only exceptions are the steps in B1, B4, B7 and B8 that say
  to plug, unplug or short the CAN pair.** There the timing is the test. This is our own judgment, for this bench only:
  the pair carries signals and no supply, nothing on it can move, and the supply is fused or current-limited (A1). Keep
  the ground wire connected, touch only `CAN_H` and `CAN_L`, and leave power, jumpers and the HAT itself alone.
  **On the coach there is no exception:** the tap goes in and out with the coach bus powered off.
- Where this page and Waveshare's or Kvaser's documentation disagree, follow theirs and write it down.

What we know, and from where:

| Fact | Source |
| --- | --- |
| Waveshare 2-CH CAN HAT, SKU 17912, not the HAT+ | The owner, 2026-12-26. Agrees with the absent HAT ID EEPROM and with SPI0, interrupts 23 and 25 |
| 5 V from the Pi's header only; two MCP2515; SN65HVD230 or SI65HVD230; isolated | Schematic |
| Two 16 MHz crystals, Y1 and Y2 | Schematic. The marking on the board has not been read: B1 |
| CAN0 is on CE0 (`spi0.0`), CAN1 on CE1 (`spi0.1`) | Schematic. Both controllers found there on the bench Pi, 2026-12-26. Not yet tested at the terminals: B1 |
| The converter: 6.5 to 42 V DC in, 5 V at 5 A out, 5 A current limit, reverse polarity protection, **no fuse** | The owner, who designed it, 2026-12-26. M1A checks it only up to 15 W and 30 V |
| The converter feeds the Pi through a USB-C cable sold as 240 W | The owner, 2026-12-26 |
| Interrupts GPIO 23 (CAN0) and 25 (CAN1) | Schematic (23 or 22, and 25 or 24). The wiki gives 23 and 25 as the defaults, and the 0-ohm resistors are in the default positions (the owner, 2026-12-26) |

The schematic is [Waveshare's](https://files.waveshare.com/upload/1/15/2-CH-CAN-HAT-Schematic.pdf), read 2026-12-26. It
carries no revision, so a board can differ from it.

---

# M1A: Power

This checks the owner's own 12 V to 5 V converter, which feeds the Pi's USB-C. The HAT runs from the Pi and adds only
its own load. **Never put supply voltage on any HAT terminal or header:** its screw terminals are only CAN_H, CAN_L
and G.

Equipment: bench supply with current limit, inline fuse holder with a **5 A** fuse, multimeter, the converter and its
USB-C cable, Pi with the HAT.

**Why it needs a fuse when it has a current limit.** The limit cannot act on a short in the wires before the converter,
or on a converter that fails as a short. Then only the source limits the current, and a coach battery can heat a wire
until it burns.

**What the fuse does not cover.** A short in the cable, the Pi or the HAT may draw 5 A at almost no voltage. The input
current is then small, so the fuse never blows, and only the converter's own limit is left. Whether that limit acts on
the output or the input, and what it does when reached, is not known yet: see A7.

**Why 5 A.** At our 15 W limit in A4 the input draws about 2.1 A at 7 V and 1.3 A at 12 V, so 5 A does not blow in
normal use. Every wire and connector between the source and the converter must be rated for more than the fuse.

### A1. Before power

- [ ] Fuse fitted in the **positive** lead, as close to the source as it will go. Type: ____________ Rating: ______ A,
      ______ V DC, at least the highest voltage used here (30 V). Until it is fitted, run the converter only from a bench
      supply with its current limit set, and only while somebody is there.
- [ ] Input wire size and rating: ____________
- [ ] Polarity checked with the meter at the converter's input. Do not count on its reverse polarity protection.
- [ ] No short between input + and -. Reading: ______
- [ ] HAT logic jumper at 3.3 V. HAT fully seated. Standoffs fitted, and nothing on the HAT touches the HDMI ports.
- [ ] Nothing else feeds the Pi: no second USB supply, nothing on the 5 V pins or the HAT's P12.

### A2. Converter alone, no Pi

Supply at 12.0 V, current limit 0.5 A, nothing on the output.

- [ ] Output voltage: ______ V. **Pass:** 4.9 to 5.25 V.
- [ ] The same at 7.0 V in: ______ V, and at 30.0 V in: ______ V. **Pass:** 4.9 to 5.25 V at both.
- [ ] Switch the supply on and off 10 times at 12.0 V, and 10 times at 30.0 V. Highest output: ______ V. **Pass:** never
      above 5.25 V. (A meter misses fast spikes. With a scope, record the peak: ______ V ☐ no scope)
- [ ] Turn the input slowly from 12 V down to 0 and back up, twice. This and one step in A6 are the only ones below 6.5 V.
      **Pass:** the output never goes above 5.25 V, and does not switch on and off over and over. It stops at ______ V and
      starts at ______ V.
- [ ] No heat or smell after 5 min.

**Fail:** power off. Do not connect the Pi.

### A3. With the Pi and HAT

Supply at 12.0 V, current limit 2.5 A. Connect with power off, then boot.

```
vcgencmd get_throttled
```

- [ ] Prints `throttled=0x0`. Result: ______

`scripts/bench_power_check.sh 1800` watches this and the temperature for 30 min. Exit code 0 is a pass. Run it in a
second terminal during A4, and with `3600` during A5.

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

Read volts and amps at the converter's input. Input watts divided by 5 is the most the 5 V side can be drawing,
because no converter is 100 % efficient. **15 W in therefore means 3 A or less out.** That is our review threshold,
not a rating: it is what the usual 5 V, 3 A supply for a Pi 4 can give, and it leaves 2 A of the converter's stated
5 A.

Measure the 5 V at the Pi's header, pin 2 or 4 to pin 6, so that the cable's loss is included.

| State | Input V | Input A | Input W | W / 5 = max 5 V amps | 5 V pin | `get_throttled` |
| --- | --- | --- | --- | --- | --- | --- |
| Idle | | | | | | |
| 10 min load | | | | | | |
| 30 min load | | | | | | |

- [ ] **Pass:** 15 W or less, 5 V pin at 4.9 to 5.25 V, `0x0`, and nothing too hot to touch: the converter, its wires, the
      fuse holder, the cable and its plugs. (The script judges the Pi's own chip.)
- **Over 15 W:** stop and find out what draws it. Do not simply raise the threshold.
- This does not test the converter at 5 A. Nothing here needs that much.

### A5. Input sweep

Under the A4 load, current limit 3 A. Change slowly and hold each step 5 min. **Never above 42 V, and never below
6.5 V.** We stop at 30 V because nothing in this coach needs more. **Pass, every step:** 5 V pin at 4.9 to 5.25 V, and
`0x0`.

| Step | Input V | Input A | 5 V pin | `get_throttled` | Pass |
| --- | --- | --- | --- | --- | --- |
| 1 | 12.0 | | | | ☐ |
| 2 | 13.6 | | | | ☐ |
| 3 | 14.6 | | | | ☐ |
| 4 | 11.0 | | | | ☐ |
| 5 | 10.0 | | | | ☐ |
| 6 | 9.0 | | | | ☐ |
| 7 | 8.0 | | | | ☐ |
| 8 | 7.0 (lowest) | | | | ☐ |
| 9 | 18.0 | | | | ☐ |
| 10 | 24.0 | | | | ☐ |
| 11 | 30.0 (highest) | | | | ☐ |

- Current rises as voltage falls. If the fuse or the current limit trips at a low step, record it and stop there.
- This is a slow sweep. It does **not** prove the converter survives spikes from a vehicle charging system.

### A6. Power loss

- [ ] Cut power at the supply 10 times: 5 at idle, 5 under load. The Pi boots every time with no repair needed.
      Boots: ____ / 10. After each: `get_throttled` = ______
- [ ] Only if A2's slow turn-down passed. Current limit 1.5 A, Pi idle. Turn the supply down slowly from 12 V until the
      Pi stops, then up again, once. **Pass:** the 5 V pin never goes above 5.25 V, and the Pi boots once and stays up.
      It booted at ______ V. (A battery runs down like this.)
- [ ] Shut the Pi down with `sudo poweroff` and wait 1 min. Input current at 12.0 V: ______ mA. A parked coach's battery
      has to supply this.

### A7. From the design, before M3

A bench supply cannot show these. The owner answers them from the converter's schematic. M1B does not wait for them, but
M3 does. **"Nothing" or "not known" is not a pass:** it is a problem to solve before M3, so write it in M2's result list
too.

- [ ] TODO(M3): does the 5 A limit act on the output or the input? What happens when it is reached or the output is
      shorted: does it hold 5 A, fold back, or stop and retry, and can it do that for hours without overheating? If it
      acts on the input, far more than 5 A could flow at 5 V, more than a USB-C cable carries. Answer: ____________
- [ ] TODO(M3): if the converter's switch fails short, what stops the coach's 12 V reaching the Pi? Answer: ____________
- [ ] TODO(M3): what absorbs spikes above 42 V, for example when a charger is running and the battery is disconnected?
      Answer: ____________
- [ ] TODO(M3): the M3 checklist, when it is written, must have a step that checks the 5 A fuse is fitted at the coach's
      12 V source. M2 only finds a place for it.

**M1A result, A1 to A6:** ☐ pass ☐ fail  Notes: ________________________________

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

**To run the Leaf from the Pi, first check that the kernel has the driver:** `modinfo kvaser_usb`. Only that answer, on
the Pi you are using, counts.

- The Raspberry Pi kernel source turned it on in `rpi-6.18.y` on 2026-12-21 (`raspberrypi/linux` commit `4f9844d01a`).
  `rpi-6.12.y` does not have it.
- **The kernel package on the bench Pi on 2026-12-26, `6.18.65+rpt-rpi-v8`, was built without it.** `modinfo` printed
  `Module kvaser_usb not found`, and `/boot/config-6.18.65+rpt-rpi-v8` says `# CONFIG_CAN_KVASER_USB is not set`. No
  newer package was offered that day. A later Raspberry Pi OS kernel package is expected to have it.
- Get it only from the normal kernel package, with `sudo apt full-upgrade`. Never use `rpi-update`, a module built
  outside the kernel package, or Kvaser's own Linux drivers or CANlib.
- A new kernel changes what B2 to B4 qualified. Repeat any of them already done on the old kernel.

If it is missing, use the Windows PC. Use a black USB 2.0 port.

### Normal mode, and back to listen-only

**Both HAT channels must be off the coach before either command below. In normal mode the controller acknowledges frames
and can transmit.**

can1 up in normal mode:

```
sudo ip link set can1 down
sudo ip link set can1 type can bitrate 250000 restart-ms 0 listen-only off loopback off
sudo ip link set can1 up
ip -details link show can1
```

- [ ] It shows `state ERROR-ACTIVE`, `bitrate 250000`, and no `LISTEN-ONLY`.

can0 in normal mode, **only where a step asks for it**. Stop the gateway first:

```
docker compose --profile can stop camp-tender
sudo ip link set can0 down
sudo ip link set can0 type can bitrate 250000 restart-ms 0 listen-only off loopback off
sudo ip link set can0 up
```

can0 back to listen-only, straight after that step:

```
sudo systemctl restart camp-tender-can0
systemctl is-active camp-tender-can0
ip -details link show can0
```

- The restore worked only if the service says `active` and can0 shows `LISTEN-ONLY`. If not: `sudo ip link set can0 down`,
  unplug can0, and find out why.

### B0. Host files

These ran on the bench Pi on 2026-12-26 with the 2-CH CAN HAT. Still read what each command prints. Run them from the
repository folder: do the `git clone` in "Command-line tools on the Pi" first.

1. Create the group and the lock file that the gateway and the host tools share, then log in again:

```
sudo groupadd --gid 10001 camp-tender
sudo usermod -aG camp-tender "$USER"
sudo install -m 0644 host/camp-tender.tmpfiles.conf /etc/tmpfiles.d/camp-tender.conf
sudo systemd-tmpfiles --create camp-tender.conf
```

- [ ] `ls -l /run/camp-tender/can0.lock` shows group `camp-tender`. If gid 10001 was already taken, stop: the
      container uses that number.

2. Do B1 first, so that can0 is on the SPI device the files name (`spi0.0` for the 2-CH CAN HAT).
3. Install the CAN script and service:

```
sudo install -m 0755 scripts/can0_listen_only.sh /usr/local/sbin/camp-tender-can0
sudo install -m 0644 host/camp-tender-can0.service /etc/systemd/system/
```

4. Check that `CAN0_SPI_DEVICE` in the unit is what B1 found behind can0. A test keeps it equal to the can0 line in
   `host/99-can-spi.rules`. For another board, change both in the repository and install them again. Then:

```
sudo systemctl daemon-reload && sudo systemctl enable --now camp-tender-can0
systemctl status camp-tender-can0
```

- [ ] The service is active and can0 shows `LISTEN-ONLY`. If can0 is on another SPI device, the script refuses and
      leaves can0 down.
- The installed script is a copy. After any change to `scripts/can0_listen_only.sh`, install it again.

### Command-line tools on the Pi

`camp-tenderctl` and `pytest -m hil` run on the Pi itself, not in the container. They need Python 3.12 or 3.13. `uv` uses the
system's Python if it fits. Otherwise it downloads its own aarch64 build. (Tried on 2026-12-21 in an emulated aarch64
Debian 13: uv 0.14.0 fetched Python 3.13.18, and the tools and the normal test suite ran. Not tried on a Pi, and no CAN
interface was present.)

Do this once, as your normal user, not with `sudo`:

```
curl -LsSf https://astral.sh/uv/0.14.0/install.sh | sh
```

Log in again so that `uv` is found. Then get the release you are qualifying, and install exactly what its lock file names:

```
git clone --branch vX.Y.Z https://github.com/stevenpickles/camp-tender.git
cd camp-tender
uv sync --locked
uv run --locked camp-tenderctl --help
```

Until the first release is tagged, use `--branch dev` in the clone command, and write down the commit you tested.

- [ ] The help text appears. Release and commit (`git rev-parse HEAD`): ____________

Run every tool from that folder:

```
mkdir -p captures
uv run --locked camp-tenderctl capture captures/test.log --duration 60
```

- **Lock.** Your user must be in the `camp-tender` group (B0). `id` must list it, which needs a new login. `sudo` is not needed.
- **One at a time.** The gateway holds the same lock, so stop it first: `docker compose --profile can stop camp-tender`
- **Where files go.** To the path you give, which must not exist yet. `captures/` is ignored by git. It is on the SD card, so
  copy anything you want to keep to another computer.
- **Exit codes.** 0 is good. 1 means frames were lost or traces differ. 2 means bad input or no bus.

**The three-node test needs the Leaf on the Pi, so it cannot run while the Pi's kernel lacks `kvaser_usb`.** Then leave
its box below unticked, and write `NOT RUN: no kvaser_usb on <uname -r>` in its Result and in its sign-off row. Never
record it as a pass. TODO(M1B): once a Raspberry Pi OS kernel package has `kvaser_usb`, install it with
`sudo apt full-upgrade`, repeat B2 to B4, and run this test.

**The three-node test.** This needs the Leaf plugged into the Pi, `can1` in normal mode and `can0` listen-only. `ip link` shows
which name the Leaf got, here `can2`. It transmits, so nothing may be connected to the coach. It takes the can0 lock, so
stop the gateway first, as for a capture:

```
sudo ip link set can2 down
sudo ip link set can2 type can bitrate 250000 restart-ms 0 listen-only off
sudo ip link set can2 up
CAMP_TENDER_HIL_LEAF=can2 CAMP_TENDER_HIL_ACK=bench-only-no-coach-connected uv run --locked pytest -m hil
```

- [ ] `1 passed`. Skipped or failed is not a pass. This test has never run before, so read any failure carefully.
      Result: ____________

### B1. Find the SPI paths and fill in the TODO(M1B) items

Use the lines in `host/config_txt_snippet.txt`: Waveshare's for the 2-CH CAN HAT, with **the can1 line above the can0
line**. The snippet says why. On the bench Pi on 2026-12-26 they gave both controllers, with can0 on `spi0.0`, on 5 of 5
boots.

- [ ] Compare them with the crystal marking, the wiki for your board, and `/boot/firmware/overlays/README`.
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
- [ ] `grep -rnE "TODO[(_]M1B" host scripts` lists every item to fill in. (The TODOs in this page's three-node test and
      sign-off are not files to fill in and are not listed.) Check that `readlink` above matches the devices
      in `host/99-can-spi.rules`, and install it as `/etc/udev/rules.d/99-can-spi.rules`. Reboot 5 times. The names
      never swap: ____ / 5 (bench Pi, 2026-12-26, before the connector test: 5 / 5)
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
  Bring can1 back with the commands in "Normal mode, and back to listen-only".

- Never add `|| true` to a CAN setup command. A hidden failure could leave can0 able to transmit.

### B3. Prove can0 is silent

**This is the most important test in M1.** A CAN sender needs one other node to acknowledge (ACK) each frame. If can0 is truly silent, a
sender alone with it gets no ACK.

**The coach must be disconnected from both channels.** Stop the gateway: `docker compose --profile can stop camp-tender`

Send 100 frames from the Leaf in each step, and watch the Leaf's own error counters. For "link down", run
`sudo ip link set can1 down`. For normal mode and the restore, use the exact commands in
"Normal mode, and back to listen-only".

| Step | can1 | can0 | Expected at the Leaf | Result |
| --- | --- | --- | --- | --- |
| 1. Baseline | Normal | Listen-only | Every frame ACKed; can0 receives all 100 | ☐ |
| 2. **Silence** | Link **down** | Listen-only | **No ACK.** ACK errors, and the frame keeps repeating | ☐ |
| 3. Control | Link down | **Normal**, for this step only | ACKs return | ☐ |
| 4. Restore | Normal | Listen-only: restart the service, **check that it says so** | Same as step 1 | ☐ |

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

- [ ] **With the coach disconnected from both channels,** check that the gateway refuses a wrong mode:

```
docker compose --profile can stop camp-tender
sudo ip link set can0 down
sudo ip link set can0 type can bitrate 250000 restart-ms 0 listen-only off loopback off
sudo ip link set can0 up
docker compose --profile can up -d camp-tender
docker logs --tail 20 camp-tender
curl -s http://127.0.0.1:8099/healthz
```

  **Pass:** the log says why the CAN driver stopped, and health says `degraded`. The process itself keeps running.

  Restore, and check that listen-only is back:

```
docker compose --profile can stop camp-tender
sudo systemctl restart camp-tender-can0
ip -details link show can0
docker compose --profile can up -d camp-tender
curl -s http://127.0.0.1:8099/healthz
```

- [ ] can0 shows `LISTEN-ONLY`, and health says `ok`.
- [ ] While the gateway runs: `uv run --locked camp-tenderctl capture captures/lock.log --count 1`. **Pass:** it refuses with exit
      code 2, because the lock is held.

### B5. 100,000 frames

**First, the script.** It checks both directions and compares every frame. Stop the gateway. Power off, unplug the Leaf, power on. can0
leaves listen-only and transmits while it runs, so **nothing but can0 and can1 may be on the bus**. It puts can0 back by restarting
`camp-tender-can0`, so that must be active, with the installed script up to date (B0).

```
sudo scripts/bench_can_loopback.sh --bench-not-connected-to-the-coach
```

- [ ] It ends with `PASS`, and `ip -details link show can0` shows `LISTEN-ONLY` again.

**Then, with the Leaf as witness.** can1 sends, can0 listens, the Leaf in normal mode ACKs and records. Power off, connect the
Leaf, power on.

The script leaves **can1 down**. Bring it back in normal mode:

```
sudo ip link set can1 down
sudo ip link set can1 type can bitrate 250000 restart-ms 0 listen-only off loopback off
sudo ip link set can1 up
ip -details link show can1
```

Record in one terminal and send from another. `-p 10` makes `cangen` wait when the queue is full instead of giving up:

```
candump -l can0
```

```
cangen can1 -g 1 -p 10 -I i -L 8 -D i -n 100000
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

- [ ] **Pass:** 100000 on both, no overruns, no errors. Compare the traces with
      `uv run --locked camp-tenderctl trace-compare <leaf trace> <candump log>` (see `--help` for the format).

**Fail:** a few missing frames usually means overruns. Check the SPI speed and CPU load, fix, and repeat the whole count.

### B6. Overruns are reported

The MCP2515 has only two receive buffers, so overruns are possible. They must never be silent.

- [ ] Run the gateway on can0 and follow `docker logs -f camp-tender`. can1 is in normal mode, and the Leaf is
      connected in normal mode to acknowledge. Run `stress-ng --cpu 4`, and send flat out:

```
cangen can1 -g 0 -p 10 -I i -L 8 -D i -n 200000
echo "exit code $?"
```

- [ ] `cangen` ended with exit code 0. Without `-p` it stops at the first full queue (`ENOBUFS`), after only a few frames, and the
      test proves nothing. `-p 10` waits up to 10 ms for room and sends the same frame again. (Read in the can-utils source.)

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
- [ ] can1 returns only after `sudo ip link set can1 down` and then `up`. (`cangen` stopping with an error during the short is
      expected.)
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

1. Unplug the Leaf. `sudo ip link set can1 down`, then `sudo ip link set can1 up`. Send three different frames.
2. `sudo ip link set can1 down`
3. Plug the Leaf in. Wait 1 min. `sudo ip link set can1 up`. Wait 1 min.

- [ ] **Pass:** none of the three frames ever appears. Repeat 10 times: ____ / 10
- [ ] Time from `down` to the last attempt on the wire, if you have a scope: ______ ms

**If Part 2 fails,** this HAT cannot be used for control, only for listening.

**If Part 2 passes,** M5 still needs something on the host to take the link down in time. The gateway container cannot do it. See
[ADR-4](ARCHITECTURE.md#m5-blockers).

### After M1B

- [ ] `sudo ip link set can1 down`. Then `sudo systemctl restart camp-tender-can0`, and
      `ip -details link show can0` shows `LISTEN-ONLY`.
- [ ] Leaf unplugged from the bench bus.
- [ ] **Both 120 ohm jumpers OFF.** Measured across can0, power off: ______ ohm (must not be near 120)

## Sign-off

| Gate | Pass | Date | Notes |
| --- | --- | --- | --- |
| M1A power, A1 to A6 | ☐ | | |
| A7 answers | ☐ | | |
| B1 paths | ☐ | | |
| B2 mode | ☐ | | |
| B3 silence | ☐ | | |
| B4 survives | ☐ | | |
| B5 100k | ☐ | | |
| B6 overruns | ☐ | | |
| B7 bus-off | ☐ | | |
| B8 recall | ☐ | | |
| Three-node pytest | ☐ | | |

M3 needs M1A, its A7 answers, and B1 to B7. M5 needs B8 as well.

Proposed, not yet confirmed by the owner: the three-node pytest does not hold up M3, because the silence that matters
for M3 is proved by B3 steps 2 to 4. What is then left unchecked: the pytest has the Leaf send 1000 frames, 11-bit and
29-bit, and compares each one received on can0. By hand, B3 step 1 only counts the Leaf's frames on can0, and B5
compares content and both ID types with can1, not the Leaf, as sender. TODO(M1B): the owner confirms this, or B3 step 1
gains a 29-bit content check. Run the pytest when the kernel allows.
