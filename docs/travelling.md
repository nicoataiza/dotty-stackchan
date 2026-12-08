<!-- AI-drafted (Claude Sonnet 5.5); human review pending. -->
# Travelling with Jenny and the Pi

> **AI-drafted** (Claude Sonnet 5.5); human review pending. See [AI_TRANSPARENCY.md](./AI_TRANSPARENCY.md).

Goal: the Pi (voice server and dashboard) and the robot work at any venue with no per-venue robot config. The robot finds the Pi by the mDNS name `stackchan-pi.local`; the phone reaches the dashboard over Tailscale at `https://<tailnet-name>.ts.net`.

## Evidence (2026-12-08, home router 2.4 GHz switched off, phone hotspot on)

| Check | Result |
|---|---|
| Pi on the hotspot | hotspot profile active, 172.20.10.x, signal 82 %, channel 6. Tailscale still reached it, and the dashboard opened on the phone. |
| Robot on the hotspot | Her boot log: `Scanning saved channel 3` (home), then `Scanning all channels`, `Found AP: <hotspot>, RSSI -40, Channel 6`, `Got IP 172.20.10.x`. |
| Robot finds the Pi by name | `EspTcp: Resolved stackchan-pi.local -> 172.20.10.x`, then her OTA check-in answered by the Pi (17:41:43). No robot config changed. |
| Voice | "Hey Jenny", then "The weather like in Adelaide?", recognised in 0.15 s and answered. |
| Camera | 4.5-4.6 fps steady for its whole run (59 frames), ended only when closed. On the home WiFi the same robot managed 2.5-2.7 fps and cut off after 7-14 s. |

Deviations from the planned test: the router was not unplugged. Its 5 GHz network stayed up, so the Pi was moved by hand
(`sudo nmcli connection up <hotspot>`), because NetworkManager does not leave a working network for a lower-priority one.
Only the robot's move was automatic.

Return leg (17:47, home 2.4 GHz back on, hotspot switched off): both devices noticed at 17:47:18 and rejoined home on
their own, with no commands: the Pi at 17:47:36 (home 5 GHz), the robot at 17:47:40 (full scan, home 2.4 GHz,
-64 dBm). After a restart she checked in with the Pi at 17:48:45. On the home 2.4 GHz network (channel 2) pings to
her took 134-324 ms, against 22-100 ms on the hotspot.

Two things learned:
- **The robot sticks to her last network.** At boot she first scans only the channel she last used, and joins her old
  network if it is there; she does a full scan only when it is gone. At a venue that is what you want. At home she ignores
  the hotspot until the home 2.4 GHz network is off or out of range.
- **Home 2.4 GHz on channel 3 caused the camera cut-offs and missed speech.** The robot's own log said "a frame could not
  be sent within 2 s" at -60 to -73 dBm. Channel 3 overlaps both 1 and 6; use 1, 6 or 11 at 20 MHz width.

## 1. One-time setup (at home)

| Step | Command / action |
|---|---|
| Name the Pi (not `raspberrypi`: avahi renames that to `raspberrypi-2.local` on a collision) | `sudo hostnamectl set-hostname stackchan-pi`. Avahi then advertises `stackchan-pi.local`. `deploy/pi/render_config.py --init-env` defaults `PI_IP` to `<hostname>.local` (the detected IPv4 if the hostname is not a valid DNS label), so the server hands the robot `ws://stackchan-pi.local:8000/xiaozhi/v1/`. The camera stream goes to the OTA host on :8443 (pinned certificate, unaffected by the name). |
| Store the name in the robot (USB, once) | `deploy/robot/set_ota_url.py` with `http://stackchan-pi.local:8003/xiaozhi/ota/`: inspect and back up, then `--plan URL`, then `--write URL --confirm-backup ~/stackchan-robot-backup/<timestamp>/full-flash.bin`. Details: [standalone-pi.md](./standalone-pi.md). An IP still works but ties her to one network. |
| Let the dashboard add Pi WiFi | `sudo install -m 644 deploy/pi/wifi-polkit.rules /etc/polkit-1/rules.d/50-stackchan-wifi.rules` (once; `install.sh` creates the `stackchan-pi-wifi` user unit that runs `wifi-helper.sh`) |
| Flash the firmware that adds WiFi and caches `.local` | `jenny-wifi-run2`, no erase, her WiFi is kept: [nous-girl-firmware.md](./nous-girl-firmware.md) 17g (`flash_firmware.py --plan`, then `--update --backup-now`, rollback `--restore`) |
| Save your phone hotspot as the anchor | Dashboard > Robot > **Add WiFi** (`/ui/pi/wifi`): hotspot name and password, tick the hotspot box. The Pi saves it at the lowest autoconnect priority (-10), used only when no other saved network is in range. The same submit saves it on the robot as an ordinary saved network (the box only changes the Pi's priority; the robot joins whichever saved network it finds). |

Without the new firmware the `.local` name still resolves, but camera streams break off after 7-14 s (no address cache); see 17f.

## 2. At a venue

| Situation | Do this |
|---|---|
| **Best: phone hotspot** | Turn it on. Both devices already know it: zero input. |
| Venue WiFi you can reach beforehand | Before leaving, while the Pi and the robot are on a network they share, open **Add WiFi**, enter the venue's name and password, submit. Both save it. |

Add WiFi results, one row per device:

| Row | Meaning |
|---|---|
| `saved` | Stored; it will be used when in range. |
| `refused:<code>` | `current_network` (it is the network that device is on now), `list_full` (robot keeps 10), `invalid_ssid`, `invalid_password`. |
| `not_connected` | The robot is not in a conversation. The card wakes her through the camera wake path and retries once; if still not connected, say "Hey Jenny" and submit again. |
| `not_supported` | Firmware without `wifi-add.patch`. |
| `timeout` / `unreachable` | No answer: check the robot and the Pi are on the same network. |

Constraints: the robot is **2.4 GHz only** (on an iPhone turn on "Maximise Compatibility"). Add WiFi never overwrites the network a device is currently on.

**The network name must match exactly**, byte for byte. An iPhone's hotspot is named after the phone, and the default name uses a curly apostrophe (`Name’s iPhone`) that a computer keyboard cannot type: a name typed as `Name's iPhone` saves fine and then never matches. Easiest fix: rename the phone without an apostrophe (Settings > General > About > Name, e.g. `Name-iPhone`), toggle the hotspot off and on, and save that name. Each device also refuses only *its own* current network: the Pi on a dual-band router may be on the 5 GHz name while the robot uses the 2.4 GHz one.

## 3. Four ways to change the Pi's WiFi

1. **Dashboard form** (Add WiFi, above).
2. **SSH, then `nmcli`:** `ssh <PI_USER>@stackchan-pi.local` (or the Pi's tailnet name), then `nmcli device wifi connect "<ssid>" password "<password>"`.
3. **Hotspot anchor:** switch the phone hotspot on; the Pi joins it when nothing else saved is in range.
4. **Ethernet, or keyboard and monitor:** plug in, then use `nmcli` or `nmtui` at the console.

## 4. Recovery when nothing connects

1. Turn on the phone hotspot with the saved name and password (2.4 GHz).
2. Robot: if she cannot join any saved network, her own setup hotspot `Xiaozhi-XXXX` appears; join it and open `http://192.168.4.1` (the factory portal, see [SETUP.md](./SETUP.md)).
3. Pi: ethernet or keyboard and monitor (section 3), then `nmcli connection show` and fix the profile.

## 5. Networks that will not work

| Network | Why | Do |
|---|---|---|
| Multicast blocked | `.local` does not resolve | Phone hotspot |
| Captive portal (hotel, airport login page) | The devices cannot sign in | Phone hotspot |
| Client isolation | Devices cannot see each other | Phone hotspot |

## 6. Name collisions

Two Pis both called `stackchan-pi` on one network: avahi renames one to `stackchan-pi-2.local`, and the robot may talk to the wrong one. Check: `avahi-resolve -4 -n stackchan-pi.local`. Give each its own name: `sudo hostnamectl set-hostname <new-name>`, then store the new name in the robot (section 1).
