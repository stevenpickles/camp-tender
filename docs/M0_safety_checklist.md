# M0 safety checklist: Home Assistant BLE lockdown

Goal: BLE telemetry in Home Assistant with no way to operate equipment from it.

**Winter trip rule: furnace and tank heaters are operated only from the factory panel.**

Date: ____________  Home Assistant version: ____________  Host: ____________

## Emergency: take the gateway out

The factory panel keeps working through all of this.

1. For a moving slide, awning or jack, use the factory control or the coach's own disconnect.
   Unplugging the gateway does not stop a motor that something else started.
2. Pull the Pi's power. From M1A on, that means the inline fuse on the HAT feed. Skip a clean shutdown
   if you are in a hurry.
3. To keep the Pi up but stop everything on it: `docker stop $(docker ps -q)`
4. To cut only the BLE link: **Settings > Devices & services > OneControl > three dots > Disable**.

- [ ] I know where the Pi's plug or fuse is, and I tried step 2 once with the panel still working.
      Result: ____________

## 1. Two decisions before installing the Watchdog integration

Both come from reading the source at the pinned version. No entity setting changes either one.

- [ ] **Clock write.** The integration sets the Watchdog's clock on every BLE connection. The V2 code
      sends the month as `month + 1`, so in December it sends **13**. Upstream's protocol notes say
      `MONTH+1`, but this looks like an off-by-one error: the same integration reads months back without
      an offset. What the device does with month 13 is unknown. Gen 1 gets a separate `setTime` write.
      - Safest: wait for upstream to answer, and use the Hughes app until then.
      - If you accept it: check the clock and any schedules in the Hughes app before and after.
      - Decision: ☐ wait ☐ accept. Before: ____________ After: ____________
- [ ] **One connection.** The Watchdog accepts one BLE connection at a time (upstream). While Home
      Assistant is connected, the Hughes app may not be.

And one for OneControl:

- [ ] **It is not silent.** On IDS-CAN type gateways it joins the coach bus as if it were a phone app and
      asks for device IDs about every 3 s. That is normal app behavior, not an equipment command. Disable
      the integration before taking a clean M3 capture.

## 2. Back up, and prove the backup restores

- [ ] Update Home Assistant first. 2026.11 or later is needed for the Marketplace. The Home Assistant site
      currently shows a critical security notice asking for **2026.12.2 or later**.
- [ ] Make a full backup and copy it off the Pi. File: ____________
- [ ] Save the encryption key somewhere other than the Pi.
- [ ] Restore it onto a spare SD card or test instance, and log in.

**Pass:** the restored system starts and your login works. **Fail:** do not continue. An untested backup is
not a rollback.

## 3. Pin the versions

Latest stable releases on 2026-12-21. Do not use prereleases (`b` or `-beta`).

| | OneControl | Hughes Power Watchdog |
| --- | --- | --- |
| Repository | `phurth/ha-onecontrol` | `john-k-mcdowell/My-Hughes-Power-Watchdog` |
| Tag | `v1.0.62` | `v0.14.0` |
| **Commit** | `3d5f3ca124601c2a87a9ecd40dfc66dd64275b92` | `e2f78ef3d83c1805ebd98e0aed02a78d97e1f457` |
| Tag type | Lightweight (points at the commit) | Annotated (tag object `b0ebb8d8a046723b85cd1296f86e47257398cb44`) |
| Released | 2026-12-05 | 2026-12-19 |
| Folder | `custom_components/ha_onecontrol` | `custom_components/hughes_power_watchdog` |

- v0.14.0 was two days old when pinned. It fixes stuck BLE connections. The previous stable is `v0.13.0`,
  commit `c9f45793a7a9b9cf43bad12f0838b15edd0b347d`.
- An annotated tag has its own SHA, which is not the commit. This command follows the tag to the commit:

```
gh api repos/phurth/ha-onecontrol/commits/v1.0.62 --jq .sha
gh api repos/john-k-mcdowell/My-Hughes-Power-Watchdog/commits/v0.14.0 --jq .sha
```

- [ ] Both print the commits in the table. **Fail:** the tag was moved. Stop and find out why.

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
      nothing. A paired Bluetooth keyboard could otherwise type there. If it prints anything, run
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

  Do the same for the Watchdog. **Pass:** the SHA matches the table and `diff` prints nothing.
  Result: ____________

- [ ] Leave both update entities alone. The Marketplace does not update by itself, but check that no
      automation installs updates.

**Any update later:** back up, change the pin here, then repeat sections 3 to 7. An update can add writable
entities.

## 5. Lock down BLE writes

Do this straight after setup, in one sitting. Entities are live until you disable them.

### 5a. Stop new entities from appearing enabled

- [ ] OneControl: **Settings > Devices & services > OneControl > three dots > System options**. Turn OFF
      **Enable newly added entities**.
- [ ] Hughes Power Watchdog: the same.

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

### 5d. Leave the hardware protection on

- [ ] The Watchdog's own emergency power off (EPO) and neutral protection are **ON**, checked in the Hughes app
      or on the unit. Home Assistant is never the protection. How checked: ____________

## 6. Prove the lockdown

Home Assistant can take 3 minutes to save a change, so wait that long first. Then, on the Pi, from the repository:

```
sudo python3 scripts/ha_entity_audit.py; echo "exit code $?"
```

| Exit code | Meaning |
| --- | --- |
| 0 | Pass, **for OneControl and the Watchdog only** |
| 1 | Problems found. Fix each one listed |
| 2 | Could not audit. This is **not** a pass |

If only one integration is installed, add `--only <integration>` (see `--help`).

- [ ] Exit code 0. Output saved: ____________
- [ ] Go through the script's **"NOT CHECKED, review by hand"** list. Nothing on it can operate coach equipment.
      Exceptions: ____________
- [ ] Look through the Home Assistant YAML files for entities without a `unique_id`. They never appear in the
      registry, so the script cannot see them. None can operate coach equipment.
- [ ] In **Settings > Devices & services > Entities**, filter by each integration. Show enabled entities only. No
      `switch`, `light`, `climate`, `button`, `cover` or `todo` is listed.
- [ ] In **Developer tools > Actions**, `ha_onecontrol.hold_cover` is not offered.
- [ ] Restart Home Assistant and run the audit again. Same result.
- [ ] Run it again after 24 h, since devices can be discovered late.

**Pass:** every box above. **Fail:** disable the integration, fix it, then start section 6 again.

Result: ____________  Date: ____________

## 7. Recorder

The Watchdog reports about once a second by default, roughly 125 MB of database a day (upstream). That wears out
an SD card.

`configs/homeassistant/configuration.yaml` already deals with this:

- The raw Watchdog entities are left out of the recorder. Dashboards still show them live.
- Copies taken once a minute are stored and kept for 14 days. A short surge between copies is not in the history.

**Do not set Reporting mode to Interval.** It slows the live values and makes stale data harder to notice.

- [ ] The Watchdog's real entity IDs contain `watchdog`. If not, the exclusion misses them: correct the list in
      `configuration.yaml`.
- [ ] The `todo_m2_` names in `configuration.yaml` and `dashboards/camp-tender.yaml` are replaced with the real IDs
      (`--list` prints them).
- [ ] A raw Watchdog sensor shows no history. A "(1 min)" sensor does.
- [ ] Size of `data/homeassistant/home-assistant_v2.db` today: ________ MB. After 24 h: ________ MB.
      **Pass:** it grows by a few MB a day at most.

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
- [ ] `CAMP_TENDER_API_HOST` is `127.0.0.1`. The router forwards no port to the Pi (8123, 8099 or 1883).

## Sign-off

- [ ] Sections 1 to 9 pass. Name: ____________  Date: ____________

Open problems: ________________________________________________

Sources: integration source at the pinned commits, their READMEs, and the
[Marketplace documentation](https://www.home-assistant.io/integrations/marketplace/). Menu wording can change between
Home Assistant versions.
