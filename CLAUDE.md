# CLAUDE.md

Guidance for Claude Code (and people) working in this repository.

## Project

camp-tender: a local control and telemetry gateway for a 2025 Brinkley Model G
3250 fifth wheel with Lippert OneControl. It listens to the coach networks,
holds the authoritative state in memory, and serves it to local clients. The
factory boards, relays and wall panel stay wired and are the fallback.

Read before working in an area:

- `docs/ARCHITECTURE.md`: decisions ADR-1 to ADR-8 and the state invariants
- `docs/M0_safety_checklist.md`, `docs/M1_bench_qualification.md`,
  `docs/M2_coach_recon_sheet.md`: the manual gates
- `docs/test_traceability.md`: which test or gate proves which rule
- `docs/RELEASING.md`: how a release is cut

## Hard rules

This controls equipment that can crush, burn or flood. Safety outranks
features, and a safety test is never weakened to make a change pass.

- Every equipment write goes through `gatekeeper.py`: default deny, one-use
  authorization, identity re-checked immediately before each frame.
- Class D (slides, jacks, leveling, awnings, generator start/stop) is read-only
  forever. Class C stays denied until its interlocks exist and are validated.
- Never target a CAN address alone. A relay ON and a motor FORWARD are the same
  frame on IDS-CAN, and addresses move across power cycles.
- One process owns `can0`. No `can2tcp`, no shared CAN sockets.
- MQTT is telemetry only: never subscribe to a command topic, never publish
  retained, QoS 0. Only the GX and Home Assistant drivers subscribe, for readings. Commands arrive only over the authenticated REST endpoint.
- Nothing is replayed after a reconnect, restart or reboot.
- A missing or timed-out value is `unavailable`, never `0`.
- Never invent a hardware fact (node address, frame byte, device-tree path,
  entity ID, product ID). Use a typed placeholder and a `TODO(M1B)`, `TODO(M2)`
  or `TODO(M3)` marker that says how to fill it.
- No BLE driver in this package; Phase 1 BLE lives in Home Assistant.

## Development

`make check` is the gate: `ruff check`, `ruff format --check`, `mypy`, `pytest`.
CI runs the same commands on Linux and Windows. Without `make`:

```
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy gateway/src mock_coach
uv run pytest
```

`vcan0` tests need Linux and skip elsewhere with a reason; CI runs them.

## Branches, reviews and releases

- `feature/<n>/<short-description>`, branched from `dev`, where `<n>` goes up by
  one per feature. One focused feature per branch.
- `dev` is the integration branch, `main` is stable. Both are protected: every
  change lands through a pull request with green CI, never a direct push, local
  merge or force push.
- **Fable reviews every feature branch before its PR is opened.** Run the review
  on the full `dev...HEAD` diff with a Fable agent, fix or answer every finding,
  have the fixes re-reviewed, then open the PR and summarize the review in it.
- Opening the PR is not permission to merge it. Merge only when asked, and only
  after every check has passed. Then delete the feature branch, locally and on
  the remote.
- Releases are cut on `release/vX.Y.Z` from `dev`, merged into `main` by PR,
  tagged `vX.Y.Z` on `main`, then merged back into `dev` by PR with the next
  version bump. Semantic Versioning. See `docs/RELEASING.md`.
- Commit granularly, grouped by purpose; messages lead with why. No AI
  attribution trailers or footers in commits or PRs.
