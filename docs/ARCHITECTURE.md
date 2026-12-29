# Architecture and decisions

How to read the evidence labels:

- **Verified**: checked in this repo or read directly from the source named.
- **Upstream**: stated by a third-party document, not checked on this coach.
- **Assumed**: needs a gate (M1 to M5) before anything relies on it.

## What M0 can do

**The gateway cannot transmit on the coach bus in M0.** Four things are each enough to stop it:

1. `can0` is configured listen-only, and the driver refuses to execute in that mode. The driver also refuses
   transmit mode on any real CAN interface, and the configuration rejects `CAMP_TENDER_CAN_LISTEN_ONLY=false`.
2. The allowlist is empty, so the gatekeeper denies every target.
3. The default encoder raises `ProtocolUnverifiedError`. No frame format is implemented.
4. There is no seed/key session code. IDS-CAN devices ignore commands without a
   session (upstream), and designing one is an M5 item.

**Those four protect only against the gateway itself.** Against any other program on the Pi, the CAN controller's
listen-only mode is the only thing that stops a send. Home Assistant has no way left that we know of to turn that mode
off: it has no `NET_ADMIN`, and over D-Bus it can call only BlueZ (see blocker 3 for what that leaves). It still runs as root on the host's network, so
until M5 gives `can0` its own network namespace, install only the integrations M0 pins.

The gateway holds state in memory and serves it from there. Clients never trigger
BLE or CAN discovery. The factory boards, relays and OCTP wall panel stay wired and
work without the gateway.

```mermaid
flowchart LR
  CAN[Coach IDS-CAN] -->|listen-only| D[ids_can driver] --> S[State store]
  GX[Victron GX] -->|read-only MQTT| S
  S --> WS[REST + WebSocket] --> C[HA, phone, wall display]
  S --> MQ[MQTT, telemetry only] --> C
  BLE[OneControl + Watchdog BLE] --> HA[Home Assistant integrations]
  HA -->|readings only, one MQTT topic| S
```

In Phase 1 the BLE links live in Home Assistant, which passes their readings to the gateway (ADR-6). This package
has no BLE driver.

## ADR-1: Direct IDS-CAN tap

**Decision.** Tap the coach bus with an isolated CAN interface at 250 kbit/s through
Linux SocketCAN.

- The bus is Lippert's proprietary IDS-CAN. It is **not RV-C**, CANopen or J1939, so
  RV-C tools and decoders do not apply. (Upstream, from a Grand Design coach.)
- Status arrives as 11-bit broadcasts. Directed messages use 29-bit IDs. (Upstream.)
- Every frame fact is marked `VERIFY_FROM_M3_CAPTURE` until seen on this G3250.
- The Wi-Fi bridge on TCP port 6969 is deferred. At M2, look for an SSID named
  `MyRV_<serial>` and write down whether it exists. Do not join it.

## ADR-2: The host owns the hardware

**Decision.** Raspberry Pi OS Lite 64-bit on the Pi 4B owns SPI overlays, udev names,
CAN bring-up (systemd, listen-only) and BlueZ. Applications run in Docker Compose
without `--privileged`. The gateway is Python asyncio.

- The gateway container has no `NET_ADMIN` and no D-Bus socket. It cannot change the CAN mode, so a bug or
  a compromise in it cannot turn listen-only off.
- The Home Assistant container runs as root and needs BlueZ over D-Bus. It gets a filtered socket on which it can
  call only `org.bluez` (`host/camp-tender-dbus-proxy.service`), never the host's own. With the host's socket it could ask
  systemd to start a root unit, and so turn listen-only off.
- The cost: it cannot reset the link either. See the limitation under ADR-4.
- The Pi has no RTC. Safety timing uses the monotonic clock only.
- Phase 1 CAN: a Waveshare 2-CH CAN HAT (SKU 17912, two MCP2515 on SPI0, isolated). It has no power
  input of its own and runs from the Pi's 5 V header (schematic). On the bench a 12 V to 5 V converter
  of the owner's own design feeds the Pi's USB-C: 6.5 to 42 V in, 5 V at 5 A out, with a 5 A current
  limit and reverse polarity protection. That is the owner's statement; M1A checks it only up to 15 W
  and 30 V. It has no fuse of its own, so a 5 A inline fuse goes next to the 12 V source.
  - **One supply only: the converter into USB-C. Nothing else feeds the Pi's 5 V pins.**
  - Both CAN channels share one isolated ground and supply (schematic), so never connect electrically
    independent vehicle domains to the two ports.
  - 120 ohm jumpers on for the bench loopback, off before the HAT goes on the coach. See
    [M1](M1_bench_qualification.md).
- Leave the blue USB 3.0 ports empty (2.4 GHz noise). Use Ethernet or 5 GHz Wi-Fi.

**Phase 2 hardware is decided at M6, each part on its own evidence:**

| Part | Candidate | Note |
| --- | --- | --- |
| CAN front end | STM32G474 or H723 with ISO1042 | The ISO1042 has no silent pin, so a hardware TX inhibit needs external gating of TXD |
| Host | CM4 with eMMC | Removes the SD card |
| Display | 7 to 10 inch, no battery | Avoids a lithium battery in a coach that freezes and bakes |

## ADR-3: BLE stopgap before the trip

**Decision.** Use two community integrations in Home Assistant for telemetry, with
**every BLE equipment write disabled**:

- `phurth/ha-onecontrol`, v1.0.60 or later. Each of these releases fixed something that matters
  here, or may once the coach's gateway type is known at M2, so never roll back below v1.0.60
  (upstream release notes):
  - v1.0.55, on IDS-CAN (Unity) gateways: after a command from Home Assistant, the wall panel
    could stay locked out of that device until the gateway was power-cycled. It matters even with
    writes off, because a rollback would bring the bug back for anyone who turns one on.
  - v1.0.56: on MyRvLink gateways, an entity could start showing, and switching, a different
    device after the gateway rebuilt its device table.
  - v1.0.60: a stalled connection could leave every entity unavailable until Home Assistant
    restarted.
- `john-k-mcdowell/My-Hughes-Power-Watchdog`, added at M4, not before

Exact pins and the entity-by-entity lockdown are in
[M0_safety_checklist.md](M0_safety_checklist.md).

Disabling entities stops people, automations and voice from sending commands. It does
**not** make the integrations silent (verified by reading v1.0.62 and v0.14.0):

- On IDS-CAN type gateways, `ha-onecontrol` claims an address on the coach bus, announces
  itself as a OneControl phone app, and requests device IDs about every 3 s.
- The Watchdog integration writes the device clock once per BLE connection. On Gen 2 the
  month is one too high (13 in December); Gen 1 should ignore the command it gets. See
  M0 section 10.
- `ha-onecontrol` queues relay and cover commands while disconnected and sends any under
  30 s old after it reconnects. This is the replay ADR-4 forbids, and a second reason the
  write entities must stay disabled.

## ADR-4: Command safety

### Classes

| Class | What | Rule |
| --- | --- | --- |
| A | Telemetry | Read-only |
| B | Interior and exterior lighting | The only class that can ever be allowlisted today |
| C | Water pump, water heater, furnace, tank heaters, HVAC and similar | Denied until its interlocks exist and are validated |
| D | Slides, jacks, leveling, awnings, generator start/stop | Read-only forever |

A relay ON and a motor FORWARD are the **same frame shape** on IDS-CAN (upstream). Only
the identity of the target tells them apart. That is why identity checks matter more here
than frame checks.

**The goal is control from the UI** (the owner, 2026-12-26: "eventually ... all controllable parts of the camper").
Read-only is where the project is, not where it ends. This table is what the code enforces today. Moving anything out
of C or D is a separate decision for each kind of equipment, with its own interlocks and review.

**Winter trip rule: control the furnace and tank heaters only from the factory panel.**

### The five safeguards

1. **Allowlist in the gatekeeper.** Default deny. Every write passes `gatekeeper.py`. A bad
   allowlist file stops startup; it is never partly loaded.
2. **Identity re-verified immediately before each frame.** The full identity must match exactly one node, alone at
   its address, seen in the last 3 s. It is made of product ID, product instance, device type, device class, function
   name, device instance and function instance. A static address is never enough, because addresses can move.
   Byte 7 of the announcement (capabilities) is **not** compared yet. **Decide at M3:** add it if captures show that it
   never changes for a node, including across power cycles and while the device operates.
3. **Exclusive `can0`.** One process holds an OS lock for its whole life. No `can2tcp`, no
   shared sockets. **The lock stops only programs that check it: see blocker 2.**
4. **Nothing stale leaves the controller.** `restart-ms 0`, a minimal TX queue, flush on error,
   and no retry. **One-shot was part of this design and is not available: see blocker 1.**
5. **No commands over MQTT.** Commands arrive only on the authenticated REST endpoint with a 2 s
   lifetime, a UUID, the boot nonce, duplicate suppression and a rate limit. Losing the link
   inhibits writes at once. Nothing is replayed after a reconnect, restart or reboot.

### Write path

```mermaid
sequenceDiagram
  participant C as Client
  participant A as REST API
  participant G as Gatekeeper
  participant D as CAN driver
  C->>A: POST /api/v1/command-tickets
  A->>G: issue_ticket()
  G-->>C: ticket, boot nonce, epochs (2 s starts now)
  C->>A: POST /api/v1/commands (ticket, UUID, nonce, epochs, action)
  A->>G: authorize()
  Note over G: single use, not expired, not duplicate,<br/>rate, epochs, allowlist, identity
  G-->>A: AuthorizedCommand
  A->>D: execute()
  Note over D: M0 stops here: ListenOnlyError
  D->>G: redeem(), right before the frame
  Note over G: same 2 s, identity checked again
  D->>D: encode, send once
```

Clients are told which fields they may offer to control (`controls`, from the enabled allowlist entries) and whether any
driver can send now (`commands_available`). Both are only for display: every command is checked in full whatever a
client believes. On the real gateway the list is empty and nothing can be sent.

The [mock coach](MOCK_COACH.md) runs this whole path with pretend lights on a virtual bus. The parts that allow it live
in `mock_coach/`, not in the gateway: a type map, an allowlist and an encoder. The block on real interfaces still holds
there.

### Why the gateway issues tickets

The Pi has no RTC, so its wall clock can be wrong after a cold start with no network. Phone
clocks cannot be trusted for safety either. A client therefore never proves freshness with a
timestamp. It returns a ticket the gateway issued.

- A ticket is valid while its age is **less than 2.0 s** on the gateway's own monotonic clock.
  At exactly 2.0 s it has expired.
- The 2 s starts at issue and still applies at `redeem()`, just before the frame.
- A ticket works once, and a failed attempt still uses it up. Its UUID is used up too once the request
  has an issued ticket and has passed the inhibit, nonce, duplicate and rate checks. A request refused
  before that could never have been sent, so its UUID is not kept. Filling the memory then takes the
  token and at least 100,000 attempts at the rate limit: over 5 hours at 5 a second.
- A command not yet redeemed when its request ends, by a disconnect, the timeout or a cancelled
  handler, is revoked. One already redeemed may still be sent: the answer says so, or the log if
  there is no answer.
- `boot_nonce` is new for each process, so nothing from before a restart is accepted.
- The connection and inventory epochs must match, so a command formed against an old view of the
  bus is refused.
- The gatekeeper starts inhibited until the link is up. Bus-off and similar faults latch: a
  reconnect does not clear them. **There is no reset command yet. Only a restart of the gateway clears a latch**, and
  an automatic restart does so with nobody involved (blocker 4).
- Addresses `0x00` and `0xFF` are refused as a precaution. No source says what they mean on this bus.
- If the memory for used UUIDs fills up, new commands are refused. Old UUIDs are never forgotten.

### M5 blockers

**Every one of these must be solved before anything transmits on the coach.** In M0 they do no harm, because `can0`
is listen-only.

| # | Blocker | Evidence | Direction |
| --- | --- | --- | --- |
| 1 | The MCP2515 retries an unacknowledged frame without limit | Read in the driver source; M1B B8 tests it | See below |
| 2 | Any process on the Pi's host network can send on `can0`, past the gatekeeper and the lock. That includes Home Assistant | Shown on `vcan0`: a container running as `nobody` with no capabilities sent a frame | A network namespace that only the gateway has |
| 3 | Home Assistant's D-Bus access could start root units on the host, and so change `can0` | **Fixed in software**, tested on a private bus with stand-in services. Not yet run on the Pi | M0 section 4 installs it; the M2 soak confirms Bluetooth works through it |
| 4 | A container restart or reboot clears a latched fault, with nobody involved | Read in the code and Compose file | Decide whether a latch must survive a restart, and add an operator reset |
| 5 | No session (seed/key) code and no verified encoder | Not written, on purpose | Design from M3 captures |
| 6 | A node counts as present for 3 s after it was last heard. A change at that address inside the window is unseen until the new node announces itself | By design; tested up to that limit | Measure real announcement timing at M3, then choose the window |

### Blocker 3: what the D-Bus filter leaves open

None of these is a known way to `can0`. They are why the filter is not treated as a complete wall.

- **All of BlueZ.** Home Assistant can use its whole API, not only scanning. That includes pairing a nearby keyboard,
  which would type on the Pi's console, so M0 checks that nobody is logged in there automatically.
- **Broadcast signals.** The proxy lets a client send signals to the whole bus (tested). No Pi OS service is known to
  act on one without checking who sent it, but that was not audited.
- **Abstract sockets.** The container shares the host's network, and with it any abstract Unix socket. M0 lists them.

### Blocker 1 in detail: the MCP2515 keeps retrying

- **No one-shot mode.** The Linux `mcp251x` driver does not support it. The only modes it lists
  are triple sampling, loopback and listen-only. (Verified by reading the source for
  `rpi-6.6.y`, `rpi-6.12.y`, `rpi-6.18.y` and mainline on 2026-12-21. Not yet tried on the Pi.)
  Expect `one-shot on` to be rejected. Do not hide that error.
- **What goes wrong.** Without one-shot, the controller retries a frame until another node
  acknowledges it. If a command is sent while the tap is loose, it can go out when the tap is
  plugged back in, minutes later. The 2 s limit cannot help once the frame is in the chip.
- **The gateway cannot recall it.** A userspace flush does not reach a frame already loaded in the
  MCP2515, and the container has no `NET_ADMIN` to reset the link. From the driver source,
  `ip link set can0 down` on the host clears the pending transmit. M1B tests that.

Options to decide at M5: a patched driver that sets the chip's one-shot bit, a small host helper
that takes the link down when a frame is not confirmed in time, or a different CAN controller.

Listen-only is not affected. In that mode the `rpi-6.18.y` kernel drops outgoing frames before they
reach the driver (verified in source). M1B proves it on the wire.

### What health and status mean

- `GET /healthz` needs no token and answers 200 while the process serves. `degraded` means a fault is latched.
  **`ok` does not mean the CAN link is up.**
- The link state is in the snapshot: `commands_inhibited` and `inhibit_reason`.
- After a permanent CAN fault, such as a wrong mode, the driver stops but the gateway keeps serving. Exiting would
  cause a restart, and that would clear the latch.
- Lost frames are written to the gateway log only. The API does not show them. An `rx_overruns` value of `None`
  means the count could not be read. It is not zero.

### What can reach what

| Interface | Reachable from | Protection |
| --- | --- | --- |
| Gateway API, port 8099 | The Pi only, by default | Bearer token. Plain HTTP, so never open it to the LAN directly: put HTTPS in front (ADR-5) |
| MQTT broker, port 1883 | The Pi only | Accounts and an ACL that denies command topics |
| Home Assistant, port 8123 | **The whole coach network** | Home Assistant login. Finish onboarding at once |
| `can0` | Any process on the Pi's host network | Listen-only mode |

### What has not been proven yet

- The hardware bench test (`pytest -m hil`) has never run.
- `scripts/can0_listen_only.sh` has configured a real MCP2515 on the bench Pi (2026-12-26), on an open bus. Its refusal
  of a wrong SPI device has not yet fired on hardware.
- The gateway's mode check has accepted a real listen-only MCP2515 on an open bus (2026-12-26). It has never seen a
  real one in normal mode, and nothing has crossed that bus yet.
- The dashboard's entities and the templates have run against the [mock coach](MOCK_COACH.md) (2026-12-26), never
  against real equipment.

M1B and M2 close these.

## ADR-5: One web UI

**Decision.** One web UI serves the phone and the wall display, using the same REST and WebSocket
API as every other client. There is no second front end with its own rules. The UI has no special
privileges: the gatekeeper decides.

Clients mark data stale after 3 s without a message and disconnected after 10 s. A client that
detects a gap in revisions asks for a new snapshot. This UI does so by reconnecting.

The UI is the **Watch list** design, chosen by the owner on 2026-12-26: one sentence says whether
anything is wrong, then exceptions, six main figures, and a list of every reading.

- **Files.** Plain HTML, CSS and JavaScript modules in `gateway/src/camp_tender/web/`, with no
  framework, no build step and nothing from another host. The gateway serves them at `/`.
- **Without a token.** Those files, and no others, are open to read: they hold no secrets, and a
  browser cannot send a token for a page it is opening. The list is fixed in `web_ui.py`. A
  Content-Security-Policy lets only these files run and lets them talk only to the gateway.
- **The token** is typed once. It goes in the `Authorization` header and in the WebSocket's first
  message, never in a URL. It is forgotten with the tab, unless the user has it remembered.
- **Paired devices** (`devices.py`) have a token each, so nobody types one and a lost phone can be
  removed alone. A signed-in screen, or `camp-tenderctl pair`, shows a QR code with a pairing code. The
  new device trades that for its own token and keeps it.
  - A code works once, for two minutes, and only the newest one works. It is in the part of the link
    after `#`, which browsers do not send, and the page takes it out of the address bar at once.
  - The gateway stores hashes of tokens, never the tokens or codes.
  - **Every paired device has full control, and can add and remove devices** (the owner's decision,
    2026-12-26, for the proof of concept). TODO(M5): decide again before anything real can be switched,
    for example a view-only choice for guests.
  - Removing a device closes its connection and cancels the waiting code. A command that the gateway had
    already accepted is not taken back. Devices that the removed one had added stay, so check the list.
  - Signing out, or pairing the same browser again, takes its old entry off the list.
  - It is off, and its open path closed, unless `CAMP_TENDER_DEVICES_PATH` is set. So far only the mock coach sets it.
- **Exceptions.** One dead source is one exception, not one for each of its readings. Warning levels
  are in `web/limits.mjs`. They are design choices, not facts about this coach. The tanks report only
  0/3, 1/3, 2/3 or 3/3 (the owner, 2026-12-28), so the screen shows those words and not a percentage. Waste
  warns at 2/3 and is critical when full (the owner, 2026-12-27). Fresh water warns at 1/3 and is
  critical when empty (proposed to the owner, who did not object). Fuel follows fresh water for now.
- **The equipment** is what the owner's OneControl app lists (2026-12-27): 17 lights, 3 climate zones,
  5 tanks, 2 tank heaters, the water pump, 3 slides, 4 awnings, the leveler and the generator. A light
  and an awning motor there have the same name, such as "Front Awning". A name therefore never
  identifies equipment: the gatekeeper checks the device's type and identity as well.
- **What the coach does not have** is listed by the owner in `CAMP_TENDER_NOT_FITTED`. The gateway then
  has no record for it. Nothing is guessed to be absent: a mistyped name in that list stops startup.
- **"Not available yet".** A missing tank, shore, solar or GX reading is always an exception while the
  gateway has a record for it. If nothing has sent it since the gateway started, the screen says so
  and asks to check its name. Any other reading is an exception once its source has sent it, even as
  missing, or if this browser has seen it work. Until then it is not available yet: on the coach,
  lights, pumps and climate have no read-only source (ADR-6). Signing out forgets what was seen.
- **Light requests.** A button appears only for a `light.` ID that the gateway offers. One tap makes
  one attempt. The screen says "Confirmed" only when telemetry reports the change, and "Not
  confirmed" after 10 s without it. Nothing is retried, and nothing survives a lost link or a reload.

The API still listens on `127.0.0.1` over plain HTTP. On a network, anyone who can listen could read
the token. **Phones and a wall tablet reach it over the coach's own Wi-Fi, by HTTPS, with no internet**
(decided 2026-12-27). So far only the mock coach has this.

- A small proxy (Caddy) in its own container holds the certificate. No encryption code runs in the process
  that owns the CAN bus, and the gateway keeps its own checks.
- The Pi is its own certificate authority (`scripts/local_https.sh`). Each device must be told once to trust
  it. The authority's own key is thrown away. What stays on the Pi is an issuer limited to the Pi's name,
  the names under it, and no IP address, so that its key, if stolen, cannot pose as another site. Tests
  prove this with OpenSSL. No phone or tablet has been tested with a forged certificate.
- The mock may be open on every network the Pi is on. For the real gateway, which networks see it is to be
  decided on purpose, not copied from the mock.
- Certificates are files that last 800 days, not ones renewed every few hours. The Pi has no
  battery-backed clock, so off-grid its time can be wrong, and short-lived ones could then fail.
- Rejected: plain HTTP, because anyone on that Wi-Fi could read a token; and a public certificate, because
  renewing it needs the internet.

Tailscale (`tailscale serve`) is a stopgap for trying the mock from outside, not the way in. Funnel, which
would open it to the internet, must stay off.

## ADR-6: Native power protocols

**Decision.** Read each power device through its own supported interface instead of a chain of
converters.

- Victron GX: local MQTT, **read-only**. The gateway subscribes to `N/<portal>/#`. The one publish it
  may make is the keepalive on `R/<portal>/keepalive`, every 30 s. `W/` topics are blocked in code.
- After any GX reconnect, all GX values are unavailable until the full publish completes.
- The solar controller, inverter, shunt and BMS models are not known yet. M2 records them and M4
  decides.
- OneControl and Watchdog readings over BLE: **passed on by Home Assistant** (the owner's decision,
  2026-12-26), so that the gateway can serve every value to the UI. Home Assistant publishes one
  message every 2 s to `camp-tender-ha/readings`; the gateway subscribes to that topic alone.
  - What Home Assistant has no entity for is left out of the message, and what it has but cannot read is
    sent as null. So the gateway knows whether a field was ever `reported`, and the UI can say whether to
    look for a wrong name or a dead sensor.
  - Readings only. No command travels over MQTT in either direction, and the gatekeeper never looks
    at these values.
  - The alternative was for the gateway to read Home Assistant's API. That needs an access token,
    which could also operate equipment.
  - **Watchdog readings age by change.** Their age is the time since any of them last changed. The time
    since the last report would not do: with a stalled link the integration repeats its last values
    every 30 s (upstream, v0.14.0). For up to 6 s after a reconnect that brings back old values, those
    can still look fresh. TODO(M4): force a stall and time it (M0 section 10e).
  - **OneControl values have no known age.** They change too rarely, so the integration's "Data Healthy"
    sensor vouches for them, and clients are told so (`vouched`). It takes 15 s to 30 s to notice a dead
    link (upstream, v1.0.62), so with the 2 s period they can stay valid for up to about 37 s after it
    dies. One frozen value on a working link is not noticed at all. TODO(M2): time the first and look
    for the second (M2 section 9).
  - **Some have no read-only source.** In v1.0.62 lights, the water pump, tank heaters and climate zones
    exist only as writable entities, which M0 disables. Those readings stay unavailable on
    the coach until IDS-CAN decoding or a decision about control provides them. **Never enable a
    writable entity to get a reading.** The mock coach provides all of them, so it shows more than the
    coach will.
  - **Nobody can tell from here whether a slide or awning is in or out.** The integration reports the
    motor: "opening", "closing" or "stopped" (upstream, v1.0.62). The motors have no limit switches.
    So these are `motion.` readings, the gateway drops any other word, and the screen says so. The
    integration has an optional position attribute, but this coach's slides report no position (the
    owner, 2026-12-28).
  - It is off until `CAMP_TENDER_HA_READINGS_ENABLED` is set, after M2 fills in the entity IDs (M0
    section 9).

## ADR-7: One owner for each value

**Decision.** Each value has one primary source and at most one secondary. The secondary is used
only while the primary is not valid.

| Value | Primary | Secondary |
| --- | --- | --- |
| Lighting | IDS-CAN | BLE |
| HVAC setpoint | Validated IDS-CAN | BLE |
| Shore voltage and current | Watchdog | Inverter AC input |
| Battery state of charge | Shunt | BMS |
| Battery protection status | BMS | GX |
| Solar | MPPT | GX |
| Generator running | Dedicated status input | GX |
| Tanks | IDS-CAN | BLE |
| Lights, water pump, tank heaters, climate zones | IDS-CAN | BLE |
| Slide, awning and leveling status | IDS-CAN | BLE |

OneControl's own battery voltage and generator state are kept apart, as `onecontrol.` fields, because
this table gives those values to other sources.

### Freshness

| Normal period | Stale after | Unavailable after |
| --- | --- | --- |
| 1 s or faster | more than 3 s | more than 10 s |
| Slower than 1 s | more than 3 missed periods | more than 10 missed periods |

The period is that of the messages which reach the gateway. The Watchdog measures every second, but Home Assistant
passes its readings on every 2 s, so here they are stale after 6 s and unavailable after 20 s. Home Assistant's own
warning comes at 10 s.

### Invariants

- A missing, null or timed-out value is `unavailable` with no value. It is **never `0`**. An empty
  tank and a dead sensor must not look the same.
- Total shore power is reported only when L1 and L2 are both valid.
- A value restored after a restart is stale until a live reading confirms it.
- Two valid sources that disagree produce `conflict`, not a guess or an average. The record names both
  readings.
- Clients get each value's age, or are told that nobody knows it, and each source's health, so that a dead source and a dead sensor can
  be told apart.
- Every record carries its boot ID, epochs and revision. A client can tell a restart from a gap.
- A requested value is never shown as the actual value.
- MQTT is never retained and always QoS 0, so a broker cannot serve an old reading as current.

## ADR-8: Kvaser Leaf v3 as the independent witness

**Decision.** Use a Kvaser Leaf v3 at M1B, M3 and M5 to check what the HAT says. A device cannot
prove its own silence.

- Galvanically isolated, with a hardware Silent Mode and **no internal 120 ohm resistor** (owner's
  brief; check the Kvaser manual).
- Timestamps to 50 µs (owner's brief; check the Kvaser manual). Whether Linux records them, or a host
  timestamp like the HAT's, is to be checked at M1B. Only then can the Leaf be the timing reference
  when M3 and M5 compare traces.
- Linux: mainline `kvaser_usb` through SocketCAN. The driver source includes the Leaf v3's USB ID
  (read in `rpi-6.18.y`). **Never install CANlib on the same host.**
- The source turned `kvaser_usb` on in `rpi-6.18.y` on 2026-12-21 (`rpi-6.12.y` does not build it),
  but the kernel package on the bench Pi on 2026-12-26, `6.18.65+rpt-rpi-v8`, was built without it.
  Until an installed Pi kernel has it, the Leaf runs from the Windows PC. See M1, three-node bench.
- Windows: CANlib with CanKing 7.
- Silent Mode is the default. Transmitting needs an explicit bench flag, and happens only on the bench.

## Milestones

| Gate | Allows | Record |
| --- | --- | --- |
| M0 | Software; BLE telemetry with writes disabled | [M0 checklist](M0_safety_checklist.md) |
| M1A, M1B | Converter power, then CAN, on the bench only | [M1 bench](M1_bench_qualification.md) |
| M2 | Coach survey and BLE soak. No CAN device connected | [M2 recon sheet](M2_coach_recon_sheet.md) |
| M3 | Passive capture on the coach bus, listen-only | To be written from M2 results |
| M4 | Power telemetry | To be written |
| M5 | Control of allowlisted lighting | Needs all six [M5 blockers](#m5-blockers) solved |
| M6 | Phase 2 hardware decision | To be written |

Which test proves which rule: [test_traceability.md](test_traceability.md).

## Sources

- All IDS-CAN frame facts: `IDS-CAN.md`, "Reverse-engineering the OneControl bus", and `discover.yaml`, in
  [andrewcfitz/esphome-onecontrol](https://github.com/andrewcfitz/esphome-onecontrol) at commit
  `b3dc0b14231d99ba119b275ffcac3d770db00e74`. They come from a Grand Design coach, not this G3250. The notes cite
  [manos/OneControl-RV-C-Protocol](https://github.com/manos/OneControl-RV-C-Protocol) and
  [D-Jeffrey/UnityX-canbus](https://github.com/D-Jeffrey/UnityX-canbus).
- [phurth/ha-onecontrol](https://github.com/phurth/ha-onecontrol) at v1.0.62
- [john-k-mcdowell/My-Hughes-Power-Watchdog](https://github.com/john-k-mcdowell/My-Hughes-Power-Watchdog) at v0.14.0
- [raspberrypi/linux](https://github.com/raspberrypi/linux), `drivers/net/can/spi/mcp251x.c`
- [Waveshare 2-CH CAN HAT wiki](https://www.waveshare.com/wiki/2-CH_CAN_HAT) and
  [schematic](https://files.waveshare.com/upload/1/15/2-CH-CAN-HAT-Schematic.pdf)
