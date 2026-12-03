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
| `deploy/pi/.env.example` | `DOTTY_ADMIN_TOKEN`, `PI_IP`, `TZ`, `TZ_OFFSET` (hours from UTC, fractions allowed such as `10.5`; leave unset to follow the Pi's local timezone, DST included, at each render), `MODELS_DIR`, `DOTTY_KID_MODE`. `install.sh` creates `.env` (mode 600) with a generated token. |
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
`<PI_IP>` is the Pi's LAN address. All commands run from the repo root on the workstation.

```bash
TOOL="uv run --with esptool --with esp-idf-nvs-partition-gen deploy/robot/set_ota_url.py"

# 1. Read-only: checks chip + that flash/NVS encryption are off, FULL flash backup, shows the current ota_url.
$TOOL                       # backup lands in ~/stackchan-robot-backup/<timestamp>/ (directory 700, files 600)

# 2. Record the original server: the last line printed says "wifi.ota_url: unset -> firmware default ..." or the stored URL.
#    Write it down (or keep nvs.json from the backup; it also holds Wi-Fi passwords, so keep it private).

# 3. Dry run: shows which keys change (values hidden except ota_url).
$TOOL --plan http://<PI_IP>:8003/xiaozhi/ota/

# 4. Write (only the NVS partition; refuses unless the backup's sha256 verifies; reads back byte-for-byte; resets the robot).
$TOOL --write http://<PI_IP>:8003/xiaozhi/ota/ --confirm-backup ~/stackchan-robot-backup/<timestamp>/full-flash.bin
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
