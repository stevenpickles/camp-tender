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

### Security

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
