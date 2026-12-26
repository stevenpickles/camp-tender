# M0 safety checklist: Home Assistant BLE lockdown

Goal: BLE telemetry in Home Assistant with no way to operate equipment from it.

**Scope: OneControl only.** The Hughes Power Watchdog integration is added at M4, using section 10. Until then, use
the Hughes app for the Watchdog.

**Winter trip rule: furnace and tank heaters are operated only from the factory panel.**

Date: ____________  Home Assistant version: ____________  Host: ____________

## Emergency: take the gateway out

The factory panel keeps working through all of this.

1. For a moving slide, awning or jack, use the factory control or the coach's own disconnect.
   Unplugging the gateway does not stop a motor that something else started.
2. Pull the Pi's power: the 12 V to 5 V converter's input, or its plug in the Pi's USB-C. Skip a clean
   shutdown if you are in a hurry. From M1A on there is also an inline fuse, next to the 12 V source.
3. To keep the Pi up but stop everything on it: `docker stop $(docker ps -q)`
4. To cut only the BLE link: **Settings > Devices & services > OneControl > three dots > Disable**.
   The audit in section 6 fails until it is enabled again.

- [ ] I know where the Pi's plug or fuse is, and I tried step 2 once with the panel still working.
      Result: ____________

## 1. Before installing

- [ ] **It is not silent.** On IDS-CAN type gateways it joins the coach bus as if it were a phone app and
      asks for device IDs about every 3 s. That is normal app behavior, not an equipment command. Disable
      the integration before taking a clean M3 capture.

### 1a. The Pi itself

Before section 2, for each new SD card, and for each new Pi (the bootloader lives on the board). Written from the
bench Pi on 2026-12-26: a Pi 4B with the Raspberry Pi OS trixie desktop image, kernel `6.18.65+rpt-rpi-v8`. On another
image a step may have nothing to do. Write that down and go on.

- [ ] Record the host: `uname -a`, `cat /proc/device-tree/model` and `vcgencmd version`. Result: ____________
- [ ] The OS is up to date: `sudo apt update && sudo apt full-upgrade`, then reboot. This can install a new kernel. Do
      it before M1B, and if a kernel change comes after any of M1 B2 to B4, repeat them. Kernel: ____________
- [ ] The bootloader is current: `sudo rpi-eeprom-update`. If it says an update is available, run
      `sudo rpi-eeprom-update -a` and reboot. **Do not cut power during that reboot**: it writes the bootloader. Check
      again. Result: ____________
- [ ] Nobody is logged in automatically: `sudo raspi-config nonint do_boot_behaviour B1`, then reboot. The desktop image
      ships with both the console and the desktop logging in by themselves. B1 stops the desktop from starting, but
      `/etc/lightdm/lightdm.conf` keeps its `autologin-user` line, so turning the desktop back on brings that back.
      **Pass:** `systemctl get-default` prints `multi-user.target`, `systemctl is-active lightdm` does not print
      `active`, and `systemctl cat getty@tty1 | grep -i autologin` prints nothing. Section 4 checks again.
- [ ] Turn off the services the gateway does not use. The desktop image runs rpcbind on port 111 on every interface, and
      CUPS for printing. One command each, so a unit missing on another image does not stop the other. "Unit file does
      not exist" means it is not installed, which is fine:

```
sudo systemctl disable --now rpcbind.service rpcbind.socket
sudo systemctl disable --now cups-browsed.service cups.service cups.socket cups.path
```

  Reboot, then `sudo ss -tulnp`. **Pass:** on TCP only `sshd` (port 22), and once Docker is installed `containerd` on
  `127.0.0.1` only. On UDP only `avahi-daemon` (port 5353 and one or two high ports), which answers `<hostname>.local`.
  Find out what anything else is before going on. Result: ____________
- [ ] Bluetooth is not blocked. Home Assistant cannot use a blocked adapter, and the desktop image may ship it blocked.
      `sudo rfkill unblock bluetooth`, reboot, then `rfkill list bluetooth`. **Pass:** `Soft blocked: no` after the
      reboot, which shows the setting is kept. Result: ____________
- [ ] The Pi's own hardware watchdog is on. This is systemd's reset timer, not the Hughes Watchdog. Raspberry Pi OS
      turns it on in `/usr/lib/systemd/system.conf.d/40-rpi-enable-watchdog.conf`. **Pass:** `dmesg | grep -i watchdog`
      shows `Using hardware watchdog 'Broadcom BCM2835 Watchdog timer'` and
      `Watchdog running with a hardware timeout of 1min`.
      It resets a Pi that hangs. By design nothing is replayed after that reset; M1 B4 proves the reboot case on the
      hardware. Result: ____________
- [ ] Docker from Debian's own archive, which the Pi already trusts and which gets fixes through `debian-security`:

```
sudo apt install docker.io docker-compose
sudo usermod -aG docker "$USER"
```

  Log in again. Membership of `docker` is as good as root on this Pi. **Pass:** `docker compose version` prints a
  version. Result: ____________

## 2. Back up, and prove the backup restores

- [ ] Update Home Assistant first. 2026.11 or later is needed for the Marketplace. The Home Assistant site
      currently shows a critical security notice asking for **2026.12.2 or later**.
- [ ] Make a full backup and copy it off the Pi. File: ____________
- [ ] Save the encryption key somewhere other than the Pi.
- [ ] Restore it onto a spare SD card or test instance, and log in.

**Pass:** the restored system starts and your login works. **Fail:** do not continue. An untested backup is
not a rollback.

## 3. Pin the version

Latest stable release on 2026-12-21. Do not use prereleases (`b` or `-beta`).

| | OneControl |
| --- | --- |
| Repository | `phurth/ha-onecontrol` |
| Tag | `v1.0.62` |
| **Commit** | `3d5f3ca124601c2a87a9ecd40dfc66dd64275b92` |
| Tag type | Lightweight (points at the commit) |
| Released | 2026-12-05 |
| Folder | `custom_components/ha_onecontrol` |

This command follows the tag to its commit:

```
gh api repos/phurth/ha-onecontrol/commits/v1.0.62 --jq .sha
```

- [ ] It prints the commit in the table. **Fail:** the tag was moved. Stop and find out why.

**Never go below v1.0.60,** whether rolling back or pinning an older release while troubleshooting. v1.0.55,
v1.0.56 and v1.0.60 fixed a wall-panel lockout, entities switching the wrong device, and a stall that left every
entity unavailable. ADR-3 in [ARCHITECTURE](ARCHITECTURE.md) has the details.

- [ ] The pinned tag is v1.0.60 or later.

## 4. Install

Do this first, before the first `docker compose up`. Home Assistant gets Bluetooth through a filter that hides the
rest of the Pi's D-Bus, because the full bus would let an integration start root services on the Pi:

```
sudo apt install xdg-dbus-proxy
sudo install -m 0644 host/camp-tender-dbus-proxy.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now camp-tender-dbus-proxy
systemctl is-active camp-tender-dbus-proxy
```

- [ ] The last command prints `active`. If the filter is not installed, Home Assistant refuses to start with
      "bind source path does not exist". **Never fix that by mounting `/run/dbus`.** Result: ____________

After Home Assistant is up, check the filter from inside its container:

```
docker exec homeassistant python3 -c '
import asyncio
from dbus_fast import BusType, Message
from dbus_fast.aio import MessageBus
async def main():
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    for name in ("org.bluez", "org.freedesktop.systemd1"):
        reply = await bus.call(Message(destination=name, path="/", member="Ping",
            interface="org.freedesktop.DBus.Peer"))
        print(name, reply.message_type.name)
asyncio.run(main())'
```

- [ ] **Pass:** `org.bluez METHOD_RETURN` and `org.freedesktop.systemd1 ERROR`. If systemd answers, stop: the filter
      is not in use. Result: ____________
      (On Debian 12, `busctl` cannot connect through the filter even when it works. Use the check above.)
- [ ] Nobody is logged in on the Pi's own screen automatically: `systemctl cat getty@tty1 | grep -i autologin` prints
      nothing, and `systemctl is-active lightdm` does not print `active`. A paired Bluetooth keyboard could otherwise
      type there. If either check fails, run
      `sudo raspi-config nonint do_boot_behaviour B1` (console, login required) and check again. Result: ____________
- [ ] `sudo ss -xlp | grep '@'` prints nothing. The container can reach anything listed, so find out what each entry
      is before going on. Result: ____________

- [ ] **First start: finish Home Assistant onboarding straight away.** Port 8123 is open to the whole coach network,
      and whoever completes onboarding first owns the system.

HACS was replaced by the built-in Marketplace in Home Assistant 2026.11.

- [ ] Remove voice assistant exposure for new entities, and check that no automation targets "all lights"
      or a whole area.
- [ ] **Settings > Marketplace > Add from link**. Enter the repository, then **Add**. This needs a connected
      GitHub account.
- [ ] Install the exact tag. If a newer one is offered, use the three dots menu, then **Install another
      version**.
- [ ] Restart when asked.
- [ ] Check the installed files against the pinned commit, since the Marketplace installs by tag:

```
git clone --depth 1 --branch v1.0.62 https://github.com/phurth/ha-onecontrol
git -C ha-onecontrol rev-parse HEAD
diff -r -x __pycache__ ha-onecontrol/custom_components/ha_onecontrol <ha-config>/custom_components/ha_onecontrol
```

  **Pass:** the SHA matches the table and `diff` prints nothing.
  Result: ____________

- [ ] Leave the update entity alone. The Marketplace does not update by itself, but check that no
      automation installs updates.

**Any update later:** back up, change the pin here, then repeat sections 3 to 7. An update can add writable
entities.

## 5. Lock down BLE writes

Do this straight after setup, in one sitting. Entities are live until you disable them.

### 5a. Stop new entities from appearing enabled

- [ ] OneControl: **Settings > Devices & services > OneControl > three dots > System options**. Turn OFF
      **Enable newly added entities**.

From now on new sensors also arrive disabled. Enable the ones you want one at a time.

### 5b. Keep OneControl cover control off

- [ ] **OneControl > Configure**. Both boxes stay **unticked**:
      - Enable timed open/close
      - Enable hold-to-run

With both off, slides and awnings are state-only sensors and the `ha_onecontrol.hold_cover` action does not
exist. If any `cover.*` entity from OneControl is present, this step failed.

An upgrade from 1.0.61 or earlier carries an old "on" setting over as timed open/close, so check it again.

### 5c. Disable every writable entity

For each: open the entity, settings, turn **Enabled** off. Names are from the source. Device names come from
your coach, so write the real entity ID beside each.

Disable each entity itself. Disabling its device or the integration does not count: Home Assistant enables the
entity again when the device or integration is, and the audit fails it. While the device or integration is
disabled, the entity's own **Enabled** switch is greyed out, so enable the parent first, then disable the entity
straight away.

**OneControl v1.0.62**

| Off | Name in the UI | Type | What it can do | Entity ID (record at M2) |
| --- | --- | --- | --- | --- |
| ☐ | Generator (coach's name) | switch | Starts and stops the engine | |
| ☐ | Each relay (coach's names) | switch | Pump, water heater, tank heater, relay lights | |
| ☐ | Each HVAC zone (coach's names) | climate | Mode, fan, setpoint, gas or heat pump. Retries setpoints | |
| ☐ | Each dimmable light | light | Brightness, blink and swell effects | |
| ☐ | Each RGB light | light | Color and effects | |
| ☐ | Clear In-Motion Lockout | button | **Clears a safety lockout** | |
| ☐ | Refresh Metadata | button | Sends a request only. Disable for consistency | |
| ☐ | Any awning or slide | cover | Moves motors. Should not exist after 5b | |

This also removes the readings those entities carried, including HVAC room temperature. Accept that for now.

### 5d. Leave the hardware protection on

- [ ] The Watchdog's own emergency power off (EPO) and neutral protection are **ON**, checked in the Hughes app
      or on the unit. This applies before the Watchdog integration is installed too. Home Assistant is never the
      protection. How checked: ____________

## 6. Prove the lockdown

Home Assistant can take 3 minutes to save a change, so wait that long first. Then, on the Pi, from the repository:

```
sudo python3 scripts/ha_entity_audit.py --only ha_onecontrol; echo "exit code $?"
```

Without `--only`, the audit also requires the Watchdog integration and fails until it is installed.

| Exit code | Meaning |
| --- | --- |
| 0 | Pass, **for OneControl only** |
| 1 | Problems found. Fix each one listed |
| 2 | Could not audit. This is **not** a pass |

- [ ] Exit code 0. Output saved: ____________
- [ ] Go through the script's **"NOT CHECKED, review by hand"** list. Nothing on it can operate coach equipment.
      Exceptions: ____________
- [ ] Look through the Home Assistant YAML files for entities without a `unique_id`. They never appear in the
      registry, so the script cannot see them. None can operate coach equipment.
- [ ] In **Settings > Devices & services > Entities**, filter by the integration. Show enabled entities only. No
      `switch`, `light`, `climate`, `button`, `cover` or `todo` is listed.
- [ ] In **Developer tools > Actions**, `ha_onecontrol.hold_cover` is not offered.
- [ ] Restart Home Assistant and run the audit again. Same result.
- [ ] Run it again after 24 h, since devices can be discovered late.

**Pass:** every box above. **Fail:** fix each problem listed, then start section 6 again. To stop the
integration meanwhile, disable it (emergency step 4). Enable it again before fixing: every entity not disabled
in its own right is live from then on, so disable the listed ones straight away.

Result: ____________  Date: ____________

## 7. Entity IDs

The recorder needs nothing until the Watchdog is added: see section 10d. `configuration.yaml` already keeps its raw
entities out of the recorder. Until then the dashboard's shore power entities show "Entity not found", and the
"STALE" warning stays on. Both are expected.

- [ ] The `todo_m2_onecontrol_` names in `configuration.yaml` and `dashboards/camp-tender.yaml` are replaced with the
      real IDs (`sudo python3 scripts/ha_entity_audit.py --only ha_onecontrol --list` prints them).

## 8. Rollback

**Use the backup from section 2.** The Marketplace docs say not to roll back with "Install another version".

1. Disable the integration (three dots > Disable).
2. Restore the tested backup.
3. Run section 6 again. A restore can bring back enabled entities.

- [ ] Rollback done once for real. Time taken: ________ min

## 9. The camp-tender side

- [ ] The API token secret file is created with a long random value, as described at the top of `.env.example`.
- [ ] CAN is off because its Compose profile is not started: use `docker compose up -d`, without `--profile can`.
      `docker ps` shows no `camp-tender`. The profile is for M1B and later, and inside it CAN is always listen-only.
- [ ] The allowlist is empty or absent.
- [ ] **Readings for the gateway (after the M2 entity IDs are in, section 7).** In this order, because once the IDs are
      in, Home Assistant logs an error every 2 s until MQTT works:
      1. `configs/mosquitto/acl` has both `camp-tender-ha/readings` lines from `acl.example`. Then
         `docker compose restart mosquitto`.
      2. Home Assistant's MQTT integration is connected as `homeassistant`, with retain left off.
      3. The names in the `camp_tender_send_readings` automation are the real IDs. One without a **read-only** entity
         keeps its placeholder and is not available. **Never enable a writable entity for this.**
      4. `CAMP_TENDER_HA_READINGS_ENABLED=true` in `.env`. The gateway itself still starts only with M1B.
      5. `CAMP_TENDER_NOT_FITTED` in `.env` lists only what this coach really does not have, and `shore` until the
         Watchdog is added at M4. List: ____________ **Take `shore` out again at M4.** While it is there, nothing warns
         about shore power.
- [ ] The recorder leaves out action and automation events (`configuration.yaml`), or this would fill the SD card. So the
      logbook cannot say which action changed something.
- [ ] `CAMP_TENDER_API_HOST` is `127.0.0.1`. The router forwards no port to the Pi (8123, 8099 or 1883).

## 10. Add the Watchdog at M4

Not part of M0. Decided on 2026-12-21: the Watchdog stays out of Home Assistant until M4 (power telemetry), and
the Hughes app is used until then. The reasons:

- **The coach's Watchdog is Gen 1** (reported, to be confirmed in M2 section 4). The integration's clock bug
  (below) does not reach it.
- **One connection at a time.** The Watchdog accepts one BLE connection (upstream). While Home Assistant is
  connected, the Hughes app may not be.
- **A cleaner soak.** The M2 BLE soak then measures OneControl alone.

**Revisit this first** if M2 shows a BLE name starting with `WD_`: the unit is Gen 2, and the clock write below
applies to it.

### 10a. What the integration writes by itself

Read from the source at v0.14.0 and v0.13.0, which behave the same. No entity setting turns this off.

- **Gen 2:** it sets the Watchdog's clock once per BLE connection and sends the month as `month + 1`. In December
  that is **13**; in other months it is the following month. Upstream's protocol notes say `MONTH+1`, which looks
  copied from Android code, where months count from 0. The same integration reads months back without the
  offset. What the device does with month 13 is unknown.
- **Gen 1:** it sends the bare command `setTime`. Upstream's notes say Gen 1 needs `SET:T` plus six date bytes,
  and that Gen 1 ignores commands sent this way, so nothing should change. Still record the clock before and after.

### 10b. Steps

- [ ] The BLE name from M2 section 4 starts with `PMD`, `PWS` or `PMS` (Gen 1). If not, stop and revisit the
      decision above.
- [ ] Pin the latest stable release as in section 3, and read its clock code again: `async_sync_time` in
      `coordinator.py`. On 2026-12-21 that was `v0.14.0`, commit `e2f78ef3d83c1805ebd98e0aed02a78d97e1f457`
      (an annotated tag: `gh api repos/john-k-mcdowell/My-Hughes-Power-Watchdog/commits/<tag> --jq .sha`
      follows it to the commit). Folder: `custom_components/hughes_power_watchdog`.
- [ ] If the pin is newer than v0.14.0, check the table in 10c and the audit's `WATCHDOG_WRITES` against its
      source too. The audit fails on entities it does not know, but a renamed one may not be in the table.
- [ ] Clock in the Hughes app before installing: ____________ After the first connection: ____________
- [ ] Back up (section 2), then install and check the files as in section 4.
- [ ] Turn off **Enable newly added entities** for the integration, as in 5a.
- [ ] Disable every writable entity in the table below, straight away.
- [ ] Then repeat 5d: EPO and neutral protection are still **ON**, checked on the unit, or in the Hughes app with the
      integration disabled (it holds the Watchdog's one connection). If you disabled it, enable it again before
      the audit, which fails while it is disabled. How checked: ____________
- [ ] Run the audit **without** `--only`, then the rest of section 6.
- [ ] Recorder, in 10d.
- [ ] Both integrations together, in 10e.

On Gen 1, two of these really work (upstream): **Restart After Trip** turns power back on after a fault, and was
tested only on a 30 A Gen 1. **Reset Energy Counter** clears the kWh total for good.

### 10c. Writable entities

**Hughes Power Watchdog v0.14.0**

| Off | Name in the UI | Type | Exists on | What it can do | Entity ID |
| --- | --- | --- | --- | --- | --- |
| ☐ | Power Relay | switch | Gen 2 | **Cuts or restores all shore power** | |
| ☐ | Neutral Detection Control | switch | Gen 2 | **Turns off lost-neutral protection** | |
| ☐ | Restart After Trip | button | Gen 1 | **Re-energizes after a trip** | |
| ☐ | Clear Error History | button | Gen 2 | Erases fault records | |
| ☐ | Error Log | to-do list | Both | **On Gen 2, ticking or deleting an item erases it on the device** | |
| ☐ | Reset Energy Counter | button | Both | Zeroes kWh for good | |
| ☐ | Backlight | light | Gen 2 | Changes the display. An "all lights" action would hit it | |
| ☐ | Monitoring | switch | Both | Drops the BLE link, so readings stop | |

Leave these two **enabled**. They change only how often Home Assistant records data, and the integration
loses the setting at restart if they are disabled:

- Reporting mode (select)
- Report interval (number)

Three things to know:

- The Error Log is easy to miss: it is a to-do list, not a button or switch.
- Neutral Detection Control (switch, writable) is not Neutral Detection (sensor, read-only). Keep the sensor.
- Relay Status is experimental on 50 A Gen 2 models (upstream). Do not rely on it to know that power is off.

### 10d. Recorder

The Watchdog reports about once a second by default, roughly 125 MB of database a day (upstream). That wears out
an SD card.

`configs/homeassistant/configuration.yaml` already deals with this:

- The raw Watchdog entities are left out of the recorder. Dashboards still show them live.
- Copies taken once a minute are stored and kept for 14 days. A short surge between copies is not in the history.

**Do not set Reporting mode to Interval.** It slows the live values and makes stale data harder to notice.

- [ ] The Watchdog's real entity IDs contain `watchdog`. If not, the exclusion misses them: correct the list in
      `configuration.yaml`.
- [ ] The `todo_m2_watchdog_` names in `configuration.yaml` and `dashboards/camp-tender.yaml` are replaced with the
      real IDs (`--list` prints them). In the STALE warning's list the names go **without** `sensor.`.
- [ ] If the Watchdog has no line 2 (a 30 A unit), the line 2 names are taken out of that list and the dashboard.
      Otherwise the STALE warning never clears.
- [ ] A raw Watchdog sensor shows no history. A "(1 min)" sensor does.
- [ ] Size of `data/homeassistant/home-assistant_v2.db` today: ________ MB. After 24 h: ________ MB.
      **Pass:** it grows by a few MB a day at most.

### 10e. Both integrations together

The M2 soak measured OneControl alone. The Pi's one Bluetooth adapter now holds two connections, so measure again
before relying on either. All write entities stay disabled, and the phones' OneControl app stays closed.

- [ ] **Watchdog alone, 30 min.** Disable the OneControl integration, so that a Watchdog problem is not blamed on
      the pair. Watchdog disconnects: ______ Longest gap: ______. Then enable OneControl again.
- [ ] **Both, at least 24 h.** Start: ____________ End: ____________

| Measure | OneControl | Watchdog |
| --- | --- | --- |
| Disconnects | | |
| Longest gap in data | | |
| Percent available | | |
| Needed a restart by hand? How many times | | |
| Did "unavailable" ever show as 0? | ☐ no ☐ yes | ☐ no ☐ yes |

- [ ] OneControl is about as available as in the M2 soak (M2 section 9): ______ % then, ______ % now.
      **Fail:** clearly worse. Keep the Watchdog in the Hughes app, and write down what was seen.
- [ ] The shore power STALE warning appeared only when the Watchdog really dropped out.
- [ ] **The warning works.** At the end, disable the Watchdog integration. **Pass:** the STALE warning shows within
      about 15 s, and the "(1 min)" sensors show unavailable from the next minute. Enable it again: the warning
      clears once data arrives. This removes the entities, so it tests a missing value. A frozen value older
      than 10 s, and a negative age (the clock stepping back), cannot be forced here: both were checked only
      in the pinned image, before M0.
- [ ] `shore` is out of `CAMP_TENDER_NOT_FITTED` (section 9), and the gateway shows shore readings.
- [ ] **A stalled link.** Take the Watchdog out of radio range, or wrap it, without switching it off. Watch the gateway's
      `shore.l1.voltage`: stale after ______ s, unavailable after ______ s. **Pass:** once stale, it does not turn valid
      again until the link is really back, apart from at most 6 s after a reconnect. That can repeat at each failed
      reconnect. Times seen as valid again: ______
- [ ] With steady loads, the readings never go stale by themselves. (Their age is the time since any of them changed.)
- [ ] OCTP worked normally all through.
- [ ] Entity audit still clean at the end, without `--only`.

## Sign-off

- [ ] Sections 1 to 9 pass. Name: ____________  Date: ____________
- [ ] At M4: section 10 passes. Name: ____________  Date: ____________

Open problems: ________________________________________________

Sources: integration source at the pinned commits, their READMEs, and the
[Marketplace documentation](https://www.home-assistant.io/integrations/marketplace/). Menu wording can change between
Home Assistant versions.
