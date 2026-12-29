# Changelog

Notable changes to camp-tender. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org).

## [Unreleased]

### Added

- Release candidates: a `vX.Y.ZrcN` tag on `release/vX.Y.Z` publishes a GitHub
  pre-release, a fixed build for a hardware session. Any tag that is neither a
  release nor a candidate is refused. `dev` now carries `X.Y.Z.dev0`.
- M0 section 1a, the Pi itself: bootloader, no automatic login, rpcbind and
  CUPS off, Bluetooth unblocked, the Pi's own hardware watchdog, OS updates,
  Docker from Debian.
- Home Assistant passes its OneControl and Watchdog readings to the gateway, over
  one MQTT topic. A frozen Watchdog still goes stale. Off by default. An existing
  `configs/mosquitto/acl` needs two new lines from `acl.example`.
- The API sends each value's age, both readings of a conflict, and the health of
  each source.
- The "Shore power data stale" warning also needs a value to have changed within
  10 s, because a stalled Watchdog integration repeats its last values.
- A web UI, the Watch list, served by the gateway at `/` for phones and a wall
  display. It leads with whether anything is wrong, works without the internet,
  and has day and night themes. It has light controls, which stay hidden until
  the gateway offers them. Pretend data from the mock coach says so on screen.
  The API still listens on the Pi only. `CAMP_TENDER_NOT_FITTED` lists what the
  coach does not have; anything else that is missing warns.
- The mock coach's screen can be opened to phones and tablets on the local network
  over HTTPS, without the internet. `scripts/local_https.sh` makes the certificates.
- Devices can be paired by scanning a QR code instead of typing the API token, and
  removed one by one. The first code comes from `camp-tenderctl pair`. Each paired
  device has full control. Off unless `CAMP_TENDER_DEVICES_PATH` is set, which
  only the mock coach does so far.
- The API tells clients what they may offer to control and whether anything can
  send. On the real gateway that is nothing.
- The mock coach's lights can be switched, through the real command path and on
  its virtual bus only.
- A mock coach (`mock_coach/`, `docs/MOCK_COACH.md`): the gateway and Home
  Assistant against pretend OneControl, Victron and Watchdog equipment, with
  scenarios such as lost shore power or a frozen reading. It has its own Compose
  project and a private virtual CAN bus, so it cannot reach `can0`.

### Changed

- The equipment is what the owner's OneControl app lists: 17 lights, 3 climate
  zones, fuel and 2 tank heaters are new, with 3 slides and 4 awnings by name.
  Tanks read empty, 1/3, 2/3 or full, and warn at those steps. Slides and awnings
  say only whether they move, because no position is known to be reliable.
  The fields `light.interior`, `light.awning`, `position.slide`,
  `position.awning`, `water.heater`, `climate.furnace` and
  `climate.air_conditioner` are gone. If `CAMP_TENDER_NOT_FITTED` names one, take
  it out: the gateway does not start with an unknown name.
- The bench CAN board is Waveshare's 2-CH CAN HAT (SKU 17912), not the HAT+:
  SPI0, interrupts 23 and 25, with the can1 overlay line first so can0 is
  `spi0.0`. The udev rule and the can0 service name `spi0.0`, and a static
  test keeps them equal. The Pi is fed by a converter into USB-C.
- M1A now tests the owner's 12 V to 5 V converter instead of the HAT+'s
  regulator. It has no fuse, so a 5 A inline fuse at the source comes first.
  Until then it runs only from a current-limited supply with somebody there. M3
  waits for M1A.
- The release workflow checks the tag against `pyproject.toml` and `uv.lock`
  separately. Before, it read only the lock, while its message named
  `pyproject.toml`.

### Fixed

- M1 and ADR-8 no longer imply the Pi's kernel has `kvaser_usb`. The source
  turned it on, but the installed `6.18.65+rpt-rpi-v8` package lacks it, so
  the Leaf runs from the Windows PC and the three-node test waits for a newer
  kernel.

## [0.1.0] - 2026-12-22

First release. The Changed and Security sections record what changed during
development before it, not fixes to an earlier release.

### Added

- M0 software foundation: in-memory state store, default-deny gatekeeper,
  listen-only IDS-CAN driver, read-only Victron GX driver, REST and WebSocket
  API, telemetry-only MQTT, Compose stack, host units, bench scripts, tests and
  runbooks. No hardware has been validated yet.
- `camp-tenderctl` (`capture`, `frame-diff`, `trace-compare`) and
  `scripts/ha_entity_audit.py`, which the M0 and M1 runbooks use.
- CI starts the gateway image on amd64 and arm64 and checks its health check, API and
  clean stop.

### Changed

- The M0 and M2 checklists cover OneControl only. The Watchdog integration is
  added at M4, with its steps in a new M0 section 10.
- Home Assistant's shore power warning checks both legs and every live value, and
  treats a negative age as stale.
- M4 soaks OneControl and the Watchdog together for 24 h (M0 section 10e).
- M2 checks the main controller, its CAN ports and Lippert TSB 068-001-2024.
- The docs say why ha-onecontrol must stay at v1.0.60 or later, and record the HAT's
  power and isolation limits and the Leaf's timestamps.

### Security

- A command whose request ends early, by a disconnect, the timeout or a cancelled
  handler, is revoked. The answer, or the log, says whether it was sent. Before, a
  transmit job already running could send after the 499 or 504.
- Request IDs are kept only for requests that carry an issued ticket and pass the rate
  limit. Junk filled the ID memory as fast as requests could be sent, refusing every
  command until a restart; it now takes over 5 hours.
- The allowlist refuses never-writable raw device types (slide or awning motor,
  generator, leveler) at startup, whatever class the entry claims.
- A value whose age is negative or not a number is unavailable, not valid.
- The can0 script refuses to run without can0's SPI device, so a swapped can0/can1
  cannot pass, and reads back the transmit queue length. The bench loopback puts
  can0 back through its systemd unit.
- The bench tests take the can0 lock, as the gateway does, and the Kvaser harness
  opens only the Leaf, never a HAT channel.
- Home Assistant can call only BlueZ on the host's D-Bus, through a filtering proxy,
  so it cannot ask systemd to take `can0` out of listen-only.
- The entity audit fails while an audited integration is disabled, and counts an
  entity disabled only through its device or integration as enabled, because
  Home Assistant enables it again with them.
