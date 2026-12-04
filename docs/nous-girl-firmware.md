<!-- AI-drafted (Claude Sonnet 5.5) from the nous-girl-stackchan v3.6.7-dj7 source; human review pending. -->
# Nous-Girl firmware on the Pi stack: compatibility, build and flash runbook

> **Status:** `tribute-run1` (sections 2 and 5) is the firmware on the robot now. The **Hey Jenny** build (`jenny-run1`, section 9) is built and checked against fakes and a read-only `--plan` of the real robot; it has **not** been flashed. Flashing is an owner step, done only on the owner's explicit go. AI-drafted (Claude Sonnet 5.5); human review pending.

Firmware: [nous-girl-stackchan](https://github.com/dax8it/nous-girl-stackchan) `firmware-src/v3.6.7-dj7` (xiaozhi-esp32 base `5d54beb`, ESP-IDF v6.1, M5Stack CoreS3 / StackChan K151), built locally with the Nous-Girl tribute face. The checkout used: commit `0e38f2a`.

## 1. What changes, and the risks

| | Stock V1.6.2 (today) | Nous-Girl dj7 |
|---|---|---|
| Face | M5 avatar | the tribute GIF face, lip sync, scowl, party/DJ faces |
| Partition table | stock (`ota_0` 0x20000 size 0x4F0000, assets 0xA00000, coredump 0xE00000) | `16m_hg36` (`ota_0` 0x20000 size 0x570000, `ota_1` 0x590000, assets 0xB00000) |
| First install | n/a | **full flash: the whole chip is erased, Wi-Fi and the saved server URL are lost** |
| Server address | NVS `wifi.ota_url` (written by `set_ota_url.py`) | typed on the robot: Settings > Server, or the Wi-Fi setup page's Advanced tab |
| Device tools | 11 (`self.robot.*`, volume, brightness, theme, photo, status) | 50 (`self.led.*`, `self.servo.*`, `self.face.*`, SD card, dance, DJ, ...), see section 3 |
| Face / state / toggle pips from the server | not available | `self.robot.set_state`, `set_toggle`, `set_led_multi` do not exist |

Risks, in order of importance:

1. **Boot failure or a bad write.** Mitigation: the image set is pinned by sha and a full 16 MB backup is taken by the tool itself before anything is erased, and `--restore` writes it back byte for byte (section 6). ROM download mode always works, so the chip cannot be bricked by a bad app image.
2. **Lights and head need the firmware switch.** With the profile left on `stock`, Nous-Girl lacks `self.robot.set_head_angles` and `self.robot.set_led_color`. The server now refuses those commands for a device that did not advertise them (HTTP 409, spoken as "My body can't do that"), so a wrong setting is loud, never a false "looking there". Flip the switch right after flashing (section 5, step 4).
3. **LLM-callable device tools.** Nous-Girl advertises `self.server.set_ota_url` (repoints the robot at any server and reboots), `self.sd.write_text`, `self.profile.save` and `self.settings.open`. The Pi stack never offers device tools to the model (`HermesVoiceLLM` sends none, the `mcp-call` route is an allow-list, `robot_*` tools have no pass-through). If the `OpenAICompat` fallback is switched on with xiaozhi function-calling, device tools could be offered to the model: keep `LLM_PROVIDER=HermesVoiceLLM`.
4. **Wi-Fi and Pi URL must be re-entered by hand** at the robot (owner at the robot).
5. **Unverified on hardware:** yaw sign of `self.servo.set_angles`, lip sync alignment, photo upload, wake word. These are DW-9.4 checks.

## 2. Build record (DW-9.1)

Built on the CachyOS workstation without Docker, outside both git repos, in `~/stackchan-fw-build/` (never committed). The tribute art is fan art for personal use only (see section 7).

**Recipe** (what `~/stackchan-fw-build/build.sh` ran; from nous-girl `firmware-src/v3.6.7-dj7/BUILD.md`):

```sh
git clone -b v6.1 --depth 1 --recursive --shallow-submodules https://github.com/espressif/esp-idf.git ~/esp/esp-idf-v6.1
~/esp/esp-idf-v6.1/install.sh esp32s3            # no sudo
cp -a <nous-girl-stackchan>/firmware-src/v3.6.7-dj7 ~/stackchan-fw-build/src-a/fw     # the checkout itself is read-only
cp <nous-girl-stackchan>/faces/tribute/nous-girl/gifs/* fairy-assets/                  # per docs/SPRITES.md
cp <nous-girl-stackchan>/faces/tribute/nous-girl/hg_mouth_frames.h main/boards/m5stack/core-s3/
. ~/esp/esp-idf-v6.1/export.sh
cd ~/stackchan-fw-build/src-a/fw
idf.py -B build -DIDF_TARGET=esp32s3 '-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.defaults.cores3-k151' -DBOARD_NAME=m5stack-core-s3 build
```

* The checked-in `sdkconfig` and `dependencies.lock` were kept and were byte-identical before and after the build (sha256 `b3c4a5aa...fb7f0` and `1623e89d...97d80`). The five local `components/` were kept.
* The face: the dj7 snapshot already holds the tribute GIFs and mouth header (the nous-girl `ASSET-NOTICE.md` says they are byte-identical to `faces/tribute/nous-girl/`). Copying them over was checked with `cmp`: 11 GIFs and `hg_mouth_frames.h` identical; only `_emote_aliases.json` differed (the tribute one maps `dizzy`/`confused` to `shake.gif`, `love` to `pet.gif`, `talking` to `speaking.gif`, `mail`/`sending` to `email.gif`); the tribute copy was used. `hg_face_layout.h` is not read by this snapshot (BUILD.md), so it was not copied; the anger mark and scowl brows use the coordinates in the source, which were drawn for this art.
* Nothing private is preset: `CONFIG_OTA_URL` is empty in the checked-in sdkconfig. **Decision: the Pi URL is entered on the robot** (Settings > Server, or the Wi-Fi setup page's Advanced tab > Custom OTA URL), not preset in NVS. An NVS write after the flash is possible (`set_ota_url.py --write` finds the one NVS partition at 0x9000 in both layouts) but needs a second USB session and a second backup, and the robot needs Wi-Fi typed in anyway.

**Toolchain** (the original record in nous-girl `docs/TOOLCHAIN-VERSIONS.md` names the same IDF and GCC):

| | This build | Original record |
|---|---|---|
| ESP-IDF | v6.1 (tag `v6.1`, commit `fff9895c82d744c7237be8847347bdd1b07c6643`) | 6.1.0 |
| xtensa-esp-elf GCC | `esp-15.2.0_20251204`, 15.2.0 | same |
| Python (IDF env) | 3.14.10 (`idf6.1_py3.14_env`) | 3.13.5 |
| CMake / Ninja | 4.5.1 / 1.13.2 | 4.0.3 / 1.12.1 |
| esptool used to flash | 5.7.0 via `uv run --with esptool` | n/a |

**Images (run 1, the recorded set)** in `~/stackchan-fw-build/out/tribute-run1/` with a `SHA256SUMS` file that `flash_firmware.py` checks before it does anything:

| Region | Offset | Bytes | sha256 |
|---|---|---|---|
| bootloader `bootloader/bootloader.bin` | 0x0 | 16736 | `5d54e75068d0e56fed1f295bc0d7a4e6f333d0d847d7498dbde85fac675cacc9` |
| partition table `partition_table/partition-table.bin` | 0x8000 | 3072 | `8d6c680f3fdaa917785f0b64c9b5a78a52cfc7477df5d3aea0eef8746d1b48c1` |
| ota_data `ota_data_initial.bin` | 0xD000 | 8192 | `7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f` |
| app `xiaozhi.bin` | 0x20000 | 5145248 (slot 0x570000) | `0f9c2cf0a5919a4839c10f82fcc8dbddd2641c5566f4548ca6ba4d72ad5fbd33` |
| assets `generated_assets.bin` | 0xB00000 | 4909299 (partition 0x500000) | `c58e727b8aa40a48c93bbc569ca08d9bdaed001ae37a73373f6454fc54cea444` |

The assets size equals the 4,909,299 bytes in BUILD.md; the app is 5,145,248 against BUILD.md's 5,145,264 (different toolchain host and paths). The app's sha256 differs from BUILD.md's `00c874a8...` for the same reason: BUILD.md does not promise byte-identical output. The partition table is exactly `partitions/v2/16m_hg36.csv`; the bootloader and app headers carry dio / 16 MB / 80 MHz, so `flash_firmware.py` writes them unchanged.

**Reproducibility.** A second build from scratch (same path, same inputs, `build/` removed) gave identical partition table, ota_data and assets (all three sha256 equal) and an app and bootloader that differ in a few bytes only:

| File | Bytes differing | Where | Why |
|---|---|---|---|
| `xiaozhi.bin` | 69 of 5,145,248 | 4 bytes in the app description's build time (`19:17:45` vs `19:21:17`, offset 0x70), 32 bytes of the ELF sha256 in that description (offset 0xB0), and the last 33 bytes (image checksum byte plus the appended SHA-256) | `__TIME__` is compiled in; the ELF hash and the image digests are computed over it |
| `bootloader.bin` | 37 of 16,736 | the same pattern: 4 time bytes at 0x57 and the trailing checksum/digest | same |

So the code and data are bit-for-bit reproducible; only the compiled-in build time and the hashes derived from it vary. Run 2 images are in `out/tribute-run2/` (sha256 of its app `a0eaa15bbcfb76930102b06529465f692a98e13e31c6d3c215e05130191c0eeb`, bootloader `54200359b5468cf2f13b5bf4f5fc371e726869319f587980297893241b189d8b`). Always flash the recorded set; do not rebuild and mix. A build in a different directory would also differ in embedded source paths (not run). The published images were not downloaded; the tribute-face build is the target.

## 3. Protocol and device tool list (DW-9.2)

**Wire protocol (read from `main/protocols/websocket_protocol.cc`, `protocol.cc`, `ota.cc`, `application.cc`):**

* **Version 1** by default (`version_ = 1`; an NVS `websocket.version` of 2 or 3 selects the binary framings). Headers on connect: `Protocol-Version`, `Device-Id` (MAC), `Client-Id`, optional `Authorization`.
* **Client hello:** `{type:"hello", version:1, features:{mcp:true, glyph_push:<bool>, [aec:true]}, [text_font:{bundle,charset,size,bpp}], transport:"websocket", audio_params:{format:"opus", sample_rate:16000, channels:1, frame_duration:<ms>}, hg_boot:"<why it last rebooted>", [hg_last_crash]}`. Extras over stock: `glyph_push`, `text_font`, `hg_boot`, `hg_last_crash`; xiaozhi ignores unknown keys.
* **Server hello:** needs `transport:"websocket"`; reads `session_id`, `audio_params.sample_rate`/`frame_duration`; waits 10 s for it.
* **Messages it sends:** `listen` (`detect` with the wake word, `start` with mode `auto`/`manual`/`realtime`, `stop`), `abort`, and `mcp` (JSON-RPC replies). **It sends no `event` frames** (no `face_detected`, `sound_event`, `state_changed`).
* **Messages it handles:** `tts` (`start`, `stop`, `sentence_start`), `stt`, `llm` (`emotion`), `mcp`, `system` (`reboot` only), `alert`, `notify`, `custom`.
* **MCP:** server `initialize` may carry `capabilities.vision {url, token}` (used for photo upload); `tools/list` returns 8000-byte pages with `nextCursor`; user-only tools (reboot, upgrade, snapshot, ...) are hidden unless `withUserTools` is sent.

**How it reaches the server:**

1. OTA: `POST <wifi.ota_url>` (headers `Device-Id`, `Client-Id`, `Activation-Version`, `User-Agent`; body = system info JSON). Reads `websocket {url, token, version}`, `server_time {timestamp, timezone_offset}`, `firmware {version, url, force}`, optional `mqtt` and `activation`. The Pi's patched OTA handler answers with the websocket URL and echoes the device's own version, so **no self-update is triggered**.
2. WebSocket to the `websocket.url` the OTA gave (`ws://<PI_IP>:8000/xiaozhi/v1/`). The firmware also derives and remembers its own OTA URL from that WebSocket URL (`RememberOtaFromWsUrl`: port 8000 -> 8003), which matches the Pi.
3. Photos: `POST` multipart (JPEG plus `question`) to the `vision.url` from MCP `initialize`; on the Pi this is `/mcp/vision/explain`, handled by `vision_sink.py`. Same upstream code path as stock.
4. Not needed, not configured: the **Home server** button (preset `https://your-server.example.invalid/xiaozhi/ota/?k=`, cannot be saved empty), the **meme allowlist** (`https://your-server.example.invalid/hg/`, only the dormant `self.screen.show_image`, which dj7 does not register), and the **hg bridge** (patched-server add-on that adds DJ/radio/memes/glyph push on the xiaozhi side; none of it exists on the Pi).

**Device tools: 50 tools, all the non-user-only tools registered on the CoreS3 board.** Extracted from the source with a one-off script (Property types, ranges, defaults, comments stripped) into `docs/nous-girl-firmware-tools.json`, the same shape as `docs/stock-firmware-tools.json`. After the flash, `deploy/pi/capture_tools.py --out <file>` captures the live list; diff it against this one. The `self.led.*`, `self.servo.*` and `self.sensor.*` groups register only when that hardware initialises, so a live list can be shorter.

| Tool | Parameters | Used by the Pi stack |
|---|---|---|
| `self.audio_speaker.set_volume` | volume:integer 0..100 (req) | - |
| `self.camera.follow_faces` | enabled:boolean (req) | - |
| `self.camera.take_photo` | question:string (req) | `robot_what_do_you_see` (route `take-photo`), same on stock |
| `self.dance.groove` | on:boolean =`true`; max_seconds:integer 10..1800 =`600` | - |
| `self.dance.list` | none | - |
| `self.dance.play` | name:string =`dance1`; speed:integer 50..200 =`100`; loops:integer 1..10 =`1` | - |
| `self.dance.preset` | name:string =`disco`; loops:integer 1..10 =`2` | - |
| `self.dance.record_start` | name:string =`dance1`; sample_ms:integer 50..500 =`100`; max_seconds:integer 5..120 =`60` | - |
| `self.dance.record_stop` | none | - |
| `self.dance.stop` | none | - |
| `self.dj.mode` | action:string =`status`; track:string ="" | - |
| `self.dj.vu` | mode:string =`on`; seconds:integer 0..30 =`2` | - |
| `self.face.show` | emotion:string =`neutral` | - |
| `self.face.style` | style:string ="" | - |
| `self.face_cache.list` | none | - |
| `self.face_cache.load` | face_id:string ="" | - |
| `self.face_cache.save` | face_id:string =""; embedding_json:string =`{}` | - |
| `self.get_device_status` | none | - |
| `self.led.auto` | none | indicator restore (profile `nous-girl`) |
| `self.led.get_default` | state:string (req) | - |
| `self.led.get_mode` | state:string (req) | - |
| `self.led.get_state` | none | - |
| `self.led.light` | action:string =`color`; color:string =""; mood:string =""; cycle:string =`rainbow`; speed:string =`slow`; brightness:integer 0..100 =`80` | - |
| `self.led.off` | none | `robot_lights` off (profile `nous-girl`) |
| `self.led.set_color` | r:integer 0..255 =`0`; g:integer 0..255 =`0`; b:integer 0..255 =`0`; bright:integer 0..100 =`100` | `robot_lights`, tool indicator (profile `nous-girl`) |
| `self.led.set_default` | state:string (req); r:integer 0..255 =`0`; g:integer 0..255 =`0`; b:integer 0..255 =`0` | - |
| `self.led.set_mode` | state:string (req); mode:string (req) | - |
| `self.motion.get_auto` | none | - |
| `self.motion.set_auto` | enabled:boolean =`true` | - |
| `self.music.sd` | action:string =`play`; track:string ="" | - |
| `self.profile.list` | none | - |
| `self.profile.load` | id:string ="" | - |
| `self.profile.save` | id:string =""; profile_json:string =`{}` | - |
| `self.screen.set_brightness` | brightness:integer 0..100 (req) | - |
| `self.screen.set_theme` | theme:string (req) | - |
| `self.sd.list` | path:string ="" | - |
| `self.sd.read_text` | path:string ="" | - |
| `self.sd.save_photo` | name:string ="" | - |
| `self.sd.status` | none | - |
| `self.sd.write_text` | path:string =""; content:string =""; append:boolean =`false` | - |
| `self.sensor.get_status` | none | - |
| `self.server.set_ota_url` | url:string =""; reboot:boolean =`true` | - |
| `self.servo.center` | none | - |
| `self.servo.get_angles` | none | - |
| `self.servo.get_default` | none | - |
| `self.servo.look_around` | none | - |
| `self.servo.set_angles` | yaw:integer -128..128 (req); pitch:integer 3..87 (req); speed:integer 0..1000 =`600` | `robot_look` (profile `nous-girl`) |
| `self.servo.set_default` | yaw:integer -128..128 =`0`; pitch:integer 3..87 =`3` | - |
| `self.settings.open` | page:string =`home` | - |
| `self.skin.get` | none | - |

Stock-only tools missing here: `self.robot.set_head_angles`, `get_head_angles`, `set_led_color`, `create_reminder`, `get_reminders`, `stop_reminder`. Added tools worth knowing: `self.face.show` (face by name: neutral, happy, sad, thinking, sleeping, pet, shake, speaking, listening, look_left, look_right, email, scowl) and `self.led.set_color`/`off`/`auto`.

## 4. Gaps against the Pi stack

Status: **fixed** = done and tested; **open** = follow-up; **accepted** = no action.

| # | Area | Finding | Impact | Status |
|---|---|---|---|---|
| G1 | `/xiaozhi/admin/mcp-call` allow-list (`custom-providers/xiaozhi-patches/device_command.py`) | Held only stock names | `robot_lights`, `robot_look` and the tool-use LED indicator would fail on Nous-Girl | **fixed**: `self.led.set_color` (`r`,`g`,`b` required, 0..255; `bright` 0..100), `self.led.off`, `self.led.auto`, `self.servo.set_angles` (`yaw` -128..128, `pitch` 3..87, both required) are allow-listed with those ranges enforced (the firmware's own schema); types stay exact |
| G2 | Manifest selection and wiring | Robot tools always sent stock commands | `robot_look` on Nous-Girl would have claimed success | **fixed**: one switch, `STACKCHAN_FIRMWARE=stock\|nous-girl` in `deploy/pi/.env`, set with `deploy/pi/set-firmware.sh`. It reaches the voice server container (the indicator and `HermesVoiceLLM`), the dashboard container (both through compose) and the Hermes robot MCP server (`hermes-profile/apply_overlay.py` copies it into the profile `.env`, `robot.yaml` passes it; Hermes `${VAR}` has no default syntax, so the value is always written, and an unexpanded placeholder means `stock`) |
| G2b | Silent success | The fire-and-forget routes answered `ok:true` for any tool, even one the device would only answer with "Unknown tool" | wrong profile = false success | **fixed where detectable**: `set-head-angles` and `mcp-call` check the device's own `tools/list` (known after the MCP handshake) and answer 409 for a tool it did not advertise. **Limit:** before the device's tool list has arrived the check passes the call through, and a tool the device advertises but then fails to run still reports only "delivered" (the device's reply is not read back; the route stays fire-and-forget) |
| G3 | Admin routes `set-state`, `set-toggle`, `set-face-identified` | Call `self.robot.*` unconditionally (the chat-path helpers in `receiveAudioHandle.py` skip tools the device did not advertise; these routes do not) | The device logs "Unknown tool"; no state arc, no Kid Mode pips. Nothing breaks | accepted |
| G4 | Perception events | Firmware sends no `event` frames | Face greeter / sound turner style consumers get nothing (they are not part of the Pi stack) | accepted |
| G5 | Emotion frames / face names | The nine allowed faces map to Nous-Girl GIFs through the firmware's own alias table: happy and laughing -> `happy`; sad -> `sad`; thinking -> `thinking`; neutral -> `neutral`; loving -> `pet`; sleepy -> `sleeping`; angry -> `neutral` plus scowl brows and anger mark; **surprised -> `shake` (the dizzy face)**; the leading-emoji rule still holds | Works. Cosmetic: a surprised reply shows the dizzy face | accepted (`self.face.show` could pick faces, see G9) |
| G6 | Photo upload to `/mcp/vision/explain` | Same multipart request and Bearer token as stock; `self.camera.take_photo` has the same schema; Nous-Girl pauses face-follow around the capture | Expected to work; the Phase 6 photo sink needs no change | verify in DW-9.4 |
| G7 | Wake word | Own "Hey Nous-Girl" / "Hey Jarvis" detector sends `listen/detect` with that text | Voice turns start the same way as stock | verify in DW-9.4 |
| G8 | Device tools offered to the model | `self.server.set_ota_url`, `self.sd.write_text`, `self.profile.save` are LLM-callable on the device | Not reachable from Hermes (no pass-through, allow-listed `mcp-call`); reachable only if a provider forwards device tools to a model | accepted; keep `HermesVoiceLLM` |
| G9 | `robot_face` | Stock had no face command; Nous-Girl has `self.face.show` | A new tool, not a blocker | open (small follow-up: profile entry plus allow-list line) |
| G10 | `self.servo.set_angles` yaw sign | Stock says negative is the robot's left; Nous-Girl documents only "0 is straight ahead" | `robot_look` could mirror left and right | verify in DW-9.4 |
| G11 | Glyph push (`features.glyph_push`) | The Pi server does not implement it (part of the patched-server add-on) | No pushed text glyphs; English text uses the built-in font | accepted |
| G12 | Reminders, `robot_status` | No `self.robot.*` reminder tools on Nous-Girl | Nothing in the Pi stack uses them | accepted |

## 5. Owner steps for the flash (DW-9.4, only on the owner's go)

Preconditions: Phase 8 acceptance done; the robot is on USB-C (it shows up as `/dev/ttyACM0`; your user needs access: `ls -l /dev/ttyACM0`, in group `uucp` or an equivalent rule); Pi stack running with this repo's server-side changes deployed (the allow-list and firmware switch are in the repo and on the Pi). Close anything else using the port.

```sh
cd ~/projects/stackchan/dotty-stackchan
# 1. read-only: checks the chip, encryption, layout, shows the image-set sha and what would be written
uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/tribute-run1 \
  --expect-sums-sha256 6d9ae3c59a26c77db2c51ac1553741997daf5cf145016f8eca1dc7dcbc9eb95b

# 2. backup + erase + flash + read-back + reboot (takes the backup itself; refuses without it)
uv run --with esptool deploy/robot/flash_firmware.py --write --images ~/stackchan-fw-build/out/tribute-run1 \
  --expect-sums-sha256 6d9ae3c59a26c77db2c51ac1553741997daf5cf145016f8eca1dc7dcbc9eb95b --backup-now --pi-ip <PI_IP>
```

`6d9ae3c59a26c77db2c51ac1553741997daf5cf145016f8eca1dc7dcbc9eb95b` is the sha256 of the recorded `SHA256SUMS` (the one value that stands for all five images); a different build refuses. Then:

3. **At the robot, Wi-Fi:** she starts a hotspot `Xiaozhi-XXXX` (no password). Join it from a phone, open `http://192.168.4.1`, choose your 2.4 GHz network, enter the password, Connect.
4. **On the Pi, right after flashing, switch the stack to the new firmware** (one command, flips the voice server, the dashboard and the Hermes robot tools together; it saves the server log, restarts the Hermes gateway and recreates the containers):
   ```sh
   ssh <PI_USER>@<PI_HOST> 'cd ~/stackchan-repo/deploy/pi && ./set-firmware.sh nous-girl'
   ```
5. **At the robot, server:** hold the screen 1.5 s > **Server** > type `http://<PI_IP>:8003/xiaozhi/ota/` > Save + restart (or the setup page's Advanced tab > Custom OTA URL).
6. **On the Pi:** `docker logs -f xiaozhi-esp32-server` should show the OTA POST, then a WebSocket hello with `features.mcp`, then the `tools/list`. Capture it with `deploy/pi/capture_tools.py` and diff against `docs/nous-girl-firmware-tools.json`.
7. Speak a turn: expect the Nous-Girl face, lip sync and a Hermes answer. Then try lights, head (check left and right: G10) and a photo.

`--write` can use `--confirm-backup <full-flash.bin>` (an existing backup of this robot, sha256 sidecar matching, 16 MB, same partition table as the device) instead of `--backup-now`. Refusals: not an ESP32-S3, flash encryption or secure boot on, flash not 16 MB, partition table neither stock V1.6.2 nor `16m_hg36`, image set not matching its `SHA256SUMS`, the documented layout or the pinned sha. If anything fails after the erase (esptool error, timeout, USB error) the tool stops with `REFUSED: ... Restore NOW: <command>`.

## 6. Rollback

Any time the robot is in ROM download mode (a robot that does not boot usually still is; on the CoreS3 hold the reset button about 3 s until the green LED lights), and to undo the flash:

```sh
# the backup the --write run just took (keeps your Wi-Fi and Pi URL), path printed by --write
uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/<timestamp>
# or the original stock backup of 2026-12-04 (NVS from before the Pi was set up: re-run set_ota_url.py --write afterwards)
uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/20261204-011757
# then, on the Pi, point the stack back at the stock commands
ssh <PI_USER>@<PI_HOST> 'cd ~/stackchan-repo/deploy/pi && ./set-firmware.sh stock'
```

After the robot is set up, later builds go on with `--update` (no erase, Wi-Fi and the server URL stay), see section 9. `--restore` checks the backup's sha256 sidecar, that it is 16 MB with a bootloader and a valid partition table, writes all of it at 0x0, reads all of it back and compares; a timeout or USB error mid-way is reported as "NOT restored, retry". The plain esptool equivalent is `esptool --port /dev/ttyACM0 write-flash 0x0 <backup>/full-flash.bin`. The tool issues only get-security-info, flash-id, read-flash, write-flash, erase-flash and chip-id. Restoring a backup of Nous-Girl firmware needs `set-firmware.sh nous-girl`, a stock backup needs `stock`. If you forget, the 409 above makes the mismatch visible rather than silent.

## 7. Licensing

The tribute face and the Nous-Girl mouth header are **fan art of Nous Research's Nous-Girl character**, excluded from the MIT licence, for **personal non-commercial use only**; do not publish builds or images containing them. They stay in `~/stackchan-fw-build/`, outside this repository and outside nous-girl-stackchan. This repo contains only the tool list, the flash tool and this document, no art and no binaries. The firmware is MIT with third-party components under their own licences (see nous-girl `THIRD_PARTY_NOTICES.md`).

## 8. Tests

`tests/test_robot_firmware_flash.py` (fake 16 MB flash, fake esptool runner; includes restore returning the original bytes, and the `--update` mode: otadata slot decisions, assets skipped when equal, NVS untouched, failure and restore hints; `flash_firmware.py` is at 100% coverage), `tests/test_robot_firmware_tools.py` (this manifest and this document), `hermes-mcp/robot/tests/test_robot_profiles.py` (profile selection), `tests/test_device_command.py` (allow-list, ranges, 409), `tests/test_robot_firmware_wiring.py` and `tests/test_deploy_pi.py` (the one switch), `tests/test_focus_timer_endpoint.py` and `tests/test_focus_timer_firmware_patch.py` (section 10; the second one compiles and runs the C++ host test). Run with `make check`.

## 9. The "Hey Jenny" build and the no-erase update

The owner's robot is named Jenny, so she should wake to **"Hey Jenny"**. This is the same dj7 firmware with one change (the wake phrase), built from the scripts and patch in [`deploy/robot/nous-girl-build/`](../deploy/robot/nous-girl-build/README.md) (the README there covers the steps from a nous-girl checkout to the images). Nothing else differs from `tribute-run1`.

**The change** (`jenny-wake-word.patch`, 2 files):

* `custom_wake_word.cc`: the custom phrase on the existing `hg` / `ww_nous` switch is `hey jenny` plus the sound-alike `hey jeannie` (long e; Espressif's `multinet_g2p.py` gives different sounds for the two, `hd qfNm;` and `hd qmNm;`, so the second catches the other way of saying the name). Both are reported to the server as `Hey Jenny`. Spelled for MultiNet7's English G2P as in upstream `docs/WAKE-WORDS.md`. The key stays `ww_nous`, default on, so Hey Jenny is on by default and a saved switch keeps its value. Hey Jarvis (WakeNet9) and Sensitivity are unchanged.
* `hg_settings.cc`: Settings > Wake words shows "Hey Jenny" (and the, in this build hidden, barge-in help text says it too).
* Not tested on hardware: how reliably "hey jenny" wakes. It is 3 syllables, which the guide recommends, but the false-wake rate is unknown until it runs. If she wakes too easily set Sensitivity to Low; if she misses, High (Restart to apply).

**Toolchain** is the one in section 2 (ESP-IDF v6.1 `fff9895c...`, xtensa-esp-elf GCC 15.2.0, Python 3.14.10 in the IDF env). Same checked-in `sdkconfig` and `dependencies.lock` (sha256 unchanged after the build, `b3c4a5aa...fb7f0` and `1623e89d...97d80`). The image set was built by `build.sh` from an empty work directory (the dj7 tree copied from the nous-girl checkout, tribute overlay, patch applied, components downloaded), then `collect.sh`.

**Images** in `~/stackchan-fw-build/out/jenny-run1/` (`SHA256SUMS` sha256 `68419b533b12e5804cafe8494c5066cdd08db25cb95862ead2ed52f987d0234c`; pin it with `--expect-sums-sha256`):

| Region | Offset | Bytes | sha256 | vs `tribute-run1` |
|---|---|---|---|---|
| bootloader | 0x0 | 16736 | `600c8bddccd925cff9453bbc337c7cec4fa41cab865aa4b5e97e2584418d6574` | differs in 39 bytes (build time and the digests derived from it); not written by `--update` |
| partition table | 0x8000 | 3072 | `8d6c680f3fdaa917785f0b64c9b5a78a52cfc7477df5d3aea0eef8746d1b48c1` | identical |
| ota_data | 0xD000 | 8192 | `7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f` | identical |
| app `xiaozhi.bin` | 0x20000 | 5145232 | `f59aeb0fe459fc6a1bf0a3a41353bae43e6c1219ab1034fce72c110bd06600da` | **differs** (wake phrase; 16 bytes smaller) |
| assets `generated_assets.bin` | 0xB00000 | 4909299 | `c58e727b8aa40a48c93bbc569ca08d9bdaed001ae37a73373f6454fc54cea444` | identical |

Only the app differs in content, as expected: the wake phrase is C++ (the MultiNet model in the assets is the same, the phrases are handed to it at boot), so `--update` writes the app alone and finds the assets already on the robot. The binary holds `Hey Jenny` and no `Hey Nous-Girl`.

**Assets: a first draft build differed, why.** A first build, in a work tree made by copying the old build tree with `rsync`, gave an assets image with a different sha256 (`6871c22c...`) but the same size. The nine model files inside it (`wn9_jarvis_tts`, `mn7_en`, `fst`) were compared one by one and are byte-identical; only their order in the packed `srmodels` blob differed, because `scripts/build_default_assets.py` packs with an unsorted `os.walk`, so the result follows the directory order of the downloaded `managed_components`. The recorded build, from an empty directory through `build.sh`, reproduced the original assets byte for byte. So the assets sha depends on how `managed_components` was populated, not on the code: always flash the recorded set.

### Update the robot (no erase, keeps Wi-Fi and the server URL)

Robot on USB-C, nothing else using the port, her Pi stack unchanged (the server needs no change: the wake word text arrives as `Hey Jenny`).

```sh
cd ~/projects/stackchan/dotty-stackchan
# 1. read-only. Names the mode that applies, the boot slot, and what would be written
uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-run1 \
  --expect-sums-sha256 68419b533b12e5804cafe8494c5066cdd08db25cb95862ead2ed52f987d0234c
# 2. full verified backup, then app-only write, read-back, reboot
uv run --with esptool deploy/robot/flash_firmware.py --update --images ~/stackchan-fw-build/out/jenny-run1 \
  --expect-sums-sha256 68419b533b12e5804cafe8494c5066cdd08db25cb95862ead2ed52f987d0234c --backup-now
```

What `--update` does and refuses:

* Refuses unless the device partition table is `16m_hg36` (a stock robot needs `--write`) and `otadata`, read from the device, says the boot slot is `ota_0`. Blank otadata (a robot flashed with `--write`) means `ota_0`. It refuses anything it is unsure about: an `ota_1` slot, a corrupt or half-written otadata sector, equal or zero sequence numbers, an image state other than valid.
* Same backup gate as `--write` (`--backup-now`, or `--confirm-backup` with a backup of this robot).
* Writes the app at 0x20000, reads it back and compares. Writes the assets at 0xB00000 only when the device's copy is different. Never writes the bootloader, partition table, otadata or NVS, and after the writes it re-reads 0x9000-0x10000 (NVS, otadata, phy_init) and fails if a byte changed.
* Any failure after the first write stops with `REFUSED: ... Restore NOW: flash_firmware.py --restore <backup dir>`.
* `--plan` (and any refusal) leaves the robot in download mode with a dark screen: press its reset button or replug USB-C afterwards. This is normal and nothing was written.
* `--plan` states the mode: `update` on a `16m_hg36` robot, `first install` on a stock one. Do not use `--write` on a robot that is set up: it erases Wi-Fi and the server URL.

After the reboot she should show Settings > Wake words > "Hey Jenny" (on), and wake to "Hey Jenny" and "Hey Jarvis". Check `docker logs -f xiaozhi-esp32-server` for the wake word text.

### Rolling back the update

```sh
# back to the previous app: run the same update with the earlier image set (assets are identical, so only the app is written)
uv run --with esptool deploy/robot/flash_firmware.py --update --images ~/stackchan-fw-build/out/tribute-run1 \
  --expect-sums-sha256 6d9ae3c59a26c77db2c51ac1553741997daf5cf145016f8eca1dc7dcbc9eb95b --backup-now
# or put back the whole chip exactly as it was before the update (the backup the update printed)
uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/<timestamp>
```

`--restore` rewrites all 16 MB including NVS, so it brings back the Wi-Fi and server URL of the moment the backup was taken.


## 10. The focus timer on her screen (second patch, `jenny-timer-run2`)

The focus timer (dashboard Apps tab or "Hey Jenny, start a 25 minute focus timer") now shows on the robot and alerts at zero **even while she is idle**. It is a second patch, `focus-timer-overlay.patch`, applied by `build.sh` after `jenny-wake-word.patch`; the two touch different files and each applies cleanly to pristine dj7. **`jenny-timer-run1` crash-looped on the robot and was rolled back; `jenny-timer-run2` is the fix and is not yet tested on the robot.** Its logic is unit-tested on the host and its Pi endpoint is live and tested. See "The crash in run1" below, then the owner's list at the end of this section.

**The crash in run1 (what we saw, what we proved, what we infer)**

* **Symptom**: flashed with `--update`, the robot rebooted every 8 to 10 s from boot (`jenny-run1` had been stable: 90 s, 0 panics). Panics seen in three boots: `Core 1 panic'ed (InstrFetchProhibited)` with `PC 0x122, EXCVADDR 0x120` and a backtrace of only `EspTcp::ReceiveTask`, right after `HTTP connection closed`; and twice `Core 0 panic'ed (Interrupt wdt timeout on CPU0)` about 8.4 s after boot (after `Activation done` and AFE init), with core 1 spinning in `xPortEnterCriticalTimeout <- xQueueSemaphoreTake <- pthread_mutex_lock <- std::mutex::lock <- HttpClient::OnTcpDisconnected <- EspTcp::DoDisconnect <- EspTcp::ReceiveTask`.
* **Root cause (use-after-free in the overlay's HTTP use)**: the overlay polled with the ml307 `HttpClient`, created and destroyed on every poll by the overlay task. Each client has a `tcp_receive` helper task that calls back into the client (`OnTcpData`, `OnTcpDisconnected`, which locks the client's `mutex_`). The Pi answers and closes the connection (we asked for no keep-alive), so the receive task sees EOF and runs `DoDisconnect(false)` itself, which clears `EspTcp::connected_` first. The overlay task meanwhile has read the full body, calls `Close()` (`EspTcp::Disconnect()` returns at once because `connected_` is already false, so it does **not** wait for the receive task), and `Poll()` returns, destroying the `HttpClient` and its `EspTcp` while the receive task is still inside, or about to enter, the callbacks. The receive task then locks a mutex in freed memory, or calls a `std::function` that was zeroed (that is `PC 0x122`: a call through a null function pointer at offset 0x120). Every poll is a chance to lose that race, and the first poll comes a few seconds after boot.
* **Why the other panic looks different**: a core spinning on a garbage spinlock sits in `xPortEnterCriticalTimeout` with interrupts off. Core 0 then hit the interrupt watchdog while it needed core 1: in one boot it was in an NVS read during AFE init (`nvs ... esp_flash_read ... spi_flash_disable_interrupts_caches_and_other_cpu`, which has to stop the other core, and core 1 could not answer with interrupts off); in the other it was in LVGL's software blend. That second one is an inference (a stalled core 0 caught by the watchdog, not an LVGL bug); the LVGL frames are where core 0 happened to be, and the full-screen image blend is the normal Fairy-face redraw, not the badge. The decoded stacks (addr2line against the run1 ELF) and the raw logs are the evidence; there was no core dump.
* **What was ruled out**: the overlay's LVGL calls were all under `DisplayLockGuard` from the one overlay task (nothing outside the lock); no LVGL object exists until a timer runs, so at boot the top layer is untouched; the chime and LED hook run only on an alert; the first poll already ran after `Activation done`, so "too early in boot" made the crash fast but was not the defect. Internal SRAM was tight (`free=56511 min=1528 largest=19456` before the AFE create; the stable build is also low there), and run1 added a 6144-byte task stack plus a 4096-byte `tcp_receive` task and HTTP client buffers per poll, so it was not helping.
* **Fix in run2**: (1) **no ml307 `HttpClient` any more**: `Poll()` is a plain lwIP socket GET (`getaddrinfo`, non-blocking connect bounded by `select`, HTTP/1.0 + `Connection: close`, read to EOF with a 2.5 s receive timeout, 2 x 2.5 s total deadline), entirely in the overlay task, with no helper task and no callback, so there is nothing that can outlive the call; the request builder, URL splitter and reply splitter are in `hg_timer_logic.h` and host-tested (a truncated, chunked, non-200 or trailing-junk reply is rejected). (2) **Boot settle**: the task idles, touching no network, NVS, LVGL or audio, until the robot has been up 30 s (`kBootSettleMs`) **and** is idle; the uptime is checked first so `Application::GetInstance()` is not even touched while the board is being built. Activation (about 6 s) and the AFE / codec init (about 8.5 s) are long over by then. (3) The badge is raised to the foreground once at creation, not every second, so a per-second tick invalidates only the label and the bar. (4) The 4 KB helper task and the client buffers are gone. The overlay task stack stays 6144 bytes in internal RAM on purpose: it reads and writes NVS, a flash operation disables the cache, and a PSRAM stack would be unreachable then. It logs its stack high-water mark when it starts.
* **Confidence**: high that the race is a real defect and is what the three captured stacks show; it is a code-level diagnosis from the stacks and the library source, not a reproduction (nothing was flashed to prove it). The fix removes the racing code rather than patching around it. If run2 still panics, the cause is something else and the first suspect becomes internal SRAM exhaustion.

**How it works**

* **Pi side**: `GET http://<PI_IP>:8003/xiaozhi/apps/focus-timer` (in the patched `http_server.py`). Read-only and cheap: it reads the timer's JSON file once and answers `{"state","remaining_s","duration_s","rev","id","label","finished_ago_s"}`, nothing else. A missing, unreadable, oversized or odd file answers `idle` (200), never an error. A timer that is over but not yet marked by the dashboard's watcher is reported `finished` in memory only. **It never writes**: the xiaozhi container runs as root and the state file belongs to the host user, so any write there (the atomic replace, the lock file) could leave a root-owned file the dashboard and Hermes cannot replace; a test pins that a request leaves the state directory byte-for-byte unchanged, also in a read-only directory.
* **Who may ask**: a well-formed `Device-Id` header (the robot sends her MAC, as to the OTA route); a missing or malformed one is 400. If you configured `server.auth` with `allowed_devices`, the id must be on that list (403 otherwise). It is not a secret: the answer is a countdown and a label of 40 characters on a LAN-only, plain-HTTP port, the same exposure as the OTA route next to it. It is not behind the admin token because the robot has no secret to send (there is none in her NVS, and putting one there is a write to the robot).
* **Robot side**: a priority-1 task starts working 30 s after boot (and only while she is idle), then polls about every 5 s **while she is idle** (never during a conversation, so it cannot compete with audio or the wake word; 2.5 s timeout, one small HTTP/1.0 request on a plain socket, no keep-alive). In the last 10 s of a countdown it polls every second to catch a stop or the end; after a failure it backs off 10, 20, 40, 60 s. The countdown itself runs on her own clock between polls, so it keeps ticking if the Pi is briefly unreachable. **The server is derived, never hard-coded**: the base URL is her saved `wifi.ota_url` (`http://<PI_IP>:8003/xiaozhi/ota/` becomes `http://<PI_IP>:8003`), re-read every 30 s. Only plain `http://host[:port]` is accepted: no URL, the stock `https://` cloud default, or anything odd means she shows nothing and sends nothing.
* **On screen**: a small badge in the top-left corner (`24:37`, `1:05:09` over an hour) with a shrinking bar for the time left, on LVGL's top layer so it sits over both faces. That corner is empty in the girl face (white background, hair and headband start further in) and in the classic face (eyes and mouth are centred and lower). It steps aside while Settings is open.
* **At zero** (local, on the robot): a "Time's up" card in the middle (with the label, else "Your focus timer is done"), the `success` chime up to three times 4 s apart (only while she is idle, never over a conversation), and her 12 LEDs pulse orange. A tap hides the card, stops the chimes and gives the LEDs back to their state colours (the tap does nothing else); otherwise it hides after 20 s. Side effect to know: the LED hand-back is "normal", so a colour you had set by voice is reset.
* **Alert exactly once**: keyed on `id` (the timer's start time, whole epoch seconds), **not on `rev`**. `rev` changes on every save, and a finished timer is saved three times (settled, claimed by the watcher, outcome recorded: we saw `rev` go 19 to 22 in three seconds), so a `rev` key would alert up to three times. The last alerted `id` is kept in her NVS (`hg/tm_alert`, one small write per alert), so a reboot cannot repeat it. A timer that ended more than 2 minutes ago when she first hears of it (she was off, the Pi was down) is not alerted. Edge: if the Pi's state file is deleted and a new timer is started in the same second as the old one, the new alert is skipped; otherwise ids differ.
* **Tap-to-stop was not built.** It would need a write endpoint on a port that has no authentication for the robot, and the owner's rule is no unauthenticated LAN writes. The only secure channel to her is the NVS, whose write is the owner's flash step; a per-device key would also need the root-owned xiaozhi container to write the state file (or call the dashboard), which is the ownership problem above. Stop by voice ("stop the timer") or from the phone, which updates her screen within 5 s.
* **Spoken "your timer is done" was not built.** The firmware can start a conversation with a text (`WakeWordInvoke`), but the server treats that text as something the person said and sends it to the language model: the wording is not fixed, it can start tools, and it leaves the microphone open, and this cannot be tried without flashing. The dashboard's watcher still speaks it through `say` whenever she happens to be in a conversation. Chime, card and LEDs are the idle alert. A follow-up could add a fixed-text server route that the robot opens after the chime.

**Images** in `~/stackchan-fw-build/out/jenny-timer-run2/` (built by `build.sh` from an empty work directory, `work-timer2`, then `collect.sh`; same toolchain as section 9, `sdkconfig` and `dependencies.lock` unchanged; `SHA256SUMS` sha256 `e7e149d8a1de6fa12ab493f68fa63e50a06cfe6b25aa857534b1727c1948f300`). `jenny-timer-run1` (`SHA256SUMS` `968aaa1f...8418`) is the crashing build: do not flash it.

| Region | Offset | Bytes | sha256 | vs `jenny-run1` |
|---|---|---|---|---|
| bootloader | 0x0 | 16736 | `0d9a36b99b7fae398f93006fe668bd507224e45858d4558a08d1bf1f825efde8` | differs (build time, as before); not written by `--update` |
| partition table | 0x8000 | 3072 | `8d6c680f3fdaa917785f0b64c9b5a78a52cfc7477df5d3aea0eef8746d1b48c1` | identical |
| ota_data | 0xD000 | 8192 | `7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f` | identical |
| app `xiaozhi.bin` | 0x20000 | 5152768 | `b648fc0a357255d9c6a8c9ce0c9ea7e4652a721b94b8f0565dbdef8b30eceaf1` | **differs** (the overlay; 7536 bytes larger than `jenny-run1`) |
| assets `generated_assets.bin` | 0xB00000 | 4909299 | `c58e727b8aa40a48c93bbc569ca08d9bdaed001ae37a73373f6454fc54cea444` | identical |

The assets are byte-identical to the Jenny build because the overlay is C++ only (no new sound, picture or model: the chime is the existing `success.ogg`, the badge is drawn by LVGL), so `--update` writes the app alone and finds the assets already on the robot. `flash_firmware.py --plan` against this set reports exactly that (mode `update`, one region written, `nothing is written until you run --update`).

**Update flash (owner, on their go)**, same procedure and guards as section 9, robot on USB-C:

```sh
cd ~/projects/stackchan/dotty-stackchan
uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-timer-run2 \
  --expect-sums-sha256 e7e149d8a1de6fa12ab493f68fa63e50a06cfe6b25aa857534b1727c1948f300
uv run --with esptool deploy/robot/flash_firmware.py --update --images ~/stackchan-fw-build/out/jenny-timer-run2 \
  --expect-sums-sha256 e7e149d8a1de6fa12ab493f68fa63e50a06cfe6b25aa857534b1727c1948f300 --backup-now
```

Roll back with the same `--update` and `jenny-run1` (`--expect-sums-sha256 68419b533b12e5804cafe8494c5066cdd08db25cb95862ead2ed52f987d0234c`).

**Check after flashing** (the on-robot behaviour is unverified). First stability, on the serial log (read-only): no `Guru Meditation` in 120 s; the line `HgTimer: boot settled, overlay running` appears about 30 s after boot, never before the `AudioCodec: Set output enable` and AFE lines; no reboot loop. Then: start a 1 minute timer on the phone; within about 5 s the badge `1:00` appears top-left and counts down; at zero the card, chime and LEDs fire once; tap hides them; `docker logs xiaozhi-esp32-server` shows her `GET /xiaozhi/apps/focus-timer` every ~5 s; unplug nothing, but stop the Pi stack for 30 s while a timer runs and the badge keeps counting. If the badge sits badly on a face you use, move `lv_obj_set_pos(g_badge, 4, 4)` in `hg_timer_overlay.cc` and rebuild.

**Host test**: `deploy/robot/nous-girl-build/host-tests/test_hg_timer.cc` tests `hg_timer_logic.h` (URL derivation, reply parser, clock text, the countdown / alert-once / reboot / stop / backoff logic) with g++ and the address and undefined-behaviour sanitizers; `tests/test_focus_timer_firmware_patch.py` extracts that header from the patch itself and runs it, so the tested code is the built code. The reply splitter, request builder, URL splitter and boot-settle rule are tested there too. The LVGL, socket and task glue (`hg_timer_overlay.cc`) is compiled into the firmware but can only be exercised on the robot.
