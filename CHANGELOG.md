# Changelog

Notable changes to camp-tender. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org).

## [Unreleased]

### Added

- M0 software foundation: in-memory state store, default-deny gatekeeper,
  listen-only IDS-CAN driver, read-only Victron GX driver, REST and WebSocket
  API, telemetry-only MQTT, Compose stack, host units, bench scripts, tests and
  runbooks. No hardware has been validated yet.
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

- Home Assistant can call only BlueZ on the host's D-Bus, through a filtering proxy,
  so it cannot ask systemd to take `can0` out of listen-only.
- The entity audit fails while an audited integration is disabled, and counts an
  entity disabled only through its device or integration as enabled, because
  Home Assistant enables it again with them.
