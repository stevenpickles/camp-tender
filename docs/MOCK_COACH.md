# The mock coach

Runs the whole system, gateway and Home Assistant included, with nothing connected. Use it to work on dashboards and
the UI, and to see what each fault looks like.

**It proves nothing about the coach.** Every value, address and ID in it is made up. It closes no item in the M0, M1, M2
or M3 checklists.

## What is mocked, and where

| Equipment | Connects through | Where the mock starts | What it therefore does not test |
| --- | --- | --- | --- |
| OneControl on the CAN bus | IDS-CAN | Announcements on a virtual bus. Tanks, slides, awnings, leveling and generator use documented types; the lights use a made-up one. The lights also obey a relay command | Status frames, which the gateway does not decode yet, and everything electrical |
| Victron GX: battery, solar, inverter | MQTT | A pretend GX that answers the keepalive | The real broker's timing, and whether this coach has a GX |
| OneControl over Bluetooth | Home Assistant integration | The entities, under the `todo_m2_` IDs that the real configuration uses | Bluetooth and the integration itself |
| Hughes Power Watchdog | Home Assistant integration | The same | The same |

The equipment and its names are those in the owner's OneControl app (2026-12-27). Everything else about it, such as
addresses and entity IDs, is not known until M2, nor is what else the coach has. Tire pressure sensors and anything else found then can be
added to `mock_coach/ha.py`.

## Why it cannot touch the real bus

- It is a separate Compose project, with its own broker, network and data in `data/mock/`.
- The virtual bus is made inside a private network namespace. The host's `can0` does not exist there. (Checked on the
  bench Pi, 2026-12-26.)
- Before sending, the mock asks the kernel what the interface is, and refuses anything but `vcan`.
- The mock's gateway may send, but only on a `vcan` interface. It checks that itself, and the gateway's own code does too.
- The real gateway knows nothing about the mock and still cannot send at all.
- It publishes on `127.0.0.1` only. A separate file can open its screen, and nothing else, to the local network
  ([below](#open-it-on-a-phone-or-tablet)). It can run beside the real stack.

## Start it

On the Pi, from the repository folder:

```
mkdir -p data/mock/homeassistant
sudo install -d -o 10001 -g 10001 -m 700 data/mock/gateway
openssl rand -hex 32 > data/mock/api_token && chmod 644 data/mock/api_token
sudo modprobe vcan
docker compose -f mock_coach/docker-compose.yml up -d --build
python3 mock_coach/setup_ha.py
```

`setup_ha.py` waits for Home Assistant, then creates the user `mock` and connects it to the mock broker. It is needed
once, and running it again does no harm. **It is for the mock only.** The real Home Assistant is set up by hand, following the
[M0 checklist](M0_safety_checklist.md).

To see it from another computer, open a tunnel there and leave it running:

```
ssh -L 18123:127.0.0.1:18123 -L 18099:127.0.0.1:18099 <user>@<pi>
```

Then open <http://localhost:18123> and choose **Camp Tender** in the sidebar. The password is in
`data/mock/ha_password` on the Pi. The gateway's API is on port 18099, with the token in `data/mock/api_token`.

A day passes in 24 minutes. For real time, start it with `MOCK_SPEED=1`. Restarting the `coach` service resets the
battery and tanks, and the energy meter jumps: forward, or back if you chose a slower speed.

## Open the Watch list

With the tunnel above running, open <http://localhost:18099>. It asks for the token in `data/mock/api_token`. Every page
from the mock says "Mock data" at the top.

## Open it on a phone or tablet

This works over the local network, without the internet. On the Pi, in the repository's folder, make the certificates
once. The name is the Pi's own, `<hostname>.local`. Run it as the first user (ID 1000, see `id -u`) and without `sudo`,
because the proxy reads the file as that user:

```
scripts/local_https.sh data/mock/https
```

Then open the screen. Without `MOCK_HTTPS_BIND`, only the Pi itself can reach it. `0.0.0.0` opens it on every IPv4
network the Pi is on: Ethernet, Wi-Fi, a VPN such as Tailscale, and any it joins later. Do not count on a firewall such as
`ufw` to narrow that, because Docker's published ports can bypass it. Everyone there can load the sign-in page, but needs a
code or the token to go further. One address in its place is narrower, but after a power cut Docker may start before the
Pi has that address, and the proxy may then stay down.

```
MOCK_HTTPS_BIND=0.0.0.0 docker compose -f mock_coach/docker-compose.https.yml up -d
```

Each device must trust the Pi's certificate authority once. Copy `data/mock/https/ca.crt`, never the `.pem` files, by a way you
trust: AirDrop, a cable, or a file share of your own. Do not download it over plain HTTP, where it could be swapped.

- **iPhone or iPad:** open the file, then install it under Settings, General, VPN & Device Management. Then turn it on
  under Settings, General, About, Certificate Trust Settings. Both steps are needed.
- **Android:** Settings, search for "CA certificate", and install the file. Chrome then accepts it. Not tried yet.

Show a QR code for the first device, and scan it with its camera:

```
docker compose -f mock_coach/docker-compose.yml exec gateway camp-tenderctl pair https://<hostname>.local:8443
```

The certificate lasts 800 days. To renew it, run the script again, then restart the proxy. Devices need nothing.

```
docker compose -f mock_coach/docker-compose.https.yml restart
```

To close it again, use `down` in place of `restart`. Start the mock first and stop it last, because the proxy uses its
network.

More devices can be added from the phone itself, under **Devices** at the bottom. A device can be removed there too.

A phone's browser may forget its token. Safari is known to clear a site's data if it is not visited for some time, and a
page saved to the Home Screen may keep its own. If it asks for the token again, scan a new code and remove the old entry.

## Switch a light

Use the buttons on the Watch list, under "Lights". They only switch on and off: dimming is not built yet.

The mock's gateway (`mock_coach/gateway.py`) is the real code with three additions: it knows the pretend lights' type,
its allowlist names the lights, and it has an encoder. Every check in between is the real one. A command goes to the
pretend light over the virtual bus. The new state comes back the way it would on the coach, through Home Assistant,
which took about 2 s on the bench Pi (2026-12-26).

A light that you switch stays so until the next dusk or dawn. Slides, awnings, leveling and the generator are not on the
list, so the gateway refuses them, here too.

**This is not a step towards switching the real lights.** Real devices want a login exchange first (upstream), and the
frame, the types and the addresses here are not from this coach. That work is M3 and M5.

## Break something

```
docker compose -f mock_coach/docker-compose.yml exec coach python -m mock_coach scenario shore-lost
```

Without a name it prints the current one. `normal` puts everything right.

| Scenario | What happens | What you should see |
| --- | --- | --- |
| `shore-lost` | Shore power fails | The Watchdog, which it powers, is unavailable. The battery discharges |
| `watchdog-gone` | Its Bluetooth link drops | Shore values unavailable, and the stale warning |
| `watchdog-frozen` | It stays "online" but repeats its last values, as the real integration does | The old value stays, **and the stale warning appears** within about 15 s |
| `onecontrol-gone` | Both ways to OneControl fail at once: the Bluetooth link and the CAN nodes. On the coach they can fail separately | Coach values unavailable, and the stale warning |
| `tank-sensor-failed` | The fresh tank reports nothing | Unknown, never 0 |
| `gx-battery-invalid` | The GX reports the battery as invalid | Battery values unavailable, never 0. Solar carries on |
| `gx-silent` | The GX stops answering | After 60 to 90 s, every GX value is unavailable |
| `can-silent` | No node announces itself | The gateway drops its 10 nodes (`inventory_epoch` changes) |
| `can-address-swap` | A motor announces itself at a light's address | `inventory_epoch` changes, and a command to that light is refused as ambiguous |
| `light-stuck` | The lights ignore commands | The command is sent, and the light's state does not change |

The gateway gets the Bluetooth readings too, passed on by Home Assistant, so its API shows the same faults.

The two `can-` scenarios are visible only in that API: it does not publish CAN data until M3 confirms the frames.

After updating the mock, stop it and delete `data/mock/homeassistant` before starting it again: Home Assistant keeps the
entity IDs it first gave.

## Stop it

```
docker compose -f mock_coach/docker-compose.yml down
```

Until then it also comes back by itself after a reboot, beside the real stack. Delete `data/mock` as well to start from
nothing next time, with `sudo`: Home Assistant's files in it belong to root.
