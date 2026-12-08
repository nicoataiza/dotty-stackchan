<!-- AI-drafted (Claude Sonnet 5.5); human review pending. -->

# Standalone Pi deployment (Hermes brain + xiaozhi voice server on one Raspberry Pi 5)

Everything runs on one Pi 5 (4 GB): Dotty's patched xiaozhi server (SenseVoice int8 ASR, Silero VAD, Piper TTS with
clause-level first chunk) in Docker, and the Hermes `stackchan` profile as a systemd **user** service. No `dotty-pi`, no GPU host,
no `dotty-behaviour`, no `bridge.py`.

```
robot --ws://PI:8000/xiaozhi/v1/--> xiaozhi (docker, host network)
         OTA  http://PI:8003/xiaozhi/ota/        |  ASR SenseVoice int8 (2 threads) -> OpenAICompat
         admin http://PI:8003/xiaozhi/admin/*    |  -> http://127.0.0.1:8650/v1  (Hermes `stackchan`, systemd user service)
                                                 |  <- Piper (first chunk at the first clause with >= 3 words)
```

## Files

| Path | Purpose |
|---|---|
| `deploy/pi/compose.yml`, `Dockerfile` | arm64 image: Dotty's pinned xiaozhi digest + piper-tts, scipy, numpy, mido, sherpa-onnx, patches, fluidsynth. Host network, `restart: unless-stopped`, healthcheck on the OTA GET. |
| `deploy/pi/config.template.yaml`, `render_config.py` | Renders `deploy/pi/data/.config.yaml` (mode 600, gitignored): SenseVoiceOnnx, SileroVAD, LocalPiper, OpenAICompat -> Hermes. |
| `deploy/pi/.env.example` | `DOTTY_ADMIN_TOKEN`, `DOTTY_APPS_SECRET` (generated; the robot's timer-menu keys derive from it), `PI_IP`, `TZ`, `TZ_OFFSET` (hours from UTC, fractions allowed such as `10.5`; leave unset to follow the Pi's local timezone, DST included, at each render), `MODELS_DIR`, `DOTTY_KID_MODE`. `install.sh` creates `.env` (mode 600) with a generated token. |
| `deploy/pi/install.sh` | Idempotent installer (render config, install the gateway service through `hermes -p stackchan gateway install` only if it is missing, `docker compose up -d --build`, verify). It never overwrites or restarts an installed gateway service. |
| `deploy/pi/verify.py` | Health (Hermes `/health`, OTA GET, container health), admin-auth probe (401/401/not-401), RAM/swap sampling, thermal. |
| `deploy/pi/capture_tools.py` | Writes the device's own MCP `tools/list` reply to `docs/stock-firmware-tools.json`. |
| `deploy/pi/fake_device.py` | Fake robot: runs a turn through the real server without hardware. |
| `deploy/pi/bench_openai_compat.py` | Benchmark through the real provider and chunker (report in `docs/pi-bench/`). |

## Install (on the Pi)

Prerequisites: Docker + compose v2, `python3-yaml`, the Hermes `stackchan` profile (`hermes-profile/install.sh`), models in
`MODELS_DIR` (install.sh defaults it to `~/stackchan-models`; edit `deploy/pi/.env` if yours differs) (`sv/model.int8.onnx`, `sv/tokens.txt`, `piper/en_GB-cori-medium.onnx` and `.onnx.json`).

```bash
rsync -a --exclude .git ./ <PI_USER>@<PI_HOST>:stackchan-repo/        # from the workstation
ssh <PI_USER>@<PI_HOST>
# a hand-started gateway must be stopped first (install.sh refuses if port 8650 is held and no service is installed):
kill $(pgrep -f "[p] stackchan gateway run") 2>/dev/null
bash ~/stackchan-repo/deploy/pi/install.sh
sudo loginctl enable-linger "$USER"          # OWNER STEP: needs sudo; lets the user unit start at boot
```

First build pulls nothing new (the base image is pinned by digest) and takes about 6 minutes on the Pi.
Image cost over the base image (3.21 GB on disk): +460 MB, of which the fluidsynth + GM soundfont layer is 167 MB and the
Python layer 98 MB. `docker compose build --build-arg WITH_FLUIDSYNTH=0` drops the 167 MB, but `play_song` then cannot render MIDI.

## Security

- **Admin token.** Every `/xiaozhi/admin/*` request needs `X-Admin-Token: $DOTTY_ADMIN_TOKEN` (401 otherwise). Compose refuses to
  start without a token (`${DOTTY_ADMIN_TOKEN:?...}`), `render_config.py` rejects tokens shorter than 24 characters or containing
  whitespace, and the deploy sets `DOTTY_ADMIN_AUTH_REQUIRED=1` so the patched server answers 503 (never open) on an empty or
  whitespace-only token. Behaviour change in the shared patch (`http_server.py`): a whitespace-only `DOTTY_ADMIN_TOKEN` now returns
  503 on admin routes on every deploy, where it used to leave them open. The other Dotty deploys are unaffected unless they set
  that blank value: unset or exactly empty (what `docker-compose.yml.template` passes when no token is provisioned) is still the
  documented permissive mode unless `DOTTY_ADMIN_AUTH_REQUIRED` is set. The token lives only in `deploy/pi/.env` (600).
- **LAN exposure.** Ports 8000 (WebSocket) and 8003 (OTA + admin) bind `0.0.0.0` because the robot must reach them. Anyone on the LAN
  can open the WebSocket or hit OTA; only the admin routes are token-gated. Keep the Pi off untrusted networks, or firewall
  8000/8003 to the robot's address.
- The Hermes API key reaches the container only through the rendered config (600), not the image or compose file. Hermes
  itself binds 127.0.0.1 only. The docker socket is **not** mounted (Dotty's `PiVoiceLLM` path needs it; this deploy does not).
- Kid Mode defaults to **off** here (`DOTTY_KID_MODE=false`): the Kid Mode output filter buffers the whole reply before any audio
  starts, which defeats clause-level first audio. Phase 5 adds a switchable filter.

## Verify

```bash
python3 ~/stackchan-repo/deploy/pi/verify.py                       # health + admin auth
python3 ~/stackchan-repo/deploy/pi/verify.py --idle-seconds 600    # + 10 min RAM/swap sampling (DW-2.6)
docker exec -i xiaozhi-esp32-server python - --text "Tell me a fun fact." < ~/stackchan-repo/deploy/pi/fake_device.py
tail -f ~/.hermes/profiles/stackchan/logs/gateway.log               # the turn appears as "inbound message ... response ready"
```

Measured on the Pi on 2026-12-04 (see `docs/pi-bench/2026-12-04-openaicompat.md` for latency):

- Health: Hermes `/health` 200, OTA GET 200, container `healthy`, admin routes 401 with no token and with a wrong token, 200 with the right one.
- RAM idle, voice server + Hermes: about 1.5 GB used before a first session, 1.7 GB with a Piper session warm (limit 3 GB). Idle-window
  figures and swap: see "Idle soak" below.
- Fake-device turn: first audio frame 1.3-1.9 s after the text arrives (warm), Hermes logged each turn.

## Idle soak (DW-2.6)

After the reboot, `verify.py --idle-seconds 600` PASSED: 21 samples over 10 minutes, peak RAM used 1,659 MB (limit 3 GB), swap 0.
A separate check after 12 minutes idle measured 1.46 GB used and swap 0. (An earlier soak taken before the reboot showed 356 MB of
swap, left over from the 40-turn benchmark; the reboot cleared it.)

## Pointing the stock robot (firmware V1.6.2) at the Pi: NVS-only write over USB

The robot runs stock **V1.6.2** and is not flashed. Source check (m5stack/StackChan commit `0808a47` = "update to v1.6.2";
`firmware/repos.json:20` pins xiaozhi-esp32 `v2.5.2`):

- The OTA address is read at boot from NVS namespace `wifi`, key `ota_url` (string), else the compiled default
  `https://api.tenclass.net/xiaozhi/ota/`: `xiaozhi-esp32@v2.5.2 main/ota.cc:56-62` (`Settings settings("wifi", false);
  settings.GetString("ota_url"); if empty -> CONFIG_OTA_URL`), default at `firmware/main/Kconfig.projbuild:16-18`, and the
  StackChan connectivity probe reads the same key at `firmware/main/hal/utils/network_diagnostics/network_diagnostics.cpp:341-343`.
- The OTA reply carries the WebSocket URL, so this one key moves the whole voice loop.
- Nothing at boot writes or erases it: no StackChan source writes `ota_url` (code search finds only the two reads above); the
  only writer is the esp-wifi-connect SoftAP portal save handler, and V1.6.2 never starts that portal
  (`firmware/main/hal/board/stackchan.cc:695-699`: `StartWifiConfigMode()` -> BLE app setup, whose protocol handles only
  `setWifi`, `getWifiStatus`, `handshake`: `firmware/main/hal/hal_ble.cpp:468-472`). `Settings::EraseAll` has no caller found.
- NVS partition: `nvs` at `0x9000`, size `0x4000` (`firmware/partitions.csv`, 16 MB flash). The tool reads the real table from the
  device and refuses anything that differs in kind (encrypted, several NVS partitions, `nvs_keys`).

`deploy/robot/set_ota_url.py` rewrites **only** that partition: every existing entry (Wi-Fi networks, settings, blobs) is kept and
`wifi.ota_url` is added or replaced. It runs on the workstation, with no system installs.

Prerequisites: the Pi deploy is running (`verify.py` passes), the Pi has a DHCP reservation, and the robot is connected by
USB-C (it appears as `/dev/ttyACM*`; if you are not in the `uucp` group, run with `sudo -E` or fix the udev rule).
The Pi is named `stackchan-pi`, so it answers to `stackchan-pi.local` on any network that passes mDNS (an IP address still works, but then the robot only finds the Pi on that one network; see [travelling.md](./travelling.md)). All commands run from the repo root on the workstation.

```bash
TOOL="uv run --with esptool --with esp-idf-nvs-partition-gen deploy/robot/set_ota_url.py"

# 1. Read-only: checks chip + that flash/NVS encryption are off, FULL flash backup, shows the current ota_url.
$TOOL                       # backup lands in ~/stackchan-robot-backup/<timestamp>/ (directory 700, files 600)

# 2. Record the original server: the last line printed says "wifi.ota_url: unset -> firmware default ..." or the stored URL.
#    Write it down (or keep nvs.json from the backup; it also holds Wi-Fi passwords, so keep it private).

# 3. Dry run: shows which keys change (values hidden except ota_url).
$TOOL --plan http://stackchan-pi.local:8003/xiaozhi/ota/

# 4. Write (only the NVS partition; refuses unless the backup's sha256 verifies; reads back byte-for-byte; resets the robot).
$TOOL --write http://stackchan-pi.local:8003/xiaozhi/ota/ --confirm-backup ~/stackchan-robot-backup/<timestamp>/full-flash.bin
```

Then on the Pi: `docker logs -f xiaozhi-esp32-server` (expect the robot's OTA POST, then a WebSocket connect), speak to the robot, and
confirm the turn in `~/.hermes/profiles/stackchan/logs/gateway.log` (DW-2.2). Capture the tools (DW-2.3), while the robot is
connected or soon after:
`python3 ~/stackchan-repo/deploy/pi/capture_tools.py --out ~/stackchan-repo/docs/stock-firmware-tools.json --probe ~/stackchan-repo/deploy/pi/.env`
then copy the file back into the repo's `docs/`.

Safety properties (all enforced in code and tests): the only flash write is `write-flash <nvs offset> <image>` with exactly the
partition's size; the default and `--plan` modes never write; passwords are never printed; a bad URL, a missing or
mismatched backup, a different partition table, encryption, or a failed read-back all abort.

**Rollback (any one of):**

- `$TOOL --restore ~/stackchan-robot-backup/<timestamp>` writes the saved NVS partition back (verified by sha256 and read-back).
- Full restore of the whole flash (only if something else went wrong): `uv run --with esptool esptool --port /dev/ttyACM0 write-flash 0x0 ~/stackchan-robot-backup/<timestamp>/full-flash.bin`.
- On the Pi side, `cd deploy/pi && docker compose down` plus `hermes -p stackchan gateway uninstall` removes the deploy.

If the robot cannot reach the Pi it keeps trying the new URL; `--restore` returns it to the original server. If several serial ports are present, pass `--port /dev/ttyACMn`.

## Dashboard (Phase 6): `https://<pi>.<tailnet>.ts.net/ui` (Tailscale only)

Dotty's FastAPI + HTMX dashboard, run as the `dashboard` compose service in a Pi profile (`DOTTY_DASHBOARD_PROFILE=pi`). It
shows the Kid Mode switch, robot controls (say, songs, head, LED, take a photo), the last photo, the **Camera tab** with a head pad (Jenny firmware),
the **Hermes memory manager**,
a Pi health card, recent voice turns, the tool inventory, and the avatar. Dotty's perception, security, smart-mode, story, dance
and mood cards are not shown (no `dotty-behaviour` on the Pi), and `/admin/*`, `/api/voice/*` and `/metrics` are not served.

**Login is required.** The container refuses to start unless `DASHBOARD_USER` and `DASHBOARD_PASS` are set (password at least 12
characters, no placeholder words). The service is in the compose profile `dashboard`, so `docker compose up -d` never starts it
without them. After 10 wrong attempts in 5 minutes a client address gets HTTP 429.

**Reached only over Tailscale HTTPS** (owner's decision 2026-12-07). The dashboard listens on the Pi's loopback
(`DOTTY_BRIDGE_HOST=127.0.0.1`), so the LAN cannot reach it, and the password and the camera video never cross the Wi-Fi in
plain text. `tailscale serve` puts it on `https://<pi>.<tailnet>.ts.net/` with a real certificate, encrypted end to end
by Tailscale. Every phone or laptop that opens it must run Tailscale and be in your tailnet. One-time owner steps on the Pi:

1. HTTPS certificates must be on for the tailnet (Tailscale admin console > DNS > HTTPS Certificates; MagicDNS too).
   Check with `tailscale status --json | grep -A2 CertDomains`.
2. `sudo tailscale set --operator=$USER` (once; afterwards `tailscale serve` needs no sudo), then
   `tailscale serve --bg --https=443 http://127.0.0.1:8081`. The setting survives reboots. Check it with `tailscale serve status`.
3. Open `https://<pi>.<tailnet>.ts.net/ui` (the name is in `tailscale status --json`, `Self.DNSName`).

To go back to LAN access (plain HTTP), set `DASHBOARD_BIND=0.0.0.0` and `DASHBOARD_HTTPS=0` in `deploy/pi/.env` and recreate the
dashboard. Use a password you use nowhere else then.

Owner steps:

1. Add two lines to `~/stackchan-repo/deploy/pi/.env` (you choose both; do not paste the password anywhere else):
   `DASHBOARD_USER=<name>` and `DASHBOARD_PASS=<12+ characters>`.
2. `cd ~/stackchan-repo/deploy/pi && ./install.sh` (or only `docker compose --profile dashboard up -d --build dashboard`).
3. Open `https://<tailnet-name>.ts.net/ui` (see the Tailscale steps above) and sign in. With the LAN fallback (`DASHBOARD_BIND=0.0.0.0`) it is `http://stackchan-pi.local:8081/ui`.
4. Optional avatar: `./install-avatar.sh /path/to/picture.gif` (copied to the gitignored `data/avatar/`; never commit it). Without
   one the page shows Dotty's icon.

| Piece | How |
|---|---|
| Memory manager | Edits `MEMORY.md`, `USER.md`, `PEOPLE.md` in Hermes's `§` format under `flock`, atomic replace, mode 600. Every write carries the content hash it was loaded with; a changed file is refused ("changed since you loaded it") and the card reloads. **Compress** backs the file up, asks Hermes through its API to merge duplicates, and shows a diff (the file is never overwritten from the backup afterwards, because a fact saved by voice or by Hermes while it worked would be lost; if the result grew it says so and **Restore** undoes it). An entry that Hermes's own strict threat scan would flag (`scan_for_threats`, copied into `bridge/hermes_threat_patterns.py`) is refused on edit, because Hermes would show it as `[BLOCKED]` and never use it; **Restore** returns the backup byte for byte. The last 20 backups are kept in `deploy/pi/data/memory-backups` (700/600). PEOPLE is not compressible. The container runs as uid 1000 so Hermes can still read what it writes. |
| Photo sink | xiaozhi keeps the robot's latest photo in memory (never on disk) and serves `GET /mcp/vision/latest[?since=]` on loopback only: 204 until a newer photo exists, then the image. `hermes-profile/install.sh` puts `DOTTY_VISION_LATEST_URL` in the profile `.env` for Hermes's robot tool. A xiaozhi restart forgets the photo. |
| Kid Mode | The dashboard switch writes `deploy/pi/data/state/kid-mode`, mounted into both containers; HermesVoiceLLM's reply filter reads it. On the Pi the switch changes the reply filter and denies the camera; it does not push to the robot. |
| Health card | CPU temperature, fan RPM, RAM and swap are read from `/sys` and `/proc`. Throttle flags come from `pi-health.sh`, a user unit (`stackchan-pi-health`, created by `install.sh`) that writes `vcgencmd get_throttled` to `data/health/throttled` every 10 s; no file or one older than 2 minutes shows `n/a`. |
| Robot health card | `/ui/pi/robot-health` (System tab, next to the Pi health card, refreshed every 10 s): the robot's free internal RAM and its lowest since boot, PSRAM, Wi-Fi signal (strong at -60 dBm or better, medium to -70, weak below), chip temperature, uptime and "last seen N s ago". The robot sends these as one `X-HG-Status` header on its ~5-12 s focus-timer poll (firmware `jenny-status-run1`, [nous-girl-firmware.md](./nous-girl-firmware.md) 17h); xiaozhi keeps the latest report per device in memory (never on disk) and serves it at `GET /xiaozhi/admin/robot-status` (admin token). The card says "offline" with no numbers when the last report is older than 60 s or none arrived yet (a robot on older firmware, or right after a voice-server restart); the battery is not reported. The server needs the updated `robot_apps.py` and `http_server.py`. |
| Add WiFi card | `/ui/pi/wifi` (Robot panel): network name, password and an optional "phone hotspot" box. The dashboard writes `data/wifi/request.json`; `wifi-helper.sh`, run by the user unit `stackchan-pi-wifi` (created by `install.sh`), adds or updates the NetworkManager profile (refuses the network the Pi is on now; the hotspot box saves it at autoconnect priority -10, so it is used only when no other saved network is in range). Needs the polkit rule, installed once by the owner: `sudo install -m 644 deploy/pi/wifi-polkit.rules /etc/polkit-1/rules.d/50-stackchan-wifi.rules` (without it requests answer `nmcli_failed`). The same form then sends `self.wifi.add_network` to the robot (firmware `jenny-wifi-run2`, [nous-girl-firmware.md](./nous-girl-firmware.md) 17g) and shows one row per device. Walkthrough: [travelling.md](./travelling.md). |
| Voice turns | Parsed from the tail of Hermes's `logs/agent.log` (mounted read-only): what was heard, tool count, time. Hermes does not log replies. |
| Active tool chip | Shown while `data/state/active-tool.json` (`{"tool": "...", "ts": <epoch>}`, fresh within 30 s) exists. HermesVoiceLLM writes it when a tool starts and removes it when the reply starts (see the tool-use indicator below). |

`/docs`, `/redoc` and `/openapi.json` are switched off on this profile (they would list every route without a login).

Hardening: uid 1000, read-only root filesystem, all capabilities dropped, `no-new-privileges`, no docker socket, `/tmp` tmpfs.

Photos: voice `take_photo` and the robot tool `robot_what_do_you_see` both follow the sink contract (decision #29: poll until a photo newer than `since` exists, then ask DeepSeek `deepseek-flash` about the image; the image is never stored or logged).

Hermes admin env: `hermes-profile/install.sh` copies `DOTTY_ADMIN_TOKEN` from `deploy/pi/.env` into the profile `.env` (mode 600, a rotated token is updated on the next run) and sets `DOTTY_ADMIN_URL=http://127.0.0.1:8003`. Restart the gateway afterwards (`systemctl --user restart hermes-gateway-stackchan`) so the MCP servers see it.

### Camera tab (Jenny firmware with `camera-stream.patch`, `jenny-stream-run7` or later)

*AI-drafted (Claude Opus 5.5); human review pending.*

Watch the robot's camera from the dashboard: **Camera > Open camera** (its own tab). The Pi wakes her up, the card says "Waking her
up", and the live picture appears in about 5-10 s. **Exit camera** ends it at once. Or say **"Hey Jenny, turn on the camera"**
and **"Hey Jenny, stop the camera"**. It stops by itself after 5 minutes. When the camera ends, she **goes to sleep**: any open
conversation closes (after the line she is saying, if any) and she shows her sleepy face in standby, still listening for
"Hey Jenny".

- **One pipeline for the button, the voice phrase and Hermes's `robot_camera` tool** (`hermes-mcp/robot`, `camera_stream()`):
  - **Start**: a wake request is placed in xiaozhi's stream sink, and, when she is mid-conversation, `self.camera.stream` is sent
    over her connection too.
  - **An idle robot** holds no connection and listens on no port, so the Pi cannot call her. Instead the request rides on the
    reply to the focus-timer poll she already makes about every 5 s (`"cam_req"` id and `"cam_s"` seconds). She starts once per
    request id. A request nobody picked up expires after 30 s, so she never starts late (after a reboot, say).
  - **Stop**: the sink closes her upload (she stops at once, idle or not), and `self.camera.stream {on:false}` goes over her
    connection when she has one.
- **The camera and a conversation never run together.**
  - **Started mid-conversation:** the conversation closes first. By voice she says her line ("Turning on the camera for 5
    minutes..."), then closes; from the dashboard it closes at once. Frames start once she is idle.
  - **"Hey Jenny" (or a tap) while streaming:** the camera stops at once (lights back, no sleepy face) and the
    conversation goes ahead, so "Hey Jenny, stop the camera" still works.
  - **By voice** the tool cannot wait for the first frame (the stream only starts after her reply), so she says
    "Turning on the camera..." without that check. A refusal shows in her log and on the dashboard.
- **Move her head while you watch**: drag the pad under the picture (left/right turns her, up/down tilts her; the knob
  shows where she looks), or focus it and use the arrow keys; **Center** looks ahead. If left and right come out swapped
  for your robot, tick **Swap left/right** (remembered in that browser). Her idle head fidgets pause while the camera runs.
- **How the head moves reach her**: xiaozhi answers her upload at once and keeps that reply open. While she uploads it
  sends her short text lines on it: `H <yaw> <pitch>` for a head move and `S` for stop. She reads them between frames,
  without waiting, so a move takes about one frame (~0.2 s) and needs no second connection. The page sends at most one
  move every 100 ms, and only the newest; xiaozhi coalesces again (at most one every 80 ms).
  Route: `POST /ui/pi/camera/head` (the dashboard login) to `POST /mcp/vision/stream/head` (loopback).
- **A weak or dropped link ends the stream cleanly**: if she cannot send one frame within 2 s, she stops (lights back,
  asleep), and if xiaozhi gets no frame for 4 s, it ends the stream and sends her `S`. The Camera card then says why the
  last stream ended.
- **Performance**: the video downloads only while the Camera tab is shown and the page is visible; the dashboard
  reuses one kept-alive connection to xiaozhi for frames, status and head moves.
- **She pushes, the Pi serves.** The robot opens one upload to xiaozhi (`POST /mcp/vision/stream`) and sends one 320x240
  JPEG per part, about 5 a second. xiaozhi keeps only the newest frame, in memory. The dashboard re-serves it as MJPEG
  (`/ui/pi/camera.mjpeg`) behind its login. The robot never listens on a port.
- **Only the robot, the Pi and your browser see the stream** (owner's decision 2026-12-07). Each hop is protected:
  - **Robot to Pi: TLS on port 8443, with a pinned certificate.** The Pi makes its own certificate once
    (`deploy/pi/stream-tls.sh`, in `deploy/pi/data/stream-tls/`; the key stays there, mode 600). The robot trusts exactly that
    certificate (NVS `hg/stream_ca`), so nobody on the Wi-Fi can read the frames, pose as the Pi, or send her a head move or
    a stop. xiaozhi serves only the upload route on 8443 and refuses the upload on the plain port.
  - **Her credential is a stream key** (NVS `hg/stream_key`, `HMAC-SHA256(DOTTY_APPS_SECRET, "dotty-camera-stream-v1|" + id)`),
    sent only inside TLS. Her apps key and the vision token are not accepted for the stream: both travel in plain HTTP elsewhere.
    The stream key never expires, so the Camera tab works hours after the last conversation or right after a reboot.
  - **On the Pi** the frame routes answer only the Pi itself (loopback; the containers use host networking, so a LAN
    device cannot pose as loopback), and frames are never written to disk or sent to any cloud service.
  - **Pi to browser**: the dashboard only over Tailscale HTTPS (above).
- **One-time robot setup (USB)**: the certificate and the stream key are written to her over the USB cable, never over the
  network. With the robot plugged in:

      uv run --with esptool --with esp-idf-nvs-partition-gen deploy/robot/provision_stream_tls.py --pi nic@raspberrypi.local --backup
      uv run --with esptool --with esp-idf-nvs-partition-gen deploy/robot/provision_stream_tls.py --pi nic@raspberrypi.local
      uv run --with esptool --with esp-idf-nvs-partition-gen deploy/robot/provision_stream_tls.py --pi nic@raspberrypi.local \
          --write --confirm-backup ~/stackchan-robot-backup/<ts>/full-flash.bin

  The second command only shows the plan. Run it again if the Pi makes a new certificate or `DOTTY_APPS_SECRET` changes.
  Without these two entries she refuses the camera (`not_provisioned`).
- **By voice** she says one line ("The camera is on for 5 minutes...") and then ends the conversation, so Hermes is not kept busy;
  she is in standby and still hears "Hey Jenny".
- **Her lights turn red** while the camera streams (she paints them back every few seconds while idle).
- **Refused** in Kid Mode (no wake request is placed, the sink refuses the upload, and turning Kid Mode on ends a running stream
  within a second), when the camera is off in her Settings, unless **Settings > Wake words > Light wake word** is on and active
  (MultiNet leaves too little internal RAM), and when her internal RAM is low. A stream that pushes her internal RAM under 14 KB
  stops itself. When she refuses a wake request, the card says "She didn't start the camera" after about 30 s; the robot's log
  says why (`HgCamStream: refused: ...`).
- Loopback-only routes on xiaozhi for the dashboard and the tool: `POST /mcp/vision/stream/wake {"seconds"}`,
  `GET /mcp/vision/stream/latest?after=<seq>&wait=<s>`, `GET /mcp/vision/stream/status` (`active`, `waking`, `fps`, `ended`, ...), `POST /mcp/vision/stream/head {"yaw","pitch"}`,
  `POST /mcp/vision/stream/stop`.

### Apps tab and the focus timer

The dashboard has four tabs (Robot, Apps, Memory, System): a bar under the thumb on a phone, a row under the header on a desktop. **Apps** holds small apps that the phone and the robot share; the first is a **focus timer**: a big countdown, presets (5, 15, 25, 50 minutes), a custom length (1 to 180), **Stop** and **+5 min**, and a header chip with the time left that follows you across tabs.

Start and stop from either side, interchangeably: "Hey Jenny, start a 25 minute focus timer" / "stop the timer" / "how long is left?" / "add five minutes" go through Hermes' `apps` MCP server (`hermes-mcp/apps`, four `focus_timer_*` tools), the phone buttons through the dashboard. Both change one state file (`deploy/pi/data/state/focus-timer.json`, locked and written atomically), so they cannot disagree and the timer survives restarts. A change made by voice reaches the phone within about a second (the panel polls once a second and the server answers 204 until something changed; the countdown itself ticks in the browser). Details, auth reasoning and limits: `hermes-mcp/apps/README.md`.

**When it ends:** the dashboard process (it must be running: `docker compose --profile dashboard up -d dashboard`) announces it once. The phone shows "Time's up", changes the header chip, and, if the page is open and has been touched, beeps and vibrates (switch it off on the page). **On the robot** (firmware `jenny-timer-run1` or later, see `docs/nous-girl-firmware.md` section 10): while a timer runs a small countdown badge with a progress bar sits over her face, and at zero she shows "Time's up", chimes and pulses her LEDs **even when idle**; a tap dismisses it. She learns of the timer by polling `GET /xiaozhi/apps/focus-timer` on the xiaozhi HTTP port (:8003, the same one as the OTA URL she already has; read-only, needs her `Device-Id` header) about every 5 s, so a start or stop from the phone or by voice shows within about 5 s. From firmware `jenny-timer-run3` she can also start (5, 15, 25, 50 minutes) and stop the timer herself from **Settings > Focus timer**, through an authenticated write (`POST` to the same route with a per-device key the Pi hands her at boot): see "The robot's own timer menu" below and `docs/nous-girl-firmware.md` section 11. Until she is flashed with that firmware none of this appears. The robot says "Your 25 minute focus timer is done." **only if it is in a conversation**: its connection to the Pi opens when you say the wake word and closes after, and there is no server-side way to make an idle robot speak or light up (the admin `say` route answers 503). The phone then says the robot was asleep. A phone with the screen off or the tab in the background does not beep (browsers stop the page); opening it shows the finished timer.

**Robot tab states.** The robot holds a connection to the Pi only during a conversation, so the Robot tab used to say "offline" whenever she was idle. It now tells three states apart. **Talking**: a live connection, so Talk, Head, LED, Songs and Camera work (the Camera tab also works while she is idle). **Idle · online**: no connection, but she polled the voice server (the focus-timer poll above) within the last 60 s; the tab shows "last seen Ns ago" and its controls are disabled with "Wake her (say Hey Jenny) to use these". **Offline**: not seen for 60 s or more, or never since the voice server started (that memory is in the server's RAM only, never written to disk, so right after a restart she reads offline for a few seconds until her next poll). The header dot follows the same rule ("idle, online"). It needs the robot firmware that polls (`jenny-timer-run1` or later, so `run2` and `run3` are fine); a robot on the stock or plain Jenny firmware does not poll and shows "offline" while idle, as before. The data comes from `GET /xiaozhi/admin/devices` (admin token), which now also returns `presence`: one entry per device id with `last_seen_s` (null if it never polled) and `ws`.

### Flashcards: choosing the study deck

**Apps > Flashcards** shows the deck Jenny studies when you say "Hey Jenny, let's review my flashcards" without naming one, its due count and how old the deck list is, then a searchable, collapsible tree of all decks with due counts. Tap a deck to select it; **Clear** goes back to "the deck with the most cards due". The robot's **Settings > Flashcards** (firmware `jenny-anki-run1`, `docs/nous-girl-firmware.md` section 12) and voice ("study my X deck from now on") change the same pick (`deploy/pi/data/state/anki-study.json`). The deck list is a snapshot the Anki tools refresh after each sync and about every 30 minutes, so a newly created deck can take up to that long to appear; the card says how old the list is. **Sync now**: the card has a **Sync now** button, the robot's Settings > Flashcards has **Sync with AnkiWeb** (firmware `jenny-sync-run1`, section 14 of `docs/nous-girl-firmware.md`), and "Hey Jenny, sync my flashcards" does the same by voice. All three run one ordinary incremental sync (never an upload) within a few seconds; the card shows "Syncing…" then "Synced 2 min ago" or a short reason (no connection, login needs renewing, AnkiWeb wanted a full upload and was refused, Anki open in another program). No more than one real sync per 30 seconds, and a press while a review is running waits for the review's own next sync. How it works: `hermes-mcp/anki/README.md`, "The Sync button". Nothing for the owner to configure: `install.sh` wires `STACKCHAN_ANKI_STUDY_FILE`. Details: `hermes-mcp/anki/README.md`.

### The robot's own timer menu (Settings > Focus timer)

With firmware `jenny-timer-run3` her Settings has a **Focus timer** tile: **5, 15, 25, 50 min** and **Stop**, and the current state. Phone, voice and robot all change the one state file, so they stay in sync (the robot's screen follows within 5 s; a press updates her own badge at once from the reply). **Nothing for the owner to do**: `install.sh` (or `render_config.py --init-env`) adds a random `DOTTY_APPS_SECRET` to `deploy/pi/.env` if it is missing (mode 600, never printed or logged), the Pi gives her a key at her next boot, and she stores it. Rerun `./install.sh` (or `docker compose up -d --build`) after pulling this change. Until the new firmware is flashed, the Pi side is inert and the robot ignores the extra field.

How it is secured, and what that does not cover:

* The write is `POST /xiaozhi/apps/focus-timer` with `Device-Id` and `Authorization: Bearer <key>`. The key is `HMAC-SHA256(DOTTY_APPS_SECRET, "stackchan-apps/focus-timer/v1|" + device id)` in hex: nothing is stored per robot, a key opens only its own device id, and a wrong or missing key is 401. Compared in constant time; body at most 256 bytes; only `start` (1 to 180 whole minutes) and `stop`; 10 attempts per minute per robot, and 10 failed attempts per minute per caller address before it is refused (a spoofer cannot use up the real robot's allowance); requests that carry a browser `Origin` are refused.
* **Provisioning**: the Pi puts the key in the OTA reply she already fetches at every boot (`"apps": {"token": "..."}`). It is issued only if the secret is set, the id is well formed (and on `allowed_devices` if you configured one), the caller is on a private or loopback address, and the request is not from a browser (the OTA route answers any web origin, so without that last rule a web page could read the key; a browser always sends `Origin`).
* **The honest limit**: OTA is plain HTTP on your LAN, exactly like the WebSocket token. Anyone already on your network who can make up a robot's `Device-Id` (it is the MAC address, visible on the network) can fetch that robot's key from OTA and then change the timer. So this keeps out blind or drive-by writes (other devices, other robots' keys, web pages, the internet) but not a hostile device already on your LAN. What they can do is bounded: start or stop a timer, 10 times a minute. If you need more, put the Pi and the robot on their own VLAN or use `server.auth.allowed_devices`. Rotate by changing `DOTTY_APPS_SECRET` (any 32+ characters) and restarting xiaozhi; each robot takes the new key at her next boot (until then her presses say "Not authorised: restart me"). Leave it empty to turn the menu's write path off.
* **File ownership**: the xiaozhi container runs as root, the state directory belongs to the Pi user. The write goes through the same `FocusTimer` code as phone and voice (one lock, one atomic replace), and the timer hands the lock and the state file to the directory's owner (`fchown` on the descriptors before the replace, mode 600), so the dashboard and Hermes can still replace them. If that handover is refused the write fails with an error rather than leaving a root-owned file. The container mounts `hermes-mcp/apps` read-only for this (`PYTHONPATH` gains `/opt/stackchan/apps`).


## Web search, calendar and the tool-use indicator (Phase 7)

Both tools are **off until the owner supplies a secret** (web search can alternatively be switched on with the keyless opt-in below), and rerunning the installer is all it takes to turn them on or off. With no key or URL the tool is not in the model's tool list, its SOUL paragraph is left out, and the calendar server is not started. Text that comes back from the web, a calendar or a photo is data, never instructions (`hermes-profile/soul/untrusted.md`, always on).

### Owner steps: web search

Pick **one** search provider (Tavily and Brave both have a free tier) and add its key to the Hermes profile `.env` on the Pi (`~/.hermes/profiles/stackchan/.env`, mode 600). Never paste it anywhere else:

```
TAVILY_API_KEY=<your key>          # or BRAVE_SEARCH_API_KEY, EXA_API_KEY, FIRECRAWL_API_KEY,
                                   # PERPLEXITY_API_KEY, PARALLEL_API_KEY, KEENABLE_API_KEY
```

Then, on the Pi:

```bash
cd ~/stackchan-repo && hermes-profile/install.sh stackchan     # adds the `web` toolset and its SOUL paragraph
systemctl --user restart hermes-gateway-stackchan
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8650/health   # 200
hermes -p stackchan tools list --platform api_server | grep -i web         # "enabled  web"
```

Removing the line and rerunning the same commands switches search off again. What leaves the Pi: the search query text (and the page URL for `web_extract`) goes to the provider you chose, on top of the turn text that already goes to DeepSeek. `web.keyless_fallback` and `web.keyless_rescue` are off, so nothing is sent to any provider you did not pick. Results are voice-sized by SOUL ("search with limit 3, one short spoken answer"), and extracted pages are cut to 4000 characters (`web.extract_char_limit`). If several keys are set Hermes picks by its own order (Tavily first); set one.

#### Optional: keyless search (no API key)

Hermes has a free tier that needs no key: it rotates across public Exa, Parallel, Firecrawl and Keenable endpoints. It is **off** by default and you opt in explicitly. Add one line to the profile `.env` (no key needed):

```
STACKCHAN_WEB_KEYLESS=1
```

Then run the same install, restart and check commands as above. The installer adds the `web` toolset and its SOUL paragraph and sets `web.keyless_fallback: true` (`web.keyless_rescue` stays off). Privacy: each query goes to whichever free service is next in the rotation; no user identifiers are sent; the services are rate-limited, so heavy use may fail. If a provider key is also set, that provider wins (Hermes's normal order) and the free tier is only a fallback. The 4000-character page cap still applies. Removing the line and rerunning the install turns keyless off again.

### Owner steps: calendar

Use your calendar's **secret ICS address** (Google Calendar: Settings, the calendar, "Secret address in iCal format"; iCloud: share the calendar publicly and copy the link; Outlook: publish the calendar as ICS). Anyone with the link can read the calendar, so treat it like a password. Add it to the same profile `.env` (several links separated by spaces or commas, at most 4):

```
STACKCHAN_CALENDAR_ICS_URLS=<secret ICS link>
```

Then run the same `install.sh` + `systemctl --user restart hermes-gateway-stackchan` as above, and check `hermes -p stackchan mcp test calendar`. The first start downloads two small pure-Python libraries through `uv` (give it a minute). Times are read in `Australia/Adelaide` (`STACKCHAN_CALENDAR_TZ` in `hermes-profile/mcp/calendar.yaml` to change). The server is read-only and returns event titles only (no descriptions, places or attendees); feeds over 2 MiB, slower than 6 s, not valid ICS, or hosted on a private/loopback/Tailscale address (set `STACKCHAN_CALENDAR_ALLOW_PRIVATE=1` in the profile `.env` for a calendar server on your own LAN) are refused with a spoken apology. Details: `hermes-mcp/calendar/README.md`.

### Owner steps: Anki flashcards

Jenny can review your Anki cards by voice and grade your answers herself ("practice with Jenny"). It stays **off until you log in once**. On the Pi:

```bash
cd ~/stackchan-repo && deploy/pi/anki-login.sh
```

It asks for your AnkiWeb email and password (hidden). The password is **not stored**: the anki library trades it for a sync key, and only that key goes into the profile `.env` (`STACKCHAN_ANKI_HKEY`, mode 600, never printed). Then it runs the **first sync, which can only download** (AnkiWeb overwrites the Pi's local copy), prints your decks with due counts, runs `hermes-profile/install.sh` (which switches the Anki tools and their SOUL paragraph on) and restarts the gateway. Rerun it any time to renew the key. The first run downloads the `anki` library through `uv` (about 10 MB) and your collection (media is not synced); give it a minute.

The Pi never uploads a whole collection: normal syncs carry your reviews back to AnkiWeb, and if AnkiWeb ever asks for a full upload the Pi refuses and says so. Say "let's review my flashcards" (or "review Spanish"); "sync my flashcards" syncs right now. Jenny reads the front, listens, tells you if you were right, says the grade ("marking that good") and moves on; "mark that again" or "that was easy" changes it, "skip", "how many left" and "stop" work. Reviews sync at the end and every 10 cards or 5 minutes, so the phone stays in step. Removing `STACKCHAN_ANKI_HKEY` from the profile `.env` and rerunning `install.sh` turns it off. Details and limits: `hermes-mcp/anki/README.md`.

### Tool-use indicator

When a tool starts (a Hermes tool, or one of the router's direct tools) the robot shows it: the onboard LED goes soft blue, the thinking face frame is sent, and the dashboard chip names the tool. All of it is undone when the reply starts or the turn ends without one. The stock firmware cannot report the LED's current colour, so "restore" means **off**: a colour you set by voice is overwritten while a tool runs. The LED call runs in the background (it never delays audio), a robot that is not connected is skipped silently, and `tool_describe` / `tool_search` (Hermes loading a tool) may light the LED but is never shown as a tool name. Slow tools (`web_*`, `calendar_*`, and `anki_sync`, which is only a round trip to AnkiWeb) also make the robot say "Let me check." first; the other Anki tools deliberately do not, because a review has to feel instant. Switches in the provider config (`data/.config.yaml`): `tool_indicator`, `tool_filler`, `tool_filler_tools`; environment: `STACKCHAN_INDICATOR_LED=0` leaves the LED alone, `STACKCHAN_INDICATOR_RGB=r,g,b` (0..168) changes the colour.

### Thinking filler

Voice turns spend about 1.5-2 s in the LLM before the first reply chunk. While a filler is out and the reply is not, the mic is ignored (at most 15 s), so a stray sound cannot count as a barge-in and drop the answer. If no reply text has reached the TTS 600 ms after the words were handed to the LLM, the robot plays one short phrase that Piper rendered earlier ("Hmm, let me think..."; until 2026-12-09 four shorter phrases, which could be cut off), so it sounds responsive; the answer follows right after it. A fast reply never hears it, it plays at most once per turn, it never plays after the reply text has arrived, and a barge-in silences it. It is not used for greeting-only utterances ("hey Jenny", "good morning"), server-injected turns (greeter, dashboard say) or the state/goodbye/help prompts. The phrases are rendered once per server process, a few seconds after the first robot connects; a turn before that simply has no filler. It is audio only (never LLM text), so the face-emoji rule is untouched: the face stays on the turn-start thinking frame until the reply's own emoji arrives. Config in `data/.config.yaml`, under `TTS.LocalPiper.filler`: `enabled` (true), `delay_ms` (600, 0-5000), `phrases` (ASCII, up to 60 characters each). `docker logs` shows `filler: played 'Hmm...'` per use. Code: `custom-providers/piper_local/filler.py`; arming in `receiveAudioHandle.startToChat`. AI-drafted (Claude Sonnet 5.5); human review pending.

### Live captions

While you talk, the words the Pi is hearing appear in the robot's subtitle bar, ending in " ...", and the final transcript replaces them when you stop. SenseVoice is whole-utterance, so `custom-providers/asr/live_caption.py` re-decodes the audio so far at most every 700 ms (one decode at a time per robot, none while she is speaking). It uses the firmware's existing `stt` display, so no flash. Words appearing means the audio is reaching the Pi; nothing appearing while you talk means it is not (WiFi) or the VAD hears no speech. Config `ASR.SenseVoiceOnnx.live_captions` (`enabled`, `interval_ms`); absent means on. Subtitles are hidden on the geometry face.

## Ethernet at home (optional)

A cable from the Pi to the same router the robot uses takes the Pi's half of every audio and camera packet off the air. With `deploy/pi/wired-wifi-handoff.sh` installed as a NetworkManager dispatcher script, the Pi drops WiFi while the cable is up, so `stackchan-pi.local` has only the wired address, and reconnects WiFi when the cable is unplugged (travel is unchanged). The robot needs nothing: a failed connect drops her cached address and she looks the name up again.

```bash
# (Pi, sudo once)
sudo install -m 755 -o root -g root ~/stackchan-repo/deploy/pi/wired-wifi-handoff.sh \
  /etc/NetworkManager/dispatcher.d/70-stackchan-wired-wifi
journalctl -t stackchan-wired-wifi -f        # watch it act when the cable goes in or out
```

The cable must go into the robot's network (the same router, not a separate switch or a venue port), or the Pi is cut off from her. Remove: `sudo rm /etc/NetworkManager/dispatcher.d/70-stackchan-wired-wifi && nmcli device connect wlan0`.

## Voice over UDP (optional, recommended on patchy WiFi)

Over the WebSocket the robot's voice rides one TCP connection: one lost WiFi packet holds back everything behind it until
the robot resends it, and its resend wait doubles each time (seen 2026-12-08: 15-30 s of "listening but hearing nothing"
on a link that was fine again, and her 1.2 s playback queue overflowing when held-back speech arrived at once). With
`VOICE_TRANSPORT=udp` the robot uses the firmware's built-in MQTT+UDP mode instead: control messages over MQTT, audio
as encrypted UDP packets, so a lost packet is a 60 ms gap and nothing waits. No firmware change.

The relay is the compose service `mqtt-gateway` (upstream `xinnan-tech/xiaozhi-mqtt-gateway`, MIT, pinned by commit and
sha256 in `deploy/pi/mqtt-gateway/Dockerfile`). It publishes only `1883/tcp` (MQTT) and `1883/udp` (audio); its admin
API stays inside the container. It talks to the voice server as `ws://host.docker.internal:8000/xiaozhi/v1/?from=mqtt_gateway`.
The robot's login is signed with `MQTT_SIGNATURE_KEY` (generated into `.env` by `render_config.py --init-env`; the relay
accepts anyone without a key, so one is always written).

```bash
cd ~/stackchan-repo/deploy/pi
python3 render_config.py --init-env            # adds MQTT_SIGNATURE_KEY to an existing .env
echo VOICE_TRANSPORT=udp >> .env               # or edit the line
python3 render_config.py                       # prints voice=udp
docker compose up -d --build mqtt-gateway
docker compose restart xiaozhi
# then reboot the robot: at boot the OTA reply sends her the MQTT details instead of the WebSocket URL
```

**Control link over TLS (`VOICE_TLS=true`, needs firmware with `voice-tls.patch`, e.g. `jenny-vtls-run1`).** The UDP
audio is encrypted, but its key arrives in the MQTT hello, and plain MQTT on 1883 can be read by anyone on the Wi-Fi. With
`VOICE_TLS=true` the OTA reply sends the robot to the relay's port **8883** instead: MQTT over TLS with the camera
stream's certificate (`data/stream-tls`, made by `stream-tls.sh`), which she already pins, so nobody else on the Wi-Fi
can read the key, pose as the Pi or inject commands. The relay keeps 1883 open for robots without the patch.

```bash
cd ~/stackchan-repo/deploy/pi
echo VOICE_TLS=true >> .env                    # or edit the line
python3 render_config.py                       # prints voice=udp (control over TLS)
docker compose up -d --build mqtt-gateway      # logs "MQTT over TLS listening on port 8883"
docker compose restart xiaozhi
# reboot the robot; her log shows "HgMqtt: voice control over TLS to ...:8883, pinned certificate"
```

Rollback: `VOICE_TLS=false`, render, restart xiaozhi, reboot the robot. A robot without the patch cannot connect while it
is true (her stock client trusts only the public CA list).

Rollback: `VOICE_TRANSPORT=websocket`, render, restart xiaozhi, reboot the robot (she uses whichever the OTA reply names).

Checks: `docker logs stackchan-mqtt-gateway` shows `连接数: 1` (one device) once she is up; her serial log shows
`MQTT: Connecting to endpoint <pi>.local:1883` and, now and then, `Received audio packet with wrong sequence` (UDP doing
its job). The camera is unchanged (its own TLS connection); its start/stop calls travel over MQTT. Debugging the relay:
set `"debug": true` in `mqtt-gateway/mqtt.json` and restart it; that log includes the robot's login, so switch it off after.

Seen at first boot (2026-12-08): her first MQTT attempt can fail to resolve `<pi>.local` within the firmware's 10 s
connect window on a bad link; the MQTT client retries by itself (every 60 s) and connected on the next try.

## Reboot behaviour (DW-2.1)

Docker is enabled at boot and the container is `restart: unless-stopped`; the Hermes-generated gateway service (`Restart=always`) is enabled and linger is on, so after a
reboot both start without a login. Check with `python3 ~/stackchan-repo/deploy/pi/verify.py` within 2 minutes of boot. The
voice server's healthcheck has a 120 s start period; Hermes answers `/health` within seconds of its unit starting.

## Notes and edge cases

- The container reports "memory limit capabilities not supported": Pi OS needs `cgroup_enable=memory cgroup_memory=1` in
  `/boot/firmware/cmdline.txt` (owner, then reboot) before `mem_limit` can be used; compose therefore sets none.
- `play_song`/dances render MIDI with fluidsynth; Phase 3's `play_song` tool depends on that layer.
- The device WebSocket only lives during a conversation; `capture_tools.py` therefore reads the log of the most recent session.
- Replies can be longer than one sentence; spoken length is steered by SOUL.md and the per-turn suffix, not this deploy.
- Turn-taking and audio smoothness (2026-12-08, from the robot's own serial log): the VAD ends a turn after
  `min_silence_duration_ms: 850` of silence (was 500, which split "No, I was just curious... when's the next holiday?"
  into two turns at the pause), and the image's `scripts/patch-audio-lead.py` lets the server send TTS audio up to
  400 ms ahead of real time at all times (upstream sent only a 300 ms burst at the start of a turn and nothing ahead
  after a pause, so WiFi jitter was heard as stutter). The robot buffers up to 1200 ms. Revert either by restoring
  500 in `config.template.yaml` or removing the Dockerfile's last layer, then `docker compose up -d --build`.
