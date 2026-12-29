# M2 coach recon sheet: Brinkley Model G 3250

**Look and record. No CAN device is connected to the coach in M2.** No HAT, no Leaf, no splitter.

The one measurement that touches the bus is a resistance reading with a multimeter, with the coach fully powered down (section 3).

- Write "not found" instead of leaving a blank. Do not guess.
- Do not operate slides, jacks, awnings or the generator to find something out.
- Serials, PINs and passwords go on paper or in a private file, **never in this git repo**.

Date: ____________  Location: ____________  Outside temp: ______  Shore / battery: ____________

## 1. Coach and Lippert parts

| Item | Where found | Part / model number | Serial | Photo |
| --- | --- | --- | --- | --- |
| Coach VIN plate | | | | ☐ |
| OCTP wall panel | | | | ☐ |
| Unity or main controller | | | | ☐ |
| Second controller, if any | | | | ☐ |
| Leveling controller | | | | ☐ |
| Slide controller | | | | ☐ |
| HVAC controller or thermostat | | | | ☐ |
| Generator controller | | | | ☐ |
| Tank monitor | | | | ☐ |
| TPMS or other add-ons | | | | ☐ |

- [ ] OCTP firmware version, from its settings screen: ____________
- [ ] BLE pairing: ☐ Connect button, on the panel or on screen ☐ PIN sticker only ☐ both
- [ ] PIN sticker located. Do not write it here.
- [ ] Owner's manual and warranty guide: Brinkley publishes editions for ranges of serial numbers (owner's
      brief). Edition dates that cover this coach: manual ____________ warranty guide ____________ (the serial
      stays private).
- [ ] Main controller is a pass-through Unity board? ☐ yes ☐ no ☐ unsure. Marking, for example X4: ____________
      (owner's brief: pass-through Unity X4. Unverified until seen.)
- [ ] Its CAN ports: how many ______, pins in each ______ (owner's brief: 2-pin. Unverified until seen.) Photo ☐.
      Do not unplug them.
- [ ] Lippert TSB 068-001-2024, "Corrective Action to Fix X4 OneControl Holding Tank Heater Output" (Lippert's
      bulletin list). Done on this coach? ☐ yes ☐ no ☐ unknown. Ask the dealer or Lippert with the VIN; do not
      test the output. The owner's brief ties it to an output labelled `LATCH OUT HC`: label seen? ☐ yes ☐ no.
      Tank heaters are Class C, so this must be known before any write to them is considered.

## 2. OCTP connectors

Pull the panel only if it comes away without force. Do not unplug anything.

- [ ] Photo of the back of the panel, with every connector visible.
- [ ] Is there an unused second (secondary) data port? ☐ yes ☐ no ☐ unsure

| Connector | Label | Pins | Wire colors in pin order | In use? | Goes to |
| --- | --- | --- | --- | --- | --- |
| 1 | | | | | |
| 2 | | | | | |
| 3 | | | | | |

- [ ] Connector maker's marking, to order a matching Y-harness: ____________
- [ ] Which pins are CAN high, CAN low, 12 V and ground? Source (label or Lippert drawing): ____________
      Leave blank if there is no source. **Do not work it out by probing a live connector.**

## 3. Bus resistance, power off

Do this only if section 2 identified the CAN pins from a label or drawing.

**Warm the coach first. The furnace, LP detector and 12 V fridge stop during this.**

Power everything down:

- [ ] Shore cord unplugged
- [ ] Generator off
- [ ] Inverter off at its own switch
- [ ] Solar disconnected at its breaker, **panel side first**, unless the controller's manual says otherwise
- [ ] Battery disconnect off
- [ ] Waited 5 min
- [ ] **CAN pins to ground read 0 V DC. If not, stop.**

| Measurement | Reading |
| --- | --- |
| CAN high to CAN low | ______ ohm |
| CAN high to ground | ______ ohm |
| CAN low to ground | ______ ohm |

| High to low | Meaning |
| --- | --- |
| About 60 | Two terminators, as expected. Our tap must add none |
| About 120 | Only one terminator. Record it, change nothing |
| About 40 or less | Extra terminator or a fault. Record it, change nothing |
| Open, or very high | Wrong pins, or the bus is split. Record it |

- [ ] Power restored in reverse order (battery before solar). OCTP starts normally with no new faults: ____________

## 4. Shore power and Watchdog

- [ ] Service: ☐ 50 A ☐ 30 A  Watchdog: ☐ portable ☐ hardwired
- [ ] Model from the label: ____________

Read the BLE name in a phone scanner app or the Hughes app:

| BLE name starts with | Generation |
| --- | --- |
| `PMD`, `PWS`, `PMS` | ☐ Gen 1, Bluetooth only |
| `WD_V5_` | ☐ Gen 2 |
| `WD_E5_` | ☐ Gen 2 |
| `WD_V6_` | ☐ Gen 2 |
| `WD_E6_` | ☐ Gen 2 |
| `WD_E7_` | ☐ Gen 2 |
| `WD_V7_` | ☐ Gen 2 |
| Something else: ____________ | ☐ Not in the integration's list |

- [ ] EPO and neutral protection are on. How checked: ____________
- [ ] Generation confirmed: ☐ Gen 1, as expected ☐ anything else: revisit the decision in M0 section 10 before M4
- [ ] Clock shown in the Hughes app: ____________  Real time: ____________ (a baseline for M0 section 10)

## 5. Power bay

| Item | Maker and model | Serial | Rating | Data ports | Photo |
| --- | --- | --- | --- | --- | --- |
| Solar controller | | | | | ☐ |
| Solar panels, count and watts | | | | | ☐ |
| Inverter or inverter/charger | | | | | ☐ |
| Converter/charger | | | | | ☐ |
| Transfer switch | | | | | ☐ |
| Battery shunt or monitor | | | | | ☐ |
| Batteries, count and type | | | | | ☐ |
| BMS, if separate | | | | | ☐ |
| Low-temperature charge protection | | | | | ☐ |

- [ ] Solar controller is ☐ Victron ☐ Rich Solar ☐ other: ____________
- [ ] Victron GX fitted? ☐ yes ☐ no  Model: ____________  Firmware: ____________
      - VRM portal ID, kept privately: ☐ recorded
      - Local MQTT: ☐ on ☐ off. **Leave it as you found it.** M4 decides.
- [ ] Battery readings now. Each display: ____________  Meter at the terminals: ______ V

## 6. Generator

- [ ] ☐ None ☐ prep only ☐ installed. Maker and model: ____________  Fuel: ____________
- [ ] Hours: ______  Start control: ☐ OCTP ☐ own panel ☐ both
- [ ] Is there an auto-start function? ☐ yes ☐ no ☐ unknown. **If yes, is it off?** ____________
- [ ] A possible "running" signal, from its manual only: ____________

## 7. Wi-Fi bridge check

- [ ] Scan from a phone. Is there a network called `MyRV_` plus a serial? ☐ yes ☐ no. Name, kept privately: ☐
- Do not join it. This only decides whether the TCP 6969 option exists.

## 8. Mounting and RF

- [ ] Pi location: ____________  Distance to OCTP: ______  to Watchdog: ______
- [ ] 12 V source: ____________  Room for the converter's 5 A fuse right next to it? ☐ yes ☐ no
- [ ] Lowest and highest temperature there: ______ / ______
- [ ] Metal between the Pi and either BLE device? ____________
- [ ] Ethernet possible? ☐ yes ☐ no

| BLE device | RSSI at the Pi's spot | RSSI at 1 m |
| --- | --- | --- |
| OneControl gateway | ______ dBm | ______ dBm |
| Watchdog | ______ dBm | ______ dBm |

## 9. BLE soak baseline

Finish the [M0 checklist](M0_safety_checklist.md) first. **All write entities stay disabled.** Run at least 24 h with phones' OneControl
app closed. This is the number that IDS-CAN has to beat. The Watchdog is not in Home Assistant until M4 (M0
section 10), so leave its column blank; the Hughes app can be used meanwhile. Both together are measured at M4,
in M0 section 10e.

Start: ____________  End: ____________

| Measure | OneControl | Watchdog |
| --- | --- | --- |
| Hours run | | |
| Disconnects | | |
| Longest gap in data | | |
| Total time unavailable | | |
| Percent available | | |
| Typical time to reconnect | | |
| Needed a restart by hand? How many times | | |
| Did "unavailable" ever show as 0? | ☐ no ☐ yes | ☐ no ☐ yes |

- [ ] Compare 3 readings with the factory displays:

| Reading | Home Assistant | Factory display | Match |
| --- | --- | --- | --- |
| | | | ☐ |
| | | | ☐ |
| | | | ☐ |

- [ ] Bluetooth recovers through the D-Bus filter. Once, during the soak, run
      `sudo systemctl restart camp-tender-dbus-proxy` and time how long the integration takes to come back: ______.
      If it does not, restart Home Assistant and write it down: ____________
- [ ] The gateway's view, if it runs. Break the OneControl link once, by moving the Pi out of range. Its tank readings turn
      unavailable after ______ s (up to about 37 s is expected), and never show 0.
- [ ] Restart the gateway, then open its web UI in a browser that has never signed in. No reading says "never reported",
      and every tank that the coach has shows a level. Not so: ____________
- [ ] With the OneControl link broken, restart Home Assistant. The tanks show as missing sensors or a dead OneControl.
      They do not turn into "never reported", and it never says "All normal". Seen: ____________
- [ ] Look for a frozen value: compare a tank with the panel before and after it really changes. Did Home Assistant
      follow? ☐ yes ☐ no. Time taken: ______
- [ ] OCTP worked normally all through the soak. Notes: ____________
- [ ] Entity audit still clean at the end: ☐ `scripts/ha_entity_audit.py --only ha_onecontrol`, plus the hand review in M0 section 6 (its "NOT CHECKED" list, and YAML entities without a `unique_id`)

## 10. Entity IDs

Copy them from Home Assistant. These fill the `TODO(M2)` items. Do not type them from memory.

| What | Entity ID | Sample value | Enabled |
| --- | --- | --- | --- |
| Fresh tank | | | ☐ |
| Grey tank 1 | | | ☐ |
| Grey tank 2 | | | ☐ |
| Black tank | | | ☐ |
| Fuel tank | | | ☐ |
| System voltage | | | ☐ |
| In-Motion Lockout (sensor) | | | ☐ |
| Data Healthy | | | ☐ |
| Slides 1, 2, 3 | | | ☐ |
| Awnings: front, garage, patio, slide | | | ☐ |
| Generator state | | | ☐ |
| Leveling state | | | ☐ |
| Lights, 17 of them (state) | | | ☐ |
| Climate zones: bedroom, garage, main (temperature, action) | | | ☐ |
| Water pump, fresh tank heater, holding tanks heater (state) | | | ☐ |

- [ ] The tanks report thirds (the owner, 2026-12-28). What number does Home Assistant show for 1/3, and for 2/3? 1/3: ______ 2/3: ______ The screen takes 33 to 34
      and 66 to 67 for them, and shows anything else in percent.
- The slides report no position (the owner, 2026-12-28). Do not look for one by moving them.

One that has no read-only entity: write "none". Its writable entity stays disabled all the same.

The Watchdog's IDs (shore voltage and current, error code, Neutral Detection) are filled in at M4, in M0 section 10d.
Leave them out here: they do not exist yet.

Write down each **disabled** writable entity too, in the M0 checklist tables.

## 11. Photo list

- [ ] Every label in section 1
- [ ] Back of the OCTP, wide and close
- [ ] Each controller, wide and close, connectors readable
- [ ] Power bay, wide, then each device
- [ ] Fuse and breaker panels, with their labels
- [ ] Watchdog label
- [ ] Proposed Pi location
- [ ] OCTP screens: lights, tanks, climate, faults, about

Remove location data, and cover PINs and serials, before sharing any photo.

## Result

- [ ] Everything is filled in or marked "not found".
- [ ] The converter questions in [M1](M1_bench_qualification.md), A7, are answered, and none with "nothing" or "not known".
- [ ] Problems to solve before M3: ________________________________

Name: ____________  Date: ____________
