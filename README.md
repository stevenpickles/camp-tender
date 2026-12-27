# camp-tender

A local control and telemetry gateway for a 2025 Brinkley Model G 3250 fifth
wheel with Lippert OneControl. It keeps the coach's state in memory and serves
it over the local network, so a phone or wall display gets an answer without
waiting for BLE or CAN discovery. The factory panel and boards keep working
without it.

**Status: M0, software only.** Nothing here has been validated on hardware. The
CAN interface is listen-only, the write allowlist is empty, and the command
encoder is deliberately unimplemented, so this version cannot operate equipment.

| Milestone | What it proves |
| --- | --- |
| M0 | Software foundation, tests, runbooks |
| M1A / M1B | Bench power, then bench CAN |
| M2 | Coach recon and BLE soak |
| M3 | Passive IDS-CAN capture |
| M4 | Power telemetry |
| M5 | Validated CAN control of lighting |
| M6 | Decision on Phase 2 hardware |

## Start here

- [Architecture and decisions](docs/ARCHITECTURE.md)
- [M0 safety checklist](docs/M0_safety_checklist.md), then
  [M1 bench qualification](docs/M1_bench_qualification.md) and the
  [M2 coach recon sheet](docs/M2_coach_recon_sheet.md)
- [Mock coach](docs/MOCK_COACH.md): run everything with nothing connected
- [Test traceability](docs/test_traceability.md)
- [Contributing rules](CLAUDE.md) and [releasing](docs/RELEASING.md)

## The web UI

The gateway serves it at `/`, on `127.0.0.1:8099` by default. It asks once for the
API token. To see it from another computer, use a tunnel:
`ssh -L 8099:127.0.0.1:8099 <user>@<pi>`, then open <http://localhost:8099>. The
API is plain HTTP, so phones and tablets reach it through an HTTPS proxy on the
local network, which so far only the [mock coach](docs/MOCK_COACH.md) has
([ADR-5](docs/ARCHITECTURE.md#adr-5-one-web-ui)).

## Develop

Needs [uv](https://docs.astral.sh/uv/), and [Node.js](https://nodejs.org) to test
the web UI's logic. Without Node those tests skip.

```
uv sync --locked
make check
```

MIT licensed.
