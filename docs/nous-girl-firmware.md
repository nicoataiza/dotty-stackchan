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
| Device tools | 11 (`self.robot.*`, volume, brightness, theme, photo, status) | 51 (`self.led.*`, `self.servo.*`, `self.face.*`, SD card, dance, DJ, ...), see section 3 |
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

**Device tools: 52 tools, all the non-user-only tools registered on the CoreS3 board** (50 in dj7, plus `self.camera.stream` from our `camera-stream.patch` and `self.wifi.add_network` from our `wifi-add.patch`). Extracted from the source with a one-off script (Property types, ranges, defaults, comments stripped) into `docs/nous-girl-firmware-tools.json`, the same shape as `docs/stock-firmware-tools.json`. After the flash, `deploy/pi/capture_tools.py --out <file>` captures the live list; diff it against this one. The `self.led.*`, `self.servo.*` and `self.sensor.*` groups register only when that hardware initialises, so a live list can be shorter.

| Tool | Parameters | Used by the Pi stack |
|---|---|---|
| `self.audio_speaker.set_volume` | volume:integer 0..100 (req) | - |
| `self.camera.follow_faces` | enabled:boolean (req) | - |
| `self.camera.stream` | on:boolean (req); seconds:integer 10..600 =`300`; end_chat:boolean =`false` | `robot_camera` (route `mcp-call`); only with `camera-stream.patch` |
| `self.wifi.add_network` | ssid:string (req); password:string (req) | add-only: saves a network to her list (refuses the current network, a full list, bad input); only with `wifi-add.patch` |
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
* **Tap-to-stop was not built in run2.** It needed an authenticated write path and a way for the root-owned xiaozhi container to write a file owned by the host user; both are built for run3, see section 11. In run1 and run2, stop by voice ("stop the timer") or from the phone, which updates her screen within 5 s.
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

## 11. Settings > Focus timer: starting and stopping the timer from her own screen (third patch, `jenny-timer-run3`)

Her Settings gets a **Focus timer** tile: **5, 15, 25, 50 min** and **Stop**, with the shared timer's state ("Running: 24:37 left", "No timer running") and the outcome of the last press ("Started 25 min", "Pi unreachable", "Not authorised: restart me"). The phone, voice and the robot all change the one state file, so they stay in sync: a press updates her own badge at once from the Pi's reply, the phone within a second, and a start from the phone shows on her within about 5 s. It is a third patch, `focus-timer-menu.patch`, applied by `build.sh` after the other two (`--no-menu-patch` gives `jenny-timer-run2` back). Pi-side changes are backward compatible: the robot on run2 ignores the new OTA field and keeps working. **Not yet flashed or verified on the robot.**

**Why a key, and why this one.** The owner's rule: no unauthenticated writes from the LAN. The robot has no secret today, and a per-robot secret must reach her without a flash step per robot. Chosen: a per-device key derived by the Pi, `key = HMAC-SHA256(DOTTY_APPS_SECRET, "stackchan-apps/focus-timer/v1|" + lower-case device id)` (64 hex characters; the label separates it from any other use of the secret). Nothing is stored per robot, a key opens exactly one device id, and rotating the one secret rotates every key. Alternatives rejected: one shared password typed into her Settings (a typing step, and one key for every robot); a random key per robot stored on the Pi (state to keep and lose); a signed time-limited token (she has no trustworthy clock before the first OTA, and it needs the same delivery channel anyway).

**Provisioning: the key rides in the OTA reply she already fetches at every boot**, as `"apps": {"token": "<key>"}`. Her `ota.cc` stores it in NVS `hg/apps_tok` (only when it is exactly 64 hex digits and different from what is stored, so there is no flash write per boot; a reply without the field leaves the stored key alone; it is never logged). The Pi issues it only when all of these hold (`apps_section` in `custom-providers/xiaozhi-patches/robot_apps.py`): the secret is set (32+ characters); the `Device-Id` is well formed and, if you configured `server.auth.allowed_devices`, on that list; the caller's address is private, loopback or link-local (a port forward from the internet gets none); and the request carries **no** `Origin` and no `Sec-Fetch-Site` header. The last rule matters: the OTA route replies with `Access-Control-Allow-Origin: *` and allows the `device-id` header, so without it any web page open in a browser on your network could `fetch` the OTA URL with a made-up Device-Id and read the key out of the reply. A browser always sends `Origin` on such a request and a page cannot remove it; her firmware sends neither. A failure while building the field is caught and logged without the secret, so it can never cost her the rest of the OTA reply (which she needs to boot).

**Exposure, stated plainly.** OTA is plain HTTP on the LAN, the same as the WebSocket token. Anyone already on the network who can make up her `Device-Id` (her MAC address, which every frame she sends exposes) can ask OTA for her key and then start or stop the timer. No practical gate stops that: the id is public on the LAN, a "device seen before" rule is satisfied by copying the MAC, and a secret in her NVS would need a flash step per robot (the secret never leaves the Pi). Pinning the first robot that asks would add only "must know the MAC". So the protection is against blind and drive-by writes: other devices guessing the route, a key for one robot used as another, web pages, the internet, a leaked log (the key is in none). What an on-LAN attacker gains is bounded by the write route (below): start or stop one timer, at most 10 times a minute. If that is not acceptable, isolate the robot and the Pi on their own network segment, or set `allowed_devices`. Rotating: change `DOTTY_APPS_SECRET` (any 32+ characters), restart xiaozhi, and each robot takes the new key at her next boot; until then a press says "Not authorised: restart me".

**The write route** (`POST /xiaozhi/apps/focus-timer`, same URL as the poll; `FocusWriter` in `robot_apps.py`): `Device-Id` plus `Authorization: Bearer <key>`; the key is compared in constant time (`hmac.compare_digest` on bytes, so a non-ASCII header is a clean 401); the body is at most 256 bytes (413 beyond, with or without a `Content-Length`) and must be exactly `{"action":"start","minutes":N}` with `N` a whole number 1 to 180, or `{"action":"stop"}`: unknown keys, floats, strings, booleans and `minutes` on a stop are 400; **10 authenticated writes per minute per device** (429), and **10 failed key attempts per minute per caller address** (429, counted before the key is compared; failures are not counted against the device id, so someone spoofing her id with wrong keys cannot use up her real allowance); a request with a browser `Origin` is 403 even with a valid key (a bearer header would already force a CORS preflight that no route answers; this is belt and braces); with no secret set the route answers 503. Success replies with the same snapshot as the GET, so the robot's parser is the same and the badge updates at once. The lock wait (up to 5 s) runs in a thread, never on the event loop, so a busy lock cannot stall the voice server (a test holds the lock and checks a concurrent GET still answers in time). Refusals log the device id and never the key.

**Ownership: write in-process and hand the files over, rather than delegate to the dashboard.** xiaozhi runs as root; the state directory is the Pi user's. Delegating (xiaozhi asks the dashboard container to write) would need a second authenticated channel in the other direction, would make the robot's button depend on the dashboard profile being up, and would leave two write paths to keep identical. Instead the POST uses the same `FocusTimer` as phone and voice (one lock file shared across the containers, one atomic replace, one set of bounds), constructed with `adopt_dir_owner=True`: when the process is really root and the directory is not root's, it `fchown`s the lock and the temp file to the directory's owner (uid and gid read from the directory) and sets mode 0600 **on the descriptors, before the replace**, so the owner never sees a file it cannot replace and a swapped symlink cannot redirect the call; the lock is opened `O_NOFOLLOW`. If the `fchown` is refused (no `CAP_CHOWN`) the write fails with a 503 rather than leaving a root-owned file. Tests assert the `fchown` calls with the directory owner's ids, 0600 on both files, a loose existing lock tightened to 0600, no chown when not root or when the directory is root's, and cleanup of the temp file on a failed chown; the same is checked live on the Pi after deploy (section below). The container mounts `hermes-mcp/apps` read-only for this and `PYTHONPATH` gains `/opt/stackchan/apps`; the import is lazy, so a missing mount makes the write a 503, never a failed xiaozhi start.

**Robot side, and the crash lessons that still hold.** Nothing new runs before the 30 s boot settle; the overlay task is still the **only** network user, and every LVGL object it makes is still under `DisplayLockGuard`. The Settings tap runs in the LVGL task and calls only `hg_timer::Request(cmd)`, which stores one command in a mutex-guarded slot (a newer press replaces an older one) and wakes the overlay task: no socket, no NVS, no blocking. The task sends it only while she is idle (a press made mid-conversation, for example after "open settings" by voice, waits up to 8 s, then says "Busy: try again"), with the same plain lwIP socket code the poll uses (now one shared `Exchange()`; no ml307 `HttpClient`). It reads the key from NVS at send time, builds the request (refused without a valid 64-hex key, device id and body), wipes its copy, and classifies the reply (`ok`, `Not authorised`, `Too fast`, `The Pi refused that`, `The Pi had an error`, `Pi unreachable`, `No key yet: restart me`, `No server set`). On success the reply goes through the same `Tracker` as a poll, so the badge appears or disappears immediately. The page's two text lines follow the overlay once a second through an LVGL timer that is deleted with the page (so no callback outlives it). The task stack grows from 6144 to 7168 bytes (internal RAM); it logs its stack high-water mark at boot and on every press.

**What the owner does: nothing.** `install.sh` (or `render_config.py --init-env`) generates `DOTTY_APPS_SECRET` into `deploy/pi/.env` (mode 600) if it is missing, including on an existing install; recreate xiaozhi (`docker compose up -d --build` in `deploy/pi`); flash `jenny-timer-run3` with `--update` when ready; she gets her key at that boot's OTA call. A robot that has never had OTA reach the Pi shows "No key yet: restart me" on a press.

**Tests.** Python (`tests/test_robot_apps_write.py`, `test_robot_apps_presence.py`, the deploy and endpoint tests, `hermes-mcp/apps/tests`): key derivation and per-device separation, the OTA field (issued, refused for public callers, browsers, bad ids and allowlist misses, absent when off, never costs the reply, never logged), every auth failure, bounds, both rate limiters, effects on the shared timer, ownership, and that no response or log line contains the secret or a key. C++ (`host-tests/test_hg_timer_menu.cc`, run by `tests/test_focus_timer_menu_patch.py` with the sanitizers): request builder, reply splitter, status classes, texts, the slot, and a reply driving the tracker. The patch's safety rules are asserted on its text (the tap callback has no network, NVS or task code; `Request()` only stores and wakes; one `Send()` call site, only while idle; no log line takes the key); with `NOUS_GIRL_CHECKOUT` set, a test proves all three patches apply cleanly to pristine dj7 through `build.sh`.

**Images**: `~/stackchan-fw-build/out/jenny-timer-run3/` (built by `build.sh` from an empty work directory, `work-menu3`, all three patches applied to a fresh copy of pristine dj7 with no fuzz or rejects, then `collect.sh`; same toolchain as section 9, ESP-IDF v6.1, `sdkconfig` and `dependencies.lock` unchanged; the 2449-step build had no warning from the changed files). `SHA256SUMS` sha256 `e2f26925ff949388bcfa592d236e3560b380960d328923473d3224fabced0fd6`.

| Region | Offset | Bytes | sha256 | vs `jenny-timer-run2` |
|---|---|---|---|---|
| bootloader | 0x0 | 16736 | `7e3563c511d68a4fdfb83e5802a73468a81567e55821725a936147650f41fb3e` | differs (build time, as before); not written by `--update` |
| partition table | 0x8000 | 3072 | `8d6c680f3fdaa917785f0b64c9b5a78a52cfc7477df5d3aea0eef8746d1b48c1` | identical |
| ota_data | 0xD000 | 8192 | `7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f` | identical |
| app `xiaozhi.bin` | 0x20000 | 5157200 | `2fd5c53a870fa09c0271c7ca51c1eab144215574b1a280bbceb57c1bd4b88aa4` | **differs** (the menu; 4432 bytes larger than run2) |
| assets `generated_assets.bin` | 0xB00000 | 4909299 | `c58e727b8aa40a48c93bbc569ca08d9bdaed001ae37a73373f6454fc54cea444` | identical |

C++ only again, so `--update` writes the app alone. Update flash (owner, on their go; robot on USB-C), same guards as sections 9 and 10:

```sh
uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-timer-run3 \
  --expect-sums-sha256 e2f26925ff949388bcfa592d236e3560b380960d328923473d3224fabced0fd6
uv run --with esptool deploy/robot/flash_firmware.py --update --images ~/stackchan-fw-build/out/jenny-timer-run3 \
  --expect-sums-sha256 e2f26925ff949388bcfa592d236e3560b380960d328923473d3224fabced0fd6 --backup-now
```

Roll back with the same `--update` and `jenny-timer-run2` (`--expect-sums-sha256 e7e149d8a1de6fa12ab493f68fa63e50a06cfe6b25aa857534b1727c1948f300`).

**Check after flashing** (read the serial log read-only; nothing here needs a write). Stability first, in this order: no `Guru Meditation` and no reboot in 120 s; `HgTimer: boot settled, overlay running (stack high water N bytes free)` about 30 s after boot (N is the baseline for the 7168-byte stack; it must stay well above 0 after presses too, see below); the OTA call logs `stored a new focus-timer key` once on the first boot with the Pi (and not again on later boots). On the Pi `docker logs xiaozhi-esp32-server` shows `apps key issued` for her each boot. Then: Settings > Focus timer opens and closes without a crash, with the status line showing the phone's timer within a second; press **5 min**: the badge `5:00` appears at once, the phone shows it within a second, the log shows `HgTimer: settings press start: Done (stack high water ...)` and the Pi `focus-timer start from the robot`; press **Stop**: the badge goes, the phone shows stopped; stop the Pi stack and press 15 min: "Pi unreachable" within about 6 s and no crash; say "Hey Jenny, open settings" then press during the reply: "Busy: try again" or it sends once she is idle. Watch the Pi: `ls -ln deploy/pi/data/state` must show `focus-timer.json` and its `.lock` owned by the Pi user, mode 600, after a robot press. Roll back with `--update` and `jenny-timer-run2` if anything above fails.

## 12. Settings > Flashcards: choosing the study deck from her own screen (fourth patch, `jenny-anki-run1`)

Her Settings gets a **Flashcards** tile: the decks with their due counts in a scrollable list (about 45 fit comfortably, up to 100 rows are drawn), the current study deck ticked and in green, **Refresh** and **Clear pick** buttons and the outcome of the last press ("Done", "List changed: pick again", "Pi unreachable"). A tap on a row makes it the deck Jenny reviews when you say "let's review my flashcards" with no deck; the phone dashboard and voice change the same pick (`anki-study.json`). A start-review button is deliberately not included: `WakeWordInvoke` only sends text as a `listen/detect` and what the server does with it is unverified on hardware.

**Routes (xiaozhi, :8003, `robot_apps.py` `AnkiDeckApi`).** `GET /xiaozhi/apps/anki-decks` returns `{"sel","age_s","decks":[{"n","d"}]}` and `POST /xiaozhi/apps/anki-deck` with `{"deck":"<name>"}` (or `null` to clear) returns the same object. Both need `Device-Id` plus `Authorization: Bearer <per-device key>`, the same key as the focus timer (deck names are personal data, so even the read is authenticated). Browser requests (Origin / Sec-Fetch-Site) are refused with 403, failures are rate limited per caller, reads (30/min) and writes are limited per device, a body over 512 bytes is 413, a name not in the snapshot is 409 (the robot reloads the list and says "List changed: pick again"), 503 when the state file is not mounted or busy. Writes run in-process and hand the files to the state directory's owner, as the timer does. Names, keys and bodies are never logged.

**Robot side and the stability rules.** Nothing runs before the 30 s boot settle. The list is fetched **only while the page is open**, by the existing overlay task over its plain lwIP socket (`Exchange()` with a larger reply bound; never the ml307 `HttpClient`), only while she is idle; the page's taps and timer call only `hg_timer::RequestDecks(cmd)` (stores one command in a mutex-guarded slot, wakes the task) and `DeckSnapshot()`. The reply is bounded (24 KB, 120 decks, 330 bytes per raw name) and parsed without recursion by `hg_anki_logic.h`; the buffer is one block reserved up front (PSRAM, being over 1 KB). The list is a `shared_ptr` that is dropped when the page closes. Every LVGL change is under the display lock; the rows share one bubbling click callback on the list container instead of a closure per row; a redraw keeps the scroll position. The overlay task's 7168-byte stack is unchanged and its free-stack high-water mark is logged on every deck exchange (`flashcards load|pick: ... stack high water N bytes free`).

**Showing names.** Her font has printable ASCII only. A deck name `Garden::Herbs::Basil` shows as **Basil** with the hint `Garden/Herbs`; emoji and CJK are dropped, Latin-1 accents are folded (e -> e), `\:` shows as `:`, long names are cut with "...", and a name with nothing displayable is "Deck N". The full name is kept untouched (the JSON token as the Pi sent it) and sent back byte for byte on a tap.

**Tests.** `deploy/robot/nous-girl-build/host-tests/test_hg_anki.cc` (parser, bounds, 3000 mutated replies, shortening, emoji and accent handling, requests, outcomes, slot) under ASan and UBSan, extracted from the patch by `tests/test_anki_deck_menu_patch.py`, which also checks the shape and safety rules and (with `NOUS_GIRL_CHECKOUT`) that all four patches apply to pristine dj7. Python: `tests/test_robot_apps_anki.py`, `tests/test_dashboard_pi_flashcards.py`, `hermes-mcp/apps/tests/test_anki_study.py`, `hermes-mcp/anki/tests/test_anki_picker.py`.

**Images**: `~/stackchan-fw-build/out/jenny-anki-run1/` (built by `build.sh` from an empty work directory, `work-anki1`, all four patches applied to a fresh copy of pristine dj7 with no fuzz or rejects, then `collect.sh`; ESP-IDF v6.1; `sdkconfig` and `dependencies.lock` byte-identical to pristine; 2449 steps, no warning from the changed files; `xiaozhi.bin` 0x4ed3c0 bytes, 9% of the app partition free). Not flashed by the build. `SHA256SUMS` sha256 `849253bc6a6c2a4bc27e2284d725a2c8437334906c905b47f1b8f7b2b13165b2`; `xiaozhi.bin` `1c26a12f2e52019b2bc73c9df97c9b8ff0bcda45b610da371e92ab2b68c5e5d7`, `generated_assets.bin` `c58e727b8aa40a48c93bbc569ca08d9bdaed001ae37a73373f6454fc54cea444`.

**After flashing, check the serial log for**: `boot settled, overlay running`, then on opening Flashcards `flashcards load: Done (stack high water N bytes free)` with N comfortably above 1000, and on each pick `flashcards pick: Done`; no reboot loop. Flash with the section 11 commands, pointing `--images` at `jenny-anki-run1`.

## 13. Why she feels sluggish: what was measured, what changed (`jenny-perf-run1`), and the measurement build (`jenny-diag-run1`)

**Owner report (2026-12-05):** "the screen and OS feel kinda sluggish now", asked as a hardware question, not a Pi one. The robot was **not** touched for this work (no serial port opened, nothing flashed); the evidence is the sdkconfig and the code of the built tree, the serial logs the orchestrator captured, and pings from the LAN. **Where it sits: in Nous-Girl's base, not in our four patches.** Our patches add nothing to the screen's path (the badge lives on `lv_layer_top()` and exists only while a timer runs, `Render()` returns before taking the display lock when there is nothing to draw, the poll holds no lock across network I/O, the Settings pages' LVGL timers die with their page); their one real cost is **7 KB of internal SRAM** (the overlay task's 7168-byte stack; its measured peak is 2.8 KB), which moved the boot-time internal low-water mark from 12.4 KB (`jenny-timer-run1`) to 4.8 KB (`jenny-anki-run1`). That is a boot margin, not a speed problem: idle free internal SRAM is a steady 60-68 KB, and the 4836-byte minimum is already reached before the wake-word engine starts (`Before AFE create: free=59803 min=4836`) and never moves again.

**Findings, ranked** (expected effect on what she feels, then evidence). "Measured" means a number from a log or a ping; "static" means read from the code and `sdkconfig`, to be confirmed by the measurement build.

| # | Finding | Evidence | Status |
|---|---|---|---|
| 1 | **Core 1 is saturated by the wake-word DSP and the screen is the lowest-priority thing on core 0.** `audio_afe` (priority 3, pinned to core 1) runs MultiNet7 + VAD flat out; the board author moved LVGL to core 0 at priority **1**, below `audio_input` (8), `opus_codec` (5), `audio_output` (4) and `sens_poll` (3) | `audio_service.cc` and `afe_audio_engine.cc` comments ("core 1 is saturated"); `lcd_display.cc` `task_priority = 1, task_affinity = 0`; **measured:** `task_wdt: IDLE1 (CPU 1) did not reset the watchdog ... CPU 1: audio_afe` twice in the 280 s capture (103 s and 178 s), i.e. core 1 had no idle time for 10 s | base design; CPU split to be measured |
| 2 | **Touch to pixels waits in four quantised steps before any drawing starts**: the board's touch poll (20 ms `esp_timer`), LVGL's input-read timer and refresh timer (both `LV_DEF_REFR_PERIOD` = 33 ms), and a 100 Hz FreeRTOS tick under LVGL's sleep | `m5stack_core_s3.cc` `esp_timer_start_periodic(touchpad_timer_, 20 * 1000)`; `sdkconfig` `CONFIG_LV_DEF_REFR_PERIOD=33`, `CONFIG_FREERTOS_HZ=100`; `esp_lvgl_port.c` `xEventGroupWaitBits(..., pdMS_TO_TICKS(delay))` | **fixed in part** (refresh and read period 16 ms) |
| 3 | **One 320x20 strip, single buffer, and LVGL spins while the SPI DMA runs.** Render of strip k+1 cannot start until strip k has been sent (a full-screen redraw is at least 31 ms of SPI at 40 MHz, serialised with the CPU render), and LVGL waits with `while (disp->flushing);` because `esp_lvgl_port` sets no flush-wait callback, so it burns its slice and holds the display lock meanwhile | `lcd_display.cc` `.buffer_size = width_ * 20, .double_buffer = false`; LVGL `lv_refr.c` `wait_for_flushing()`; `io_config.pclk_hz = 40 MHz` | **deferred** until the flush-wait share is measured |
| 4 | **LVGL's software renderer is compiled `-Os`**, and LVGL 9.5.0 has no Xtensa assembly blend (esp_lvgl_port's SIMD files only apply to LVGL 9.1) | `CONFIG_COMPILER_OPTIMIZATION_SIZE=y`; `CONFIG_LV_USE_DRAW_SW_ASM=0`; `esp_lvgl_port/CMakeLists.txt` "only for 9.1.0 <= LVGL < 9.2.0" | **fixed** (LVGL only, `-O2`) |
| 5 | **Wi-Fi modem sleep when idle**: `MAX_MODEM`, listen interval 10 beacons. A packet that arrives while she is idle waits for the next wake | **measured:** ping from the LAN to her while idle: 15 pings at 2 s spacing average **109 ms, maximum 404 ms**, versus 1.9 ms to the router; 20 pings at 0.5 s spacing average 51 ms, maximum 283 ms. Mitigated already: she switches to `PERFORMANCE` (no power save) as soon as a conversation starts (`WifiStation: Setting WiFi power save level: PERFORMANCE`), before the connect, so conversations are not affected | **deferred** (power versus latency is the owner's call) |
| 6 | **Conversation start waits about 1.0 s for the server's hello**, every time: 0.99 s, 1.04 s, 1.04 s between "WebSocket handshake done" and "Session ID" in three sessions | `websocket_protocol.cc` is event driven (no delay on the robot's side); from a PC the same server's hello took between 3 ms and 1.1 s | Pi side (not hardware); flagged |
| 7 | **TTS arrives paced at real time** (`playback: 50 chunks, 3000 ms audio in 3000 ms`) and is resampled 16 kHz to 24 kHz on the robot (`Server sample rate 16000 does not match device output sample rate 24000`) | `live13` log | Pi side and base; flagged |

**Checked and not a cause:** CPU 240 MHz; flash really runs `qio` at 80 MHz (`spi_flash: flash io: qio`; the `dio` in the image header is only what the ROM reads first); PSRAM 8 MB quad at 80 MHz (the CoreS3's part); the GIF faces (12 faces, 320x240, frame delays 90 ms to 2.4 s, so at most about 11 full-screen redraws a second, mostly far fewer); the `SystemInfo` and gesture log lines (UART at 115200 is a busy wait, but a line is at most about 7 ms and they are seconds apart); the sleep timer (`PowerSaveTimer`: 300 s, only while discharging, and power management is not enabled in the build); the overlay's poll (a plain socket every 5 s, no display lock, timeouts 2.5 s, priority 1 and asleep almost always). **Not touched on purpose:** the 40 MHz SPI clock (a higher one is outside the ILI9342 panel's rating, not the ESP32-S3's), any audio or wake-word setting, the CPU clock.

**What `perf-tune.patch` changed in round 1 (superseded by the round-2 subsection below: both items were measured to buy nothing and were removed)** (applied last by default; `build.sh --no-perf-patch` leaves it out; it edits build configuration only, no C++):

1. `CONFIG_LV_DEF_REFR_PERIOD` 33 to 16 (`sdkconfig`, and `sdkconfig.defaults.cores3-k151` for a fresh checkout). Both LVGL's input read and its refresh timer run on this period, so the wait before a touch is read and before a changed screen is drawn halves (finding 2; the touch poll and tick are unchanged). The cost is a lighter-than-1% extra wake-up on core 0; nothing is drawn more often than something changes.
2. LVGL only is built `-O2` (`target_compile_options` on `lvgl__lvgl` in the top `CMakeLists.txt`; everything else stays `-Os`). Every pixel the screen shows goes through that code (finding 4). Cost: `xiaozhi.bin` grows 83,792 bytes (1.6%), 8% of the app slot stays free. A project-wide `-O2` was rejected for size (the image is 91% of its slot).

**Revert:** build with `--no-perf-patch`, or flash `jenny-anki-run1` again (the images differ only in the app, so `flash_firmware.py --update` writes the app alone). To drop one item, delete its line (the refresh value in `sdkconfig` goes back to `33`; the three `CMakeLists.txt` lines).

**What is deferred, and what decides it** (nothing below is in the build; each needs the numbers from `jenny-diag-run1`):

| Candidate | Decide when the capture shows | Why not now |
|---|---|---|
| Two 10-row draw buffers (same 12.8 KB of internal SRAM, so no extra RAM) or a yielding flush wait | `flush-wait` is more than about 30% of the refresh time | halves the strip height, so the object tree is walked twice as often; may cost as much as it saves |
| LVGL priority 1 to 2 or 3 (still below all audio tasks) | `cpu0` near 100% with `taskLVGL` low, or the priority-1 probe often more than 50 ms late | the author lowered it on purpose in v3.3 so TTS decoding keeps up; needs the audio numbers beside it |
| `CONFIG_FREERTOS_HZ` 100 to 1000 | the probe's lateness averages above about 8 ms with `cpu0` not saturated | system-wide timing change; other S3 boards in the tree do not use it |
| Idle Wi-Fi power save `MAX_MODEM` to `MIN_MODEM` or off | the owner wants dashboard / push latency over battery life | the robot is on USB power most of the time, but it is a behaviour choice |
| Shrink the overlay task's stack (7168 to about 4096) | a second boot with a low `min` is seen | gives back 3 KB of boot margin; touches the crash-loop-sensitive task |

**The measurement build** (`diag-measure.patch`, `build.sh --diag`; never applied by default; it only reads): 25 s after boot a priority-1 task on core 0 (4 KB internal stack, created after the wake-word start so it never joins the boot SRAM squeeze) logs, every 10 s, on the `HgDiag` tag:

* `cpu0 busy N% | taskLVGL x audio_input y ...` and `cpu1 busy ...` and an `unpinned` line: FreeRTOS run-time statistics, each task's share of one core (the same window for all).
* `lvgl: refreshes N (rendered M) avg/max ms | strips ... | flush-cb ... | flush-wait n avg max ms = X of Y refresh-ms`: how long one refresh takes, one strip render, the flush call, and how much of the refresh LVGL spent spinning on the SPI.
* `touch (avg/max ms): poll->read | read->render-start | read->frame-done`: the three steps of touch to pixels (the first frame after the press can be an unrelated animation frame, so read it as an upper bound on how soon something is drawn).
* `sched: prio-1 task wake lateness avg/max ms`: how late a 20 ms sleeper at the screen's own priority wakes up; it is the "how starved is core 0" number.
* `heap: internal free/min/largest, dma largest, psram free/min/largest`.

It adds `CONFIG_FREERTOS_VTASKLIST_INCLUDE_COREID=y` (one field per task record) and the board hooks (four added lines in `m5stack_core_s3.cc`). The sampler suspends the scheduler for the short time `uxTaskGetSystemState` needs, once per 10 s; its own cost shows in its own line.

**Capture script for the orchestrator** (about 3 min per build, same script each time): boot, wait 40 s idle; 60 s of Settings (swipe the pages, open and leave Flashcards, a few taps); one conversation of two or three exchanges with a spoken answer; 20 s idle. Run it on `jenny-diag-run1` (today's behaviour plus the numbers) and on `jenny-perfdiag-run1` (the same plus `perf-tune`) to see what the tuning bought; `jenny-perf-run1` is what to keep if it helped.

**Stability markers** (all builds): `Before AFE create: free=... min=...` with min near 4.8 KB or better (the tuning and the measurement add no boot-time internal RAM); `boot settled, overlay running`; no reboot loop (`HgCrash: boot reason` should not say `crash`); idle internal SRAM 60-68 KB; the `IDLE1` task watchdog line is the known base behaviour (finding 1), not a new failure, but more than a few per hour or any `Guru Meditation` / `abort()` is. The measurement build also prints `HgDiag: measurement build: reporting every 10 s` at 25 s.

**Images** (built by `build.sh` from empty work directories `work-perf1`, `work-diag1`, `work-perfdiag1`; `sdkconfig` and `dependencies.lock` byte-identical to pristine before and after each build; no warning; ESP-IDF v6.1). `xiaozhi.bin` sha256 and the sha256 of each `SHA256SUMS` (the value `flash_firmware.py --expect-sums-sha256` pins). Only the app differs from `jenny-anki-run1`: assets, partition table and otadata are identical, so `--update` writes the app alone.

| Set | What | `xiaozhi.bin` | size | `SHA256SUMS` sha256 |
|---|---|---|---|---|
| `jenny-diag-run1` | the four patches + `diag-measure` (no tuning) | `20e834236a46c94b993fafe58dfdf3ae4f47a2d9fe0f4c380d10dbb53102b7b7` | 0x4ee870 | `b5ee523e44231d2c4b195a54da89d5612d7f022af622dfa04cc749a8c06d3aba` |
| `jenny-perf-run1` | the four patches + `perf-tune` | `ceea7653ae546ac0a23d1083bf181e7d0f47a945273278386bc7b91c7ae301c9` | 0x501b10 | `bb9a95b44f09d619aaac52acae6d6e928c1735797432d8b6e5d5161da9fe9d43` |
| `jenny-perfdiag-run1` | the four patches + `perf-tune` + `diag-measure` | `b99a928a8ea9b7d6dcdd2561c01cadd3eaa8177e77a791a229b09ce9bf60bf8f` | 0x502fb0 | `0ddd7ea73285ff0874dc11817e05b4c366d7bb27bb12ff287d887217ed4c9f14` |

**Tests.** `tests/test_perf_diag_patches.py` (21 tests; shape and scope of both patches: `perf-tune` touches only the ten files above, changes exactly one config option (the Jarvis model, in both files) and no `CMakeLists.txt` line, keeps "hey jenny" and "hey jeannie" and cannot be switched off by a saved value, keeps the master wake-word switch, moves the eye-tracking key and gates the camera stream under a try-lock with the buffers re-queued, and mentions no wake-word, clock, PSRAM, flash, Wi-Fi or watchdog setting; `diag-measure` registers its listeners under the display lock, starts after boot, only reads, uses no float printf, routes the four LVGL profiler macros to its table, keeps the hooks idle until the sampler runs, and reads the table under the display lock; `build.sh` order and flags; public-safety), `host-tests/test_hg_diag.cc` (statistics, the wrapping 32-bit CPU-share arithmetic, integer formatting, the profiler table: self and inclusive time, same-text tags, top-N, overflow) and `host-tests/test_hg_perf.cc` (the idle throttle's timing window) under ASan and UBSan, extracted from the patch text. With `NOUS_GIRL_CHECKOUT` set, every flag combination of `build.sh --prepare-only` applies to pristine dj7 with no fuzz or rejects.

### Round 2: what the first captures showed, what is drawn per frame, and the service audit (`jenny-perf-run2`, `jenny-perfdiag-run2`)

**Measured (`jenny-diag-run1` against `jenny-perfdiag-run1`, same idle script):** LVGL at `-O2` plus the 16 ms refresh period changed nothing that can be told from noise: 21.8 against 22.6 refreshes per 10 s, strip render average 107.9 against 110.4 ms, core 0 52% against 54%. The `-O2` and the 16 ms period are therefore **removed** (smaller image, one less thing to explain). So the cost is not in LVGL's blend loops or in the timer period.

**What the idle face does** (static, from the code and `sdkconfig`; nothing here was measured on the robot):

* The face is a GIF (`lvgl_gif.cc`): one 320x240 ARGB8888 canvas of 307 KB in PSRAM, decoded by a 10 ms `lv_timer`, shown by one `lv_image` that is not scaled or rotated (so LVGL takes its direct blend path, `argb8888_image_blend`, not the transform path). `neutral.gif` has frame delays of 120, 1040 and 2400 ms, which is the one refresh a second the capture shows at idle. Every frame change invalidates the whole 320x240 and LVGL redraws it as 12 strips of 20 rows.
* None of the 12 face GIFs has a transparent colour (checked with PIL), so every pixel is opaque and ARGB8888 is only a wider format than the picture needs; `args.premultiply` is requested only by LVGL's vector renderer, not by image draws, so there is no premultiply pass (the first hypothesis, dropped after reading `lv_image_decoder.c` and `lv_draw_sw_img.c`). `LV_CACHE_DEF_SIZE` is 0, but a canvas image is read straight from its buffer, so there is no decode to cache.
* No shadows, gradients, canvases, arcs or opacity layers on the idle face or on the Settings pages. LVGL's own profiler call sites exist in the draw path, so the next build measures instead of guessing.
* What invalidates the screen once a second at idle is the GIF frame timer above. It is a property of the picture, not of a bug.
* A whole-frame redraw costs about 80 to 110 ms (about 1 microsecond a pixel). That is more than the blend loops should take, and `-O2` did not change it, so the next capture has to say where it goes (the new top-N table below); this round does **not** claim to have found it.

**Touch lines.** Neither capture contains a `touch` line, and neither contains the board's own `touch: start` gesture lines, so nobody touched her during the windows (the diag only prints the line when a touch happened). No fault was found in the hooks. The new `touch events: polled N, read by LVGL M` line settles it next time: if N is 0 the screen was not touched, if N is above 0 and M is 0 the poll sees the finger and LVGL's input read does not.

**Service audit** (cost is of one core, from the `diag1` and `diag2` windows; flash is from the link map of `jenny-perf-run1`, so it is what the code occupies, not what removing it frees). The only change in `perf-tune.patch` is the one marked "made optional".

| Feature | What it does | Cost | Decision |
|---|---|---|---|
| `hg_gaze` / "follow faces" (now **Eye tracking**) | the head and eyes follow a face: grabs a camera frame and runs the esp-dl face detector every 100 ms | core 1: **19 to 28%** at idle; flash 922 KB esp-dl + 392 KB dl_lib + 190 KB face model; PSRAM for the model | **made optional, default OFF** (owner decision): a switch on Settings > Head, saved under a new NVS key so the old saved "on" is ignored. Off: the task is never created (0% CPU, nothing polls). On: the 100 ms rate while a face is in view, one check per 0.8 s once nobody has been seen for 20 s (about 4% instead of 25%) |
| camera stream (`dvp_task`) | the DVP camera driver task; the stream used to be switched on once at init and never stopped | unpinned **5 to 6%** constantly | **gated** (owner decision): the stream is stopped after init and runs only while Eye tracking is on, or for the second of a photo (it wakes the stream, discards fresh frames for 0.6 s so the exposure settles, takes the picture, and stops it again). A photo therefore takes about 0.6 s longer when Eye tracking is off. **Not tested on the robot** (see the capture list) |
| music / radio / player | there is none in the firmware. The "music" matches are the DJ equalizer and lights (`hg_eq`, `hg_djled`), which run only in DJ mode, and agent tool text | 0 when idle (below the 0.5% listing threshold) | nothing to remove |
| audio codecs in `esp_audio_codec` | decoders and encoders for AAC, MP3, FLAC, AMR, ALAC, SBC, LC3, G722, G711, ADPCM, Vorbis and the M4A, TS and OGG containers; `audio_service.cc` uses only Opus, directly | flash only (the library is 217 KB) | **tried and dropped**: with the 24 non-Opus options switched off the link map's `libesp_audio_codec.a` is byte-for-byte the same size (222,560 bytes) and the image did not shrink, so the options do not control what is linked; nothing is gained and no behaviour is risked, so it stays as it was |
| MQTT | alternative to the WebSocket link; created only if the OTA server returns an MQTT block | 0 (never instantiated here) | kept (removal needs C++ edits for flash only) |
| Bluetooth | | already off (`CONFIG_BT_ENABLED` not set) | nothing to do |
| WakeNet9 "Jarvis" model | the AFE's built-in wake word | the model is no longer built into `generated_assets.bin` (see below) | **removed** (owner decision) |
| `sens_poll` | touch, IMU (pet and shake), gestures, every 10 ms at priority 3 | core 0: 7.4 to 8.6% | kept: the touch response depends on it |
| `audio_input`, `esp_timer`, Wi-Fi | microphone read, timers, radio | core 0: 5%, 4 to 5%, 1% | kept |
| `hg_lip`, `hg_eq`, `hg_djled` | vowel lip-sync and DJ bars and lights | core 1, below the 0.5% listing threshold | kept |
| 4G modem driver (`esp-ml307`, 89 KB), Wi-Fi mesh library (214 KB), on-device fonts (178 KB), emote library (218 KB) | compiled in by the base or by IDF | flash only, no CPU | kept (not switchable by Kconfig alone, and the flash is not the limit that hurts) |
| Languages | `CONFIG_LANGUAGE_EN_US` only | none | nothing to do |

**What `perf-tune.patch` now changes** (all of it reverts with `build.sh --no-perf-patch`):

1. **Wake words: only "Hey Jenny".** `CONFIG_SR_WN_WN9_JARVIS_TTS` is switched off in `sdkconfig` and the defaults file, so the Jarvis WakeNet model is no longer packed into the assets image (`generated_assets.bin`, partition `assets`, which changes: the partition table does **not**). The AFE never starts WakeNet (`HgWakeModelEnabled` returns false), so its model and WakeNet's RAM are not loaded. MultiNet keeps both spellings, "hey jenny" and "hey jeannie". The "Hey YuB" phrase and the Nous-Girl phrase are gone from `custom_wake_word.cc`. The `ww_nous`, `ww_jarvis` and `ww_yub` values saved in NVS are ignored, and the three rows are gone from Settings > Wake words (it now says "The wake word is Hey Jenny."), so no switch can leave her without a wake word; the master "Wake words on" switch, the sensitivity buttons and "Restart to apply" stay. What it frees: the Jarvis WakeNet model from the assets image; the exact bytes are in the build report below. **Because the assets image changes, `--update` (app only) is not enough for this build: the `assets` partition has to be written too** (same offset and size, no layout change).
2. **Eye tracking.** Settings > **Head** > "Eye tracking (camera, off = faster)" (the row that used to be "Follow faces (camera)"; the voice tool and the old long-press menu land on the same function). It takes effect at once, no reboot: turning it on starts the camera stream and the tracker task; turning it off stops the stream (the task, if it had been started, idles in its 400 ms loop and asks for the stream off again). Default OFF; the saved key moved from `fairy_gaze/follow` to `fairy_gaze/eye`, so the previous saved "on" does not carry over.
3. **Camera stream gating** (`esp_video.cc/.h`): described in the table above.
4. **Idle throttle** of the tracker (`hg_perf_logic.h`, host-tested).

It touches no `CMakeLists.txt` line. What it cannot be expected to fix is the 100 ms full redraw: that is for the measurement below.

**What the measurement build adds** (`jenny-perfdiag-run2`): every 10 s, besides the lines above, `area: N rendered refreshes, flushed px avg A max M of 76800, full-screen (>=90%) F` (how much of the screen each refresh really redraws), `touch events: polled N, read by LVGL M`, and up to 12 lines `prof <function> self S ms calls C incl I ms`: LVGL's own profiler hooks (`CONFIG_LV_USE_PROFILER` with the built-in profiler off and `LV_PROFILER_INCLUDE` pointing at `main/display/hg_prof_hooks.h`, which routes `LV_PROFILER_*` into a small table in `hg_diag.cc` for the layout, refresh, draw, indev, decoder and timer groups). Self time is the function's time minus its profiled callees; the table is read under the display lock; the hooks do nothing until the sampler starts at 25 s. **The hooks cost time themselves** (one clock read per call), so the absolute refresh time in that build is higher than in the plain build; use it for the shares, and use `jenny-perf-run2` for the real numbers.

The patch also adds one `add_compile_options(-I.../main/display)` line to the top `CMakeLists.txt`, because every component that includes `lvgl.h` (the emote library too) includes that profiler header.

**Images, round 2** (built by `build.sh` from empty work directories `work-perf2` and `work-perfdiag2`; no warning, `sdkconfig` and `dependencies.lock` byte-identical before and after each build; ESP-IDF v6.1). Both contain the five earlier patches and `perf-tune`. The partition table is byte-identical to `jenny-perf-run1`; the bootloader differs only in its build stamp. **`generated_assets.bin` changed** (4,909,299 to 4,618,135 bytes, 291,164 bytes smaller: the Jarvis WakeNet model is gone, MultiNet `mn7_en` stays; the `assets` partition is 5 MB and keeps its offset), so flash it as well as the app.

| Set | What | `xiaozhi.bin` | size | `generated_assets.bin` | `SHA256SUMS` sha256 |
|---|---|---|---|---|---|
| `jenny-perf-run2` | the patches + `perf-tune` (round 2) | `66f24790ce880ffd9a7e6902b8ad78ccb889435a1c5cce3a5ff6c0cc4dabda28` | 0x4edad0 | `fbe2a2ce6377ccf3a5712d0e9380f5651c50a855f6c656e2c4696c2ddffbc4a1` | `6443c0a0df1eb21fedd4610f132271e613a24cb871b44bcca34d5c0efd84d4ff` |
| `jenny-perfdiag-run2` | the same + `diag-measure` (profiler hooks) | `229c15c07e3cf2aa56eb363e2653925c0688a3d2a65e92402e729395a12a5455` | 0x4f0440 | same | `ffdb08f1088df215d8ce76ac24fe6f4098e6b5b03ee7651901be8cf88b962b3c` |

**Also check on the robot (not testable without it):** boot shows `camera stream off` once and `dvp_task` gone from the `unpinned` line; Settings > Head > Eye tracking on shows `camera stream on`, the head follows a face, and off stops it; a photo ("take a picture") still works with Eye tracking off (about 0.6 s slower, log shows `camera stream on` then `off`); "Hey Jenny" and "Hey Jeannie" both wake her; Settings > Wake words shows the master switch and sensitivity only; the boot log lists no `wn9_jarvis` model.

### Round 3: the final build (`jenny-final-run1`, `jenny-final-diag-run1`)

**Evidence from `jenny-perfdiag-run2` (`diag3.log`, 3.5 min idle, no touches).** Stable: no panic, `camera stream off` at boot, models `mn7_en` and `fst` only. Internal SRAM is up: 97 KB free and a 33 KB boot low-water mark (was 66 KB and 6.5 KB), 2.75 MB of PSRAM free (was 2.15 MB), because the Jarvis model and the face model are not loaded.

* **Where the render time goes.** Every rendered refresh was full-screen (24 of 24, 76,800 px). Per 10 s on core 0 the profiler showed `timer_cb` 2330 ms self, `lv_draw_sw_blend` 772, `wait_for_flushing` 604, `lv_obj_redraw` 568, `call_flush_cb` 391. **`timer_cb` is the tag LVGL wraps around every `lv_timer` callback**, so its self time is whatever the callbacks do that LVGL does not profile. At idle on a GIF face the only heavy callback is the GIF player's 10 ms timer (`LvglGif::NextFrame`: LZW decode of the next frame, then compositing it into the 307 KB ARGB8888 canvas in PSRAM), and its cost matches the capture: about 21 frame changes per 10 s at about 110 ms each is the 2300 ms. It is named by elimination and by that arithmetic, not by a direct label; the final diag build wraps the decode in its own `gif_decode` row so the next capture shows it directly. The profiled numbers are inflated by the hooks themselves (that is also why the average refresh read 144 ms against 108 ms in the plain `jenny-diag-run1`, which had no profiler); the measurement build's lookup now compares pointers first, which removes most of that overhead.
* **`audio_afe` at 76 to 91% is not a regression from removing WakeNet.** MultiNet is fed only while the voice-activity detector says speech (`HandleWakeWordResult`: `allowed && speech`, plus a 1 s tail), so its load follows the room. The earlier captures with Jarvis present swung from 15% to 91% (`diag1`: 14.8 to 74.7; `diag2`: 20.1 to 91.2) with the same code path and the same `VAD(WebRTC)` pipeline (the boot log's pipeline line is identical before and after); this capture simply had speech-like noise for the whole 3.5 min (it is constant at 76 to 91%). The extra core-1 time now is not a second consumer: with Eye tracking off nothing else uses core 1 (the tracker was 19 to 28% there before). No `task_wdt` / `IDLE1` line appeared. Nothing was changed here: a stricter VAD (`VAD_MODE_0` is the most permissive) would cut MultiNet's duty but it changes wake-word reliability, which this work does not touch without a hardware A/B. If the owner wants it, the next capture should include a quiet minute.
* **LVGL priority stays at 1.** The priority-1 probe woke 0.9 ms late on average (n about 240 per window); the only late wake-ups were single 115 to 190 ms events. The data does not support raising it, and the author lowered it on purpose so TTS decoding keeps up.

**What `perf-tune.patch` adds in round 3:**

1. **GIF faces are decoded once.** A looping GIF of up to 6 frames (10 of the 12 faces; `email` has 12 and `shake` 8, which keep the old path) is kept as RGB565 in PSRAM after its first pass (150 KB a frame, at most 900 KB, only while 1.2 MB of PSRAM stays free). After the first loop `NextFrame` only switches a pointer, so the decode cost goes away entirely, and drawing is an RGB565 copy instead of 76,800 alpha blends. A GIF with a transparent pixel falls back to the old ARGB path. Expected: the `timer_cb` self time (about 2.3 s of core 0 per 10 s in the profiled build; about 1 s in the plain one) and most of the blend share go away after the first loop of each face.
2. **Only the changed box is redrawn.** For each cached frame the player knows the bounding box of what differs from the frame before it (usually the eyes), and the display invalidates just that box instead of the whole image, so fewer strips are rendered and sent over SPI; an unchanged frame draws nothing. This applies only when the image is drawn 1:1 at its own size; otherwise it redraws all as before. Hold-for-loop-delay is handled (the next frame is drawn in full).
3. **Double draw buffer** (12.8 KB more internal SRAM, which the freed Jarvis RAM pays for): LVGL renders the next 20-row strip while the SPI DMA sends the last one, instead of spinning in `wait_for_flushing` (about 60 ms of core 0 per second in the capture). This is the one change here with a boot-time memory cost; revert it by setting `.double_buffer = false` in `lcd_display.cc`.
4. **Wi-Fi power save off permanently** (owner decision): `SetPowerSaveLevel` on the board always asks for `PERFORMANCE`, so the modem never sleeps between packets (the idle ping was 109 ms on average with a 404 ms maximum).

**Not done, and why:** a lower decode rate (not needed once frames are cached); pre-decoding the 2 long GIFs (they would need 1.2 to 1.8 MB); a stricter VAD (see above); raising LVGL's priority (no data).

**Images, round 3** (clean work directories `work-final1` and `work-finaldiag1`; no warning; `sdkconfig` and `dependencies.lock` byte-identical before and after; ESP-IDF v6.1). Both contain every patch in `build.sh` as it stood at build time, **including `anki-sync.patch`** (the AnkiWeb sync code was present in the tree). `generated_assets.bin` and the partition table are byte-identical to `jenny-perf-run2`, so only the app changes relative to that flash.

| Set | What | `xiaozhi.bin` | size | `SHA256SUMS` sha256 |
|---|---|---|---|---|
| `jenny-final-run1` | all patches + `perf-tune` (round 3) | `12df91f4f4794b2155e3afa126ea8cd584e32b233164b9c3236443d30ee94daf` | 0x4ee290 | `b6aadd33657e9b1992c9442f391b6c830c2257b3bf6e6e800abf4512b26538b1` |
| `jenny-final-diag-run1` | the same + `diag-measure` (profiler, `gif_decode` row) | `53aac25333b655cdde09140842cb6a4f734e9de057f39de2062f2ae57a1fb0d7` | 0x4f0c40 | `fc37619a0910ca6773b6d6aea0fe8bf04536d55d9a346250650c72c6cc6541d9` |

Both share `generated_assets.bin` `fbe2a2ce6377ccf3a5712d0e9380f5651c50a855f6c656e2c4696c2ddffbc4a1`.

**Stability markers for round 3:** a `LvglGif: GIF cached: N frames as RGB565` line the first time each face finishes a loop (and `GIF not cached` for `email` and `shake`); the face looks identical to before (colours, timing, blink), with no flicker or stale patch after a blink; `HgDiag: area:` lines show the flushed pixels per refresh well below 76800 on a GIF face and `gif_decode` gone from the profile after the first loop; internal free about 80 KB or more at idle (12.8 KB less than `jenny-perfdiag-run2`) and the boot low-water mark above about 20 KB; no `task_wdt` line; ping to her at idle steady at a few ms (no 100 to 400 ms spikes).

### Round 4: why the GIF cache did not engage, touch counters, ESP-NOW (`jenny-final-run2`, `jenny-final-diag-run2`)

**`jenny-final-diag-run1` (`diag4.log`) measured:** render average 64 ms (144 before), core 0 36% (54%), `wait_for_flushing` 27 ms per 10 s (604; the double draw buffer works), internal free 84 KB with a 24 KB low-water mark, no panic, no `task_wdt`. Two things did not work: the GIF cache never started (no `GIF cached` or `GIF not cached` line, `gif_decode` still 9 to 24 calls per 10 s at 60 to 70 ms, every refresh full-screen), and there were no touch lines.

**Why the cache never engaged (two bugs in round 3, found by reading `gifdec.c` and the canvas set-up, not on the robot):**
1. The decoder clears its canvas to **alpha 0** and only the drawn pixels become opaque, so the face's black background is transparent. Round 3 refused to cache any frame with a non-opaque pixel, which is every frame, and it did so silently. Now the canvas is blended over the screen's background colour once, when the frame is cached (the same result LVGL's own blend gives).
2. The constructor's first "frame" is the blank canvas (`gd_get_frame` has not run yet), and round 3 cached it as frame 0, which would have put a blank frame into every loop. Now only decoded frames are cached (the blank canvas is shown, as before, until the first frame is ready).

The loop-complete test (the file position jumps back at `;`) was re-read against `gd_get_frame` and is sound. If the next capture still shows no `GIF cached` line, the face being shown is not a `LvglGif` loop of 6 frames or fewer (the log then says `GIF not cached` or, for a longer one, nothing at all until it is decoded; `email` and `shake` are the only faces above 6 frames). The first face to try is any of the 10 short ones.

**Touch counters.** The diag hooks are wired (`PollTouchpad` and the LVGL read callback), and neither capture contains the board's own gesture lines, so a tap was never seen by the firmware. To tell "not touched" from "touch broken" the line now always prints, as `touch events: N polls (M failed reads), finger down X, read by LVGL Y`: failed reads above 0 mean the FT6336 read fails (the known I2C abort family), `finger down` 0 with polls ok means the glass saw nothing.

**ESP-NOW remote receiver off.** `StartNetwork` now starts it only if NVS `hg/remote` is 1 (default 0). Nothing else changes: every use of the receiver already tests for a null pointer. To get it back, set `hg/remote` to 1 (or revert with `--no-perf-patch`).

**Images, round 4** (clean work directories `work-final2`, `work-finaldiag2`; no warning; includes `anki-sync.patch` as it stood in the tree; `generated_assets.bin` and the partition table are byte-identical to `jenny-final-run1`, so only the app changes).

| Set | `xiaozhi.bin` sha256 | size | `SHA256SUMS` sha256 |
|---|---|---|---|
| `jenny-final-run2` | `5f738422cd701c75187b425289034aeeced82ed4e92411cd115524284c55d74f` | 0x4ee370 | `4f0df266c124b244a416f38cc0944bb7fb7ee12cbdb75202c964359aeb5f6ea8` |
| `jenny-final-diag-run2` | `a2e3dc28c92ec50da64b06cb99056c1c04ea91c1d5feac5eea8c030ef0a2c5dd` | 0x4f0d90 | `4eb9c9639c805980ea350032c9c56c91a53cd88fed5256731a8312bc3b14624b` |

What to look for in the next capture: `LvglGif: GIF cached: N frames as RGB565` after the first loop of a face; `gif_decode` rows stop after it; `area:` shows flushed px well under 76800; `touch events` lines every 10 s; no `EspNowRemote` line at boot.

**Capture needed next:** `jenny-perfdiag-run2` for 90 s idle with the Settings pages swiped for the last 30 s, **and touch the screen about ten times during the window** (the touch lines were empty last time). The `prof` lines show whether the 100 ms is `lv_draw_sw_blend`, the image decode, the layout pass or the timer handler; `area` shows whether idle refreshes are really full-screen. Then `jenny-perf-run2` for the same 90 s for the real CPU shares (expect `hg_gaze` near 4% at idle, and core 1 less starved).

## 14. Settings > Flashcards > Sync with AnkiWeb (fifth patch, `jenny-sync-run1`)

The Flashcards page gets a green **Sync with AnkiWeb** button and a status line under it. A tap asks the Pi to sync the flashcards with AnkiWeb right now; the line shows "Syncing...", then "Synced just now" or "Synced 3 min ago", or why not ("Sync failed: no connection", "AnkiWeb login needs renewing", "AnkiWeb wants an upload: refused", "The sync did not work", "Anki is open on the Pi", "Waiting: a review is running", "The Pi's Anki is not answering"). Opening the page also shows when the Pi last synced, from the same reply. The dashboard's **Sync now** and "Hey Jenny, sync my flashcards" do the same thing (`hermes-mcp/anki/README.md`, "The Sync button").

**Route (xiaozhi, :8003, `robot_apps.py` `AnkiDeckApi.handle_sync`).** `POST /xiaozhi/apps/anki-sync`, no body (`Content-Length: 0`; an empty `{}` is tolerated, anything else is 400, over 16 bytes 413). Same door as the other flashcard routes: `Device-Id` plus the per-device bearer key, browsers refused with 403, failed keys rate-limited per caller, **6 presses per device per minute** (429 with `Retry-After`), 503 when flashcards are off. The xiaozhi container cannot open the collection (the Hermes Anki server owns it), so the route only writes a request into `anki-study.json` (`sync_requested_at`, `sync_requested_by: "robot"`, files handed to the state directory's owner like the pick) and replies at once with the list picture, whose `sync` is `pending`. The Anki server's refresher thread notices the file change within 2 s, runs the sync and records the result. **The list reply (`GET anki-decks`, and the replies of both POSTs) gains three flat scalars**, `"sync"` (`idle`, `pending`, `waiting` for a running review, `stalled` when nobody answered for 90 s), `"sync_res"` (`""`, `ok`, `network`, `auth`, `refused`, `failed`, `busy`) and `"sync_age_s"` (-1 never); the reply stays bounded at 24000 bytes with them counted. Firmware that predates them (`jenny-anki-run1`, `jenny-perf-run1`) skips unknown scalar keys, so the Pi can be deployed first and a robot keeps working; a robot with this patch against a Pi without it gets 404 and says "Update the Pi to sync".

**Robot side and the stability rules (all of section 12's still hold).** The tap calls only `hg_timer::RequestDecks(cmd)` with a new `Kind::kSync`: it stores the command, sets the status line to "Syncing..." and wakes the overlay task. The task sends it only while she is idle, over the same `DeckSend` / plain lwIP `Exchange()` as every deck exchange (never the ml307 `HttpClient`; no new socket code, no new task, the 7168-byte stack is unchanged). Waiting for the answer is `hg_anki::SyncWatch` (pure logic, host-tested): after a press whose reply says `pending` the task re-reads the list (`GET`) 2 s later and then every 3 s, **at most 8 reads and never past 45 s**, only while the page is open and she is idle, and stops at the first answer (idle, stalled, an error). It then says "No answer yet: try again soon" (still pending after 8 reads) or "Still waiting: check back soon" (deadline passed with her in a conversation). The follow-up reads share one function (`FollowSync`), which logs the free-stack mark each time (`flashcards sync check: ... stack high water N bytes free`). A read that finds the same decks does not redraw the rows. The status text is dropped with the list when the page closes, and a press dropped because she never became idle does not leave "Syncing..." on screen. All LVGL changes stay on the page's side, under the display lock; the boot settle and the "taps only enqueue" rule are untouched.

**Safety on the Pi side.** One sync path for the dashboard, the robot and voice: `syncer.sync`, incremental only, a full sync is download-only, `upload=False` is still the package's only `full_upload_or_download` call (the AST test is unchanged). No two real sync attempts within 30 s whoever asks, duplicate presses coalesce, a request during a review waits for the review's own next sync, a collection open in another program is reported as busy and never waited for.

**Tests.** `host-tests/test_hg_anki_sync.cc` (reply fields and their validation, the request bytes, texts for her screen, the follow-up schedule and its bounds) and the unchanged `test_hg_anki.cc`, both under ASan and UBSan on the header the two patches build, via `tests/test_anki_sync_menu_patch.py`, which also checks the shape and safety rules and (with `NOUS_GIRL_CHECKOUT`) that every patch applies to pristine dj7 in `build.sh` order with no fuzz or reject, with and without `--diag`. Python: `tests/test_robot_apps_anki_sync.py`, `tests/test_dashboard_pi_flashcards.py`, `hermes-mcp/apps/tests/test_anki_study.py`, `hermes-mcp/anki/tests/test_anki_sync_button.py`.

**Images**: `~/stackchan-fw-build/out/jenny-sync-run1/` (all default patches: wake word, overlay, menu, flashcards, **sync**, perf-tune; built by `build.sh` from an empty work directory, `work-sync-run1`; ESP-IDF v6.1; `sdkconfig` and `dependencies.lock` unchanged by the build; 2449 steps, no compiler warning from the changed files; `xiaozhi.bin` 0x502370 bytes, 8% of the app partition free, 2144 bytes more than `jenny-perf-run1`). `SHA256SUMS` sha256 `1fb9aacb375f9f0c81a4a9383ca449bbc0606276151788741ac298b533dd3ec8`; `xiaozhi.bin` `2b0afb5d4a76532964bea1432eb8f6d243b174f08666c540cf2b98900576bda2`, `generated_assets.bin` `c58e727b8aa40a48c93bbc569ca08d9bdaed001ae37a73373f6454fc54cea444` (unchanged: the update writes the app only). The measurement variant, `~/stackchan-fw-build/out/jenny-syncdiag-run1/` (`--diag`, `work-syncdiag-run1`): `xiaozhi.bin` 0x503990 bytes (8% free) `d68fb5e197080b47274404cf5c58a22c883dbe97fe7895a052c7422f66f11671`, `SHA256SUMS` sha256 `6f497f3d42e32e25721cd78b880c1e073b43520d23af808aff6f59ce31785935`. Bootloader bytes differ between any two builds (build time is embedded), so `SHA256SUMS` always differs; the app image is what matters. Neither is flashed by the build.

**After flashing, check the serial log for**: `boot settled, overlay running`; opening Flashcards: `flashcards load: Done (stack high water N bytes free)`; pressing the button: `flashcards sync: Done` for the press itself, then `flashcards sync check: Done, done` (one line, or up to 8 `flashcards sync check: Done` lines while the Pi is still working), each with a stack mark that should stay comfortably above 1000 bytes (section 12 measured 4.4 KB free on the deck path; this adds one small frame); at most 8 `sync check` lines per press; no reboot loop; the app stays responsive while the Pi syncs. Flash with the section 11 commands, `--images` pointing at `jenny-sync-run1`; roll back to `jenny-perf-run1` with the same commands.


## 15. Camera fix: the stream stays on (`jenny-camfix-run1`, flashed 2026-12-06)

*AI-drafted (Claude Opus 5.5); human review pending.*

**Symptom.** From `jenny-perf-run2` on (every build with the gated camera stream of `perf-tune.patch`), no photo reached the Pi. On `jenny-final-run2` the serial log showed every frame flat (`luma mean 28 sd x10 0 min 28 max 28 FLAT`), six frames per photo, so `take_photo` failed with "the camera gave no usable frame" in about 2 s; follow faces logged `face no` on every pass. Twice before that (2026-12-05 23:56 and 2026-12-06 04:56) the robot stopped answering MCP calls entirely after a photo request; no serial log exists for those, so their cause is not known.

**Cause (by elimination, then confirmed on the robot).** The only camera change in `perf-tune.patch` was stopping the V4L2 stream after init (`StreamLocked(false)`) and restarting it for follow faces or a photo. After that STREAMOFF/STREAMON cycle the GC0308 delivered flat frames. Eye tracking on or off made no difference (the restart happens either way).

**Fix.** `perf-tune.patch` keeps its other changes; in `esp_video.cc` the stream is no longer stopped at init and `SetStreaming` is a no-op, and in `esp_video.h` `stream_wanted_` starts `true`, so the photo's `StreamGuard` never stops it. The camera driver task is back to running constantly (the 5 to 6% of a core the gating saved). `tests/test_perf_diag_patches.py::test_perf_tune_camera_stream_stays_on` pins this.

**Images**: `~/stackchan-fw-build/out/jenny-camfix-run1/` (`build.sh` from an empty `work-camfix1`; only `esp_video.cc`/`.h` differ from `jenny-final-run2`'s tree; no compiler warning). `SHA256SUMS` sha256 `f232cf50e696c4963d8c39c0e874f3c593409f04683da0076318aa7ebbfe81ef`; `xiaozhi.bin` `c7ee6fa597291e8d3ff1d32070a8edf16fc024b541f21a88d06785884907ee24`; partition table and `generated_assets.bin` identical to `jenny-final-run2`, so `--update` wrote the app only. Backup taken in the same run: `~/stackchan-robot-backup/20261206-052127` (restore with `flash_firmware.py --restore` on it).

**Verified on the robot.** Boot log has no `camera stream off`; a voice "what do you see?" gave `photo: frame ... luma mean 29 sd x10 15 min 28 max 55` (not flat), `take_photo: done in 501 ms`, the Pi's sink kept the JPEG and the reply described the scene (a dark room at 5 am, which matched).

**Not fixed here.** Internal SRAM still dips to about 620 bytes for under a second while MultiNet (`mn7_en`, the "Hey Jenny" detector) loads at boot; steady free is 55 to 65 KB. A lighter wake-word engine is the follow-up.

## 16. The light "Hey Jenny" detector: microWakeWord (`jenny-mww-run1`, flashed 2026-12-06)

*AI-drafted (Claude Opus 5.5); human review pending.*

**Why.** MultiNet (`mn7_en`) hears "Hey Jenny" today. It costs about 2.9 MB of PSRAM and 11 ms of CPU per 32 ms of audio, and while it loads at boot (7.07 s to 7.91 s in the serial log) internal SRAM drops to **620 bytes** (`Before AFE create: free=55539 min=620`). microWakeWord is a 62 KB streaming int8 model on TensorFlow Lite Micro.

**What changed** (two patches after `perf-tune.patch`, see `deploy/robot/nous-girl-build/`):

- `mww-tflm.patch`: `espressif/esp-tflite-micro` 1.4.3 + `esp-nn` 1.6.0 in the manifest and lock (no other component moves), their Kconfig defaults in `sdkconfig` (`NN_SKIP_NUDGE` off: bit-exact int8), TFLM built `-Os` instead of its own `-O3` (that alone was ~60 KB) and its `-Wshadow` noise quieted on that library only.
- `mww-engine.patch`: `MicroWakeWord` (`main/audio/wake_words/mww_wake_word.{h,cc}`, written against the TFLM API; no ESPHome code, which is GPLv3) and its pure logic `hg_mww_logic.h` (config checks, feature quantisation, the sliding-window detector; host-tested). The feature front-end is the TFLM microfrontend + kissfft, vendored with their Apache-2.0 / BSD-3 notices; compiled on the host it is **bit-exact** with the `pymicro-features` front-end the model was trained on. Arena, interpreter, resolver and front-end state are in PSRAM. `Start()` clears the model's streaming state, so the "Hey Jenny" that started a conversation cannot wake her again when it ends.
- **Settings > Wake words > Light wake word (microWakeWord)** (NVS `hg`/`ww_eng`, 0 = MultiNet, 1 = microWakeWord) picks the engine after a restart. MultiNet was the default until `jenny-stream-run2` (section 17); microWakeWord is now. If the model does not start (bad model, arena too small, no memory) or the value is unknown, she uses MultiNet. Sensitivity Low/Normal/High moves the model's cutoff (halfway to 1.0 / as trained / 0.10 lower, never under 0.50).
- Every boot logs one line to compare the engines on the **same firmware**: `wake engine <name>: internal free=… min=…, PSRAM free=… min=…, N ms since boot`. microWakeWord also logs `mww: ready … arena used N of M … internal -X B, PSRAM -Y B`, a statistics line every ~30 s of listening (`mww: frame N us avg, … prob max P/255`) and each wake (`mww: wake "Hey Jenny", frame N us, prob P/255`).
- `build.sh` applies both and installs the model with `mww_model_header.py` (checks the manifest, the file's sha256 and that it is a TFLite flatbuffer; a bad model fails the build). `--no-mww-patch` gives the `jenny-camfix-run1` tree byte for byte. App partition: **5% free** (0x46b40 bytes).

**The model** (`deploy/robot/mww-training/`, synthetic data only, CPU, ~1 h of training): 24,000 Piper clips of "hey jenny" in six spellings, 11,500 clips of 23 close-sounding phrases as hard negatives, background audio and room reverb mixed in, the microWakeWord negative sets. Offline (`eval_hey_jenny.py`, the exact `.tflite` with a Python copy of the firmware's detector, proven to fire on the same frames as the C++):

| run | cutoff | recall | close phrases that wake her | false wakes / hour | delay after the word |
|---|---|---|---|---|---|
| **run1 (shipped)**, 20k steps | **0.63** | **85.4%** | 2.3% | **0.37** | 0.06 s |
| run1 at Sensitivity High (0.53) | 0.53 | 88.4% | 3.3% | 0.75 | 0.06 s |
| run2, 20k + 10k fine-tune at a lower rate | 0.56 | 89.1% | 2.3% | 0.94 | 0.06 s |

Held out: 2,400 synthetic "Hey Jenny" clips with noise and reverb, 1,150 close phrases, 5.3 h of dinner-party audio. Run 2 ties run 1 at one false wake an hour but is worse at the 0.5 / hour budget the shipped cutoff is picked for (72%), so run 1 ships. The plan's offline target (90% at ≤1 / hour) is just missed by both (89%); the robot test is what counts.

**Images**: `~/stackchan-fw-build/out/jenny-mww-run1/` (`build.sh` from an empty `work-mww1`, no compiler warning, `sdkconfig` and `dependencies.lock` unchanged by the build). `SHA256SUMS` sha256 `ab4d8c2059e720a0007cafba4e8e491fac9bd37ac3ed4314115db5fc43f97116`; `xiaozhi.bin` `a8b78d98b720ff24a3217913bd1dba83031468d624004be9d149f4c929df391d`; partition table and assets identical to `jenny-camfix-run1`, so `--update` wrote the app only. Flashed 2026-12-06 09:40 with `--update --backup-now`; backup `~/stackchan-robot-backup/20261206-094024`. First boot on MultiNet (the default): `wake engine MultiNet: internal free=55327 min=564, PSRAM free=2087864`, MultiNet load 721 ms, no fault.

**Not measured yet:** microWakeWord on the robot. The offline voices are synthetic and the test clips are deliberately hard (down to −5 dB SNR). The robot test below decides whether it replaces MultiNet.

### Robot test (owner present; flash only on the owner's go)

1. Plan, then flash the app only (no erase; Wi-Fi and settings stay; a fresh full backup is taken first):
   ```bash
   uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-mww-run1
   uv run --with esptool deploy/robot/flash_firmware.py --update --backup-now --images ~/stackchan-fw-build/out/jenny-mww-run1 \
     --expect-sums-sha256 ab4d8c2059e720a0007cafba4e8e491fac9bd37ac3ed4314115db5fc43f97116
   ```
2. **Baseline, MultiNet** (the new firmware boots MultiNet by default): log a boot (the serial logger; opening the port resets her), then say "Hey Jenny" 20 times from about 1.5 m with normal room noise, waiting for her to finish each time. Note misses. Save as `robot-multinet.log`.
3. **microWakeWord**: Settings > Wake words > Light wake word on, Restart to apply. Same boot log and the same 20 tries, saved as `robot-mww.log`. Then 10 tries of close phrases ("hey Kenny", "hey Penny", "Jenny") that must not wake her.
4. Compare: `python3 deploy/robot/mww-training/wake_log_summary.py robot-multinet.log robot-mww.log` (engine, internal SRAM and PSRAM after start, the boot low point, load time, every wake, inference time).
5. **Keep it** only if it wakes at least as often as MultiNet and uses less memory; then a later build can make it the default. Otherwise turn the switch off (she is back on MultiNet after a restart). If she misses the owner's voice specifically, fine-tune on a few recordings of it (decided: only when needed).

**Rollback:** the switch off is enough for the wake word. For the whole image: `flash_firmware.py --update --images ~/stackchan-fw-build/out/jenny-camfix-run1` (the previous app), or `--restore` with the backup taken in step 1.

## 17. Live camera on the Pi dashboard (`camera-stream.patch`, `jenny-stream-run2`) and microWakeWord by default

*AI-drafted (Claude Opus 5.5); human review pending.*

**What it does.** "Hey Jenny, turn on the camera" (or **Watch live** on the dashboard's Robot tab) starts a live view of her
camera for 5 minutes; "Hey Jenny, stop the camera" (or **Stop**) ends it. By voice she says one line and then ends the
conversation, so the Pi and Hermes are not kept busy; she goes to standby and still hears "Hey Jenny". Her lights are red while
the camera streams. The Pi side (sink, `robot_camera` tool, voice phrases, dashboard card) is described in
`docs/standalone-pi.md` ("Live camera").

**How** (`camera-stream.patch`, applied last by `build.sh`; `--no-stream-patch` leaves it out):

- **She pushes, she never listens.** The new MCP tool `self.camera.stream {on, seconds 10..600 =300, end_chat}` wakes a parked
  task (`hg_cam_stream.cc`, 6 KB stack in PSRAM, priority 2) that opens one plain lwIP socket to the server she already sends
  photos to (the announced vision URL with `/explain` replaced by `/stream`; plain http on the LAN only, the same rule as the
  focus timer) and sends one chunked `POST` whose body is `multipart/x-mixed-replace`: one 320x240 JPEG (quality 50, about
  8-15 KB) per part, a frame every 150 ms at most. Same `Authorization: Bearer` token and `Device-Id` as a photo upload. No
  port is opened on the robot, so the stream is only visible behind the dashboard login.
- **Frames** come from `EspVideo::GrabStreamJpeg`: the newest V4L2 buffer is copied into the stream's own PSRAM buffer under the
  camera lock (a photo taken meanwhile keeps its own frame), then encoded by the photo encoder with its stack forced into PSRAM
  (`HgEncodeJpeg(..., stream=true)`), so a frame never costs internal RAM. No screen preview. Follow faces pauses for the whole
  stream (`hg_cam_gate::PhotoScope`) and its detector is freed.
- **It stops** when the time is up, on `on:false`, when the server answers or closes the upload (the Pi's Stop button, the
  voice "stop the camera", Kid Mode, a newer upload), when a write fails, after 5 frames in a row the camera could not give,
  or when internal RAM falls under 14 KB. It never retries by itself.
- **It refuses to start** (logged as `HgCamStream: refused: <reason> (...)`, and the Pi reports "My camera didn't start"):
  `camera_off` (Settings > Camera off), `wake_engine` (the engine the AFE actually loaded is not microWakeWord: MultiNet leaves
  too little internal RAM), `no_server` (no plain-http vision URL from the server), `low_memory` (internal free under 30 KB or
  no 12 KB block).
- **`end_chat`**: the reply that ends within 60 s of arming closes the audio channel instead of listening again
  (`hg_end_chat.h`, checked in the `tts stop` handler of `application.cc`). The voice paths send `end_chat:true`, the dashboard
  `false`.
- **The red light**: `ApplyLight("color", "#FF0000", ..., 60)` at the start and again every 2 s while she is idle (the Pi's
  tool-use indicator and her state colours repaint the LEDs after a turn), `ApplyLight("normal")` at the end.
- The AFE engine publishes the wake engine it loaded (`HgActiveWakeEngine()`, `hg_wake_engine.h`).
- The rules (start check, URL, header safety, framing, pacing, the session and the end-chat window) are in the pure headers
  `hg_stream_logic.h` and `hg_end_chat.h`, host-tested under ASan/UBSan (`host-tests/test_hg_stream.cc`, run by
  `tests/test_camera_stream_patch.py`).
- Logs: `HgCamStream: streaming to ...`, every 10 s `stream: N fps, ..., internal free X (low Y), N s left`, and
  `stream ended (<why>): N frames, N KB, internal RAM low point X`.

This image also carries `pmic-i2c.patch` (built as `jenny-mww-run2`, not flashed before): the power-key poll, every 100 ms on
the shared I2C bus, skips one failed transfer instead of aborting, so one I2C timeout no longer reboots her.

**microWakeWord is now the default** (owner's robot test, 2026-12-07: responsive). `mww-engine.patch` reads NVS `hg`/`ww_eng` with default 1, so a robot that never touched the switch boots microWakeWord; one that saved the switch keeps its choice, and switching it off still gives MultiNet after a restart. `jenny-stream-run1` (same code, MultiNet default; SHA256SUMS `cf60d79a…5b61`) was built and never flashed.

**Images**: `~/stackchan-fw-build/out/jenny-stream-run2/` (`build.sh` from an empty `work-stream4`, no compiler warning; partition table and assets identical to `jenny-mww-run1`, so `--update` writes the app only).
`SHA256SUMS` sha256 `2dcb8c3d5f13266de5c1b4ccb800d981ed227013babd595ce0bce7aeedb6246c`; `xiaozhi.bin` `94f956e91ee8f89cf7167df79cf67b27700145730b26e076a9df61fad3d76279`. App partition: **0x44ce0 bytes free (4.96%)**, about 7.7 KB less than
`jenny-mww-run1`; this is just under the 5% the earlier builds kept. **Not flashed.**

### Robot test (owner present; flash only on the owner's go)

1. Plan, then flash the app only (no erase; Wi-Fi and settings stay; a fresh full backup is taken first):
   ```bash
   uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-stream-run2
   uv run --with esptool deploy/robot/flash_firmware.py --update --backup-now --images ~/stackchan-fw-build/out/jenny-stream-run2 \
     --expect-sums-sha256 2dcb8c3d5f13266de5c1b4ccb800d981ed227013babd595ce0bce7aeedb6246c
   ```
2. Deploy the Pi side (sink, tool, dashboard) and restart xiaozhi, the dashboard and the Hermes gateway.
3. With Settings > Wake words > Light wake word **on** (and restarted): "Hey Jenny, turn on the camera". Expect one line, the
   conversation to end, red lights, and the dashboard's Live camera card to show the view. Note the fps and the
   `internal free ... (low ...)` lines in the serial log.
4. While it streams: "Hey Jenny" must still wake her (try 5 times); "Hey Jenny, stop the camera" must stop it and give the
   lights back. Then **Watch live** and **Stop** on the dashboard. Then let one run time out (or arm 1 minute by asking Hermes
   for "the camera for one minute").
5. Refusals: Kid Mode on (voice and dashboard refuse; a running stream ends within a second); Light wake word off (after a
   restart) -> `refused: wake_engine`.

**Rollback:** `flash_firmware.py --update --images ~/stackchan-fw-build/out/jenny-mww-run1` (the app now on the robot), or
`--restore` with the backup taken in step 1.

### 17b. Waking the camera from idle, and sleep after it (`jenny-stream-run3`, `jenny-stream-run4`)

*AI-drafted (Claude Opus 5.5); human review pending.*

**Why.** `jenny-stream-run2` could only start the camera through `self.camera.stream`, which needs her WebSocket, and she
holds it only during a conversation. So the dashboard button worked only mid-conversation. The upload also used the vision
token, which the server issues in a conversation and which expires after an hour.

**What changed** (all in `camera-stream.patch`):

- **Wake request on the poll.** The focus-timer overlay already polls `GET /xiaozhi/apps/focus-timer` about every 5 s while
  she is idle. The Pi now adds `"cam_req": <id>, "cam_s": <seconds>` to that reply while a wake request is pending (it lasts 30 s
  or until her upload arrives). `hg_stream::ParseWakeRequest` reads only top-level keys, and `WakeGate` starts at most one
  stream per id. `hg_cam_stream::StartFromPi` runs the same `Arm` as the MCP tool (same refusals, no `end_chat`) on the main
  task, because the overlay's stack is small and in internal RAM. Older firmware ignores the two extra numbers.
- **Endpoint and credential** (`hg_stream::PickEndpoint`):
  - **First choice:** her server (the OTA URL, `/mcp/vision/stream` on the same port) with her per-device apps key
    (`hg/apps_tok`, the focus timer's key). It never expires and works right after a reboot.
  - **Fallback:** the vision URL and token from her last conversation.
  - The Pi's sink accepts either credential.
- **Asleep after the camera** (run4, owner's request): when a stream that ran ends (Exit, "stop the camera", time up),
  `Application::HgSleepAfterCamera()` closes any open conversation. If she is speaking it waits for the sentence, and if
  an `end_chat` reply is pending it leaves the closing to that reply. Then she shows the `sleepy` face in standby
  (`hg_end_chat::SleepFace`, taken by the idle handler) and still hears "Hey Jenny". The voice stop sends
  `{on:false, end_chat:true}`, so she says "The camera is off." first. The board's own screen-sleep timer is off on USB
  power and is not touched.
- Host test: 107 checks (`test_hg_stream.cc`: endpoint choice, wake parsing including keys hidden in string values,
  once-per-id).

**Images**: `~/stackchan-fw-build/out/jenny-stream-run4/` (`build.sh` from an empty `work-stream6`, no compiler warning).
`SHA256SUMS` sha256 `67c964bf7c5c767a534d2c29dfac7e832db3ef616d5bd875900be683888f975a`; `xiaozhi.bin`
`fd4cc8db8136aba4d1a97203060d2b1969c03eb8d1a6ab899f354b477ed9118e`. App partition: 0x44450 bytes free (4.9%).
`jenny-stream-run3` (the wake path without the sleep) was built and never flashed.

**Robot test**: as in section 17, plus, with her idle for a minute: **Apps > Camera > Open camera** shows "Waking her up", then
the live view within about 10 s. The serial log shows `woken by the Pi` and `streaming to ... with the apps key`. Then press
**Exit camera**: she shows her sleepy face. Repeat after a restart without talking to her first.

**Rollback:** `flash_firmware.py --update --images ~/stackchan-fw-build/out/jenny-stream-run2`.

### 17c. Head pad and stall handling (`jenny-stream-run5`)

*AI-drafted (Claude Opus 5.5); human review pending.*

**Why.** The owner wanted to move her head from the dashboard while the camera streams, and wanted a stalled stream to
stop for sure. In one run on `jenny-stream-run4`, about 50 s after boot, the link stalled for 10 s. A per-call socket
timeout of 3 s never fired, because a trickling link keeps each `send()` making a little progress.

**What changed** (`camera-stream.patch`):

- **The Pi's reply is a channel.** xiaozhi answers the upload at once with `200` and a chunked text body that stays open.
  `hg_stream::ReplyReader` (pure, host-tested) parses it between frames with non-blocking reads:
  - `H <yaw> <pitch>` is a head move (range-checked; only the newest is used);
  - `S` stops the stream;
  - chunk-size lines are skipped;
  - the last chunk, a non-200 status, an oversized header block or line, or EOF end the stream (fail safe).
  - An older Pi, which answered only at the end, still stops her (EOF).
- **Head moves** go through the board's `CoreS3Servo::MoveTo` (mutex-guarded) at speed 700. While the camera streams,
  her idle head fidgets skip (`hg_cam_stream::Streaming()`), so the picture is steady and the pad is not fought.
- **Stall**: one frame (chunk header, part header, JPEG, end) must be sent within `kFrameSendDeadlineMs` = 2 s. After
  connecting, each `send()`/`recv()` times out after 1 s. On the Pi, `FRAME_GAP_TIMEOUT_S` is now 4 s (was 10), and
  the sink writes `S` before it closes. Either side ends a stalled stream in seconds; the robot then goes to sleep as
  after any stream, and the dashboard shows the reason (`status.ended`).
- **Compatibility**: firmware `jenny-stream-run4` and older treat any reply byte as "stop", so with this Pi side they
  stop after the first frame. Deploy the Pi side and flash `run5` together.
- Host test: 117 checks.

**Images**: `~/stackchan-fw-build/out/jenny-stream-run5/`, `SHA256SUMS` sha256 `aca794058968ac6a5a96d52dcb2595f373324f4f2d0d603870d2ce7f2e472fff`; `xiaozhi.bin` `88751ce747e25059fc1d401e5458a093d6f6e5423122c0d3bcde0377f62ad956`.
App partition: 0x43f00 bytes free (4.9%).

**Robot test**:
1. On the Camera tab, open the camera and drag the pad; the head follows within about 0.2 s, and her idle fidgets stay away.
2. Tick Swap left/right if the direction is mirrored.
3. Unplug the Pi's network or walk her out of Wi-Fi range: the stream ends within a few seconds, her lights go back,
   and the card says "The last stream ended: the link stalled ...".

**Rollback:** `flash_firmware.py --update --images ~/stackchan-fw-build/out/jenny-stream-run4`, together with the Pi side
from commit `5663a69`.


### 17d. The camera and a conversation never run together (`jenny-stream-run6`)

*AI-drafted (Claude Opus 5.5); human review pending.*

**Why.** The owner's choice. The overhead was measured as fine: streaming, a conversation and a photo together kept
59 KB of internal RAM free (stop threshold 14 KB). But one thing at a time is simpler and leaves her full attention to
whichever is running.

**What changed** (`camera-stream.patch`):

- **Armed mid-conversation:** `Arm` closes the conversation. By voice it closes after her reply (`end_chat`); from the
  dashboard it closes at once, through `Application::HgCloseConversation(false)`, which waits for the sentence she is
  speaking. The stream task then waits up to `kIdleWaitMs` (20 s) for her to be idle before it connects.
- **While streaming**, the moment she leaves idle ("Hey Jenny", a tap), the stream ends with `a conversation started`.
  She does not go to sleep then; the conversation goes ahead.
- **Voice "stop the camera"** shows the sleepy face after her line.
- **On the Pi**, `robot_camera` by voice no longer waits for the first frame (it arrives only after her reply).
- Host test: 118 checks.

**Images**: `~/stackchan-fw-build/out/jenny-stream-run6/`, `SHA256SUMS` sha256 `2d5450ab24afa454d4cb81eff9dcee83543c73d69b1897a8106d3726e09bc7d1`; `xiaozhi.bin` `30d2cac45d17899b7488287294ec553374bf69a3904086acaad38052b560491b`.
App partition: 0x43d20 bytes free (4.9%).

**Robot test**:
1. "Hey Jenny, turn on the camera": she says her line, the conversation ends, and the picture starts.
2. "Hey Jenny" while streaming: the picture stops and she listens.
3. Open the camera from the dashboard while she is talking: she stops talking, then the picture starts.

### 17e. The stream only over TLS, to the pinned Pi (`jenny-stream-run7`)

*AI-drafted (Claude Opus 5.5); human review pending.*

**Why.** The owner's decision: nobody but the robot, the Pi and the owner's browser may see the stream. Before this,
the upload was plain HTTP on the Wi-Fi, and her apps key went out in plain HTTP on every timer poll, so anyone
listening could read the frames, fake frames, or send her a head move or a stop.

**What changed** (`camera-stream.patch`):

- **The stream task uses `esp-tls`.**
  - It connects to the host of her OTA URL on `hg_stream::kTlsPort` (8443).
  - It trusts only the DER certificate in NVS `hg/stream_ca` (`cacert_buf`; no CA bundle). The name check is skipped,
    because the certificate itself is pinned, so `.local` names and IPs both work.
  - It sends her stream key from NVS `hg/stream_key`.
  - There is no plain-HTTP fallback.
  - She refuses with `not_provisioned` when either entry is missing.
- **Reply reads stay non-blocking.** She reads the reply only when TLS already holds decrypted bytes
  (`esp_tls_get_bytes_avail`) or a zero-timeout `select()` says the socket is readable. A record still arriving gives
  `WANT_READ`, and she goes on.
- **Sizes and dependencies.** The stream task's stack (PSRAM) grew from 6 to 12 KB for the handshake. mbedTLS allocates
  in PSRAM (`CONFIG_MBEDTLS_EXTERNAL_MEM_ALLOC`). `esp-tls` and `nvs_flash` were added to `main`'s `PRIV_REQUIRES`.
- **Removed.** The vision-token fallback, `StreamUrlFromExplain` and `EspVideo::GetExplainEndpoint` are gone.
- **Pi side.**
  - `vision_sink.py` accepts the upload only over TLS and only with the stream key.
  - `http_server.py` serves that one route on 8443 with `deploy/pi/data/stream-tls/{cert,key}.pem`.
  - `deploy/robot/provision_stream_tls.py` writes the two NVS entries over USB.
- **Host test.** 107 checks (the plain-URL checks are gone; the pinned-endpoint checks are new).

**Images**: `~/stackchan-fw-build/out/jenny-stream-run7/`, `SHA256SUMS` sha256 `5657c2cf8a766d1c1b5d1facc0abf4284ddbfc78c541481c65cc3e7a952da598`; `xiaozhi.bin` `ba314feeb14cd08a4d8345f451baeebe7e49a9239723f5b410127dae572baa81`.
App partition: 0x43d90 bytes free (4.9%).

**Order on the robot.**
1. Flash `run7`.
2. Run `provision_stream_tls.py --write` (it reboots her).
3. Deploy the Pi side.

Older firmware cannot stream to this Pi, because the plain upload is refused.

**Rollback:**
1. Flash `jenny-stream-run6`.
2. Restore the Pi side from before this change.
3. The two NVS entries can stay; old firmware ignores them.

### 17f. The `.local` server is resolved once (`mdns-cache.patch`, `jenny-wifi-run2`)

Her NVS `wifi.ota_url` points at `stackchan-pi.local` so she survives a change of Wi-Fi. lwIP does not cache an mDNS answer, so every focus-timer/apps poll (5-12 s) asked the Wi-Fi again, and camera streams broke off after 7-14 s at 3.3-3.9 fps (with an IP: steady 4.6-4.9 fps). `mdns-cache.patch` (applied last by `build.sh`; `--no-mdns-cache-patch` leaves it out, i.e. `jenny-wifi-run1`; it needs the whole chain through `camera-stream.patch`) adds `hg_host_cache`: a `.local` name is resolved once (IPv4 only) and the address reused for 10 minutes, or until a connect to it fails, when the next attempt resolves again. Used by the plain-HTTP exchange of the timer overlay (the poll, the timer POST, Settings > Flashcards) and by the camera stream's TLS connect (pinned certificate, so the IP is fine). IPv4 literals and ordinary DNS names pass through untouched. One INFO log line (`server <name> is at <ip>`) when the address changes, nothing per poll. Not cached: the boot OTA check and the per-conversation WebSocket (upstream code, one lookup each).

### 17g. Adding a Wi-Fi network from the dashboard (`wifi-add.patch`) and the image `jenny-wifi-run2`

`wifi-add.patch` adds the MCP tool `self.wifi.add_network {ssid, password}`, returning `{"ok", "saved", "error"?}` with `error` one of `current_network`, `list_full`, `invalid_ssid`, `invalid_password`. It is add-only: it refuses the network she is on (so a typo cannot cut her off) and, with her 10-network list full, refuses rather than dropping the oldest. The dashboard's Add WiFi card calls it ([travelling.md](./travelling.md)). Tool count: 52 (section 3).

Image `jenny-wifi-run2` = everything up to `jenny-stream-run7` + `wifi-add.patch` + `mdns-cache.patch` (17f). In `~/stackchan-fw-build/out/jenny-wifi-run2/`: `SHA256SUMS` sha256 `5ec7c200ad42728cf7c8bfc39532e758b8b5c0b0855af8a7ec0d96a7922c032b`, `xiaozhi.bin` sha256 `c0106e9e94bab5364e66bc8d37047f60420d1b7df169f220169ea48da4e38620`, app partition 4.80% free.

```bash
# read-only plan
uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-wifi-run2
# backup, then app-only update (no erase: her Wi-Fi and settings are kept)
uv run --with esptool deploy/robot/flash_firmware.py --update --backup-now \
  --images ~/stackchan-fw-build/out/jenny-wifi-run2 \
  --expect-sums-sha256 5ec7c200ad42728cf7c8bfc39532e758b8b5c0b0855af8a7ec0d96a7922c032b
# rollback: restore the backup that run took (previous image: jenny-stream-run4)
uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/<timestamp>
```

### 17h. The robot's status on the dashboard (`robot-status.patch`, `jenny-status-run1`)

`robot-status.patch` (applied right after `mdns-cache.patch`, on the overlay's `Poll()` as that patch leaves it, so it needs the same chain; `--no-robot-status-patch` leaves it out, i.e. `jenny-wifi-run2`; `--no-mdns-cache-patch` skips both) adds one request header to her focus-timer GET, the poll she already makes every 5-12 s (no new connection, no new lookup; the POSTs and the flashcard calls do not carry it):

```
X-HG-Status: v=1;if=61234;im=48012;pf=6123456;rssi=-58;t=41;up=3600
```

All integers: `if` internal SRAM free and `im` its lowest ever since boot (bytes), `pf` PSRAM free (bytes), `rssi` dBm, `t` chip temperature (whole degrees C), `up` seconds since boot; `bat` (percent) and `chg` (0/1) exist in the format but she does not send them. A field she cannot read, or whose value is outside its range, is left out, never guessed. The pure encoder is `hg_status_logic.h` (host test `host-tests/test_hg_status.cc`, ASan/UBSan); the sampling is `hg_status.cc`: `heap_caps_*` counters, `WifiManager::GetRssi()`, the ESP-IDF `temperature_sensor` (installed once, on the first poll; if that fails the `t` field is dropped and one warning is logged), `esp_timer_get_time()`. The line is built in a 160-byte stack buffer: no task, no heap buffer.

Decisions: the battery is left out because `Board::GetBatteryLevel` reads the PMIC over the shared I2C bus with `ESP_ERROR_CHECK`, so one I2C timeout (the camera, touch and LEDs share the bus) would reboot her from the timer task; a later patch can add it through a non-aborting read. `Board::GetTemperature` is the base-class stub on this board, hence the chip sensor directly.

The Pi side: `robot_apps.py` parses the header strictly (at most 200 characters, ASCII, `v=1` first, only integers inside the ranges above, no repeated key; any violation drops the whole header, an unknown well-formed key is ignored) and keeps the latest report per device in memory (at most 8 devices, never on disk, never logged). Only a request that passes the existing Device-Id check (well formed, on the allowlist if one is set) is looked at. `GET /xiaozhi/admin/robot-status` (admin token) returns `{"devices": [{"device_id", "age_s", "report"}]}`; the dashboard's Robot health card ([standalone-pi.md](./standalone-pi.md)) reads it. The Pi needs the updated `robot_apps.py` and `http_server.py` (restart the voice server) for the header to be picked up; without them the extra header is ignored.

Image `jenny-status-run1` = `jenny-wifi-run2` + `robot-status.patch`. In `~/stackchan-fw-build/out/jenny-status-run1/`: `SHA256SUMS` sha256 `981d9af93dadd997417824168d8e9b8c4d40d714f1aded94cd762a2a1a5a7fe1`, `xiaozhi.bin` sha256 `bf2a31fe709304bf672d6809afd1d3123edfc6fda918a7fdf9d56d144cef006f`, app partition 4.74% free. Not flashed yet (flash only on the owner's go).

```bash
# read-only plan
uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-status-run1
# backup, then app-only update (no erase: her Wi-Fi and settings are kept)
uv run --with esptool deploy/robot/flash_firmware.py --update --backup-now \
  --images ~/stackchan-fw-build/out/jenny-status-run1 \
  --expect-sums-sha256 981d9af93dadd997417824168d8e9b8c4d40d714f1aded94cd762a2a1a5a7fe1
# rollback: restore the backup that run took (previous image: jenny-wifi-run2)
uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/<timestamp>
```

Check after flashing: the card's "last seen" stays under about 15 s and RAM stays near the 55-65 KB she had before; `curl -H "X-Admin-Token: $DOTTY_ADMIN_TOKEN" http://127.0.0.1:8003/xiaozhi/admin/robot-status` on the Pi shows the raw report.

### 17i. Riding out Wi-Fi stalls (`link-resilience.patch`, `jenny-link-run1`, flashed 2026-12-08)

Measured at home on 2026-12-08: her 2.4 GHz link stalls in bursts of seconds even beside the router (-23 dBm: 14% ping loss, replies up to 1.8 s), the camera died after every 2 s stall, and once she sat **18 minutes "connected" while nothing got through** (no pings, no polls; uptime unchanged, so no reboot). The Wi-Fi driver never rescans while it believes it is connected. Two changes, applied last (after `robot-status.patch`, only with it; `--no-link-resilience-patch` leaves it out, i.e. `jenny-status-run1`):

- **Camera:** `hg_stream::kFrameSendDeadlineMs` 2000 -> 6000. Each socket write still times out after 1 s and is retried until the deadline. The Pi's sink (`vision_sink.py` `FRAME_GAP_TIMEOUT_S`) went from 4 s to 8 s so it never cuts a stream the robot is still riding out; that Pi change is harmless with older firmware. The dashboard also reconnects a stream that ended badly ([standalone-pi.md](./standalone-pi.md)).
- **Link watchdog** (`hg_link_watchdog.cc`, logic in `hg_link_watchdog_logic.h`, host test `host-tests/test_hg_link_watchdog.cc`): one endless `esp_ping` session to the gateway every 2 s (re-created when the gateway changes; task stack in PSRAM, the ping task ~2-3 KB internal), judged every 10 s. After 6 windows (60 s) with no reply at all while associated, it logs `HgLinkWatch: connected but the gateway has not answered for 60 s` and calls `esp_wifi_disconnect()`; `WifiStation`'s disconnect handler then reconnects, and scans if that fails. A gateway that has never answered on this connection (a router that ignores pings) never triggers it, and after one forced reconnect the gateway must answer again before another.

Image `jenny-link-run1` = `jenny-status-run1` + `link-resilience.patch`. In `~/stackchan-fw-build/out/jenny-link-run1/`: `SHA256SUMS` sha256 `d50ecce9ff593e900a1fbd21235fdca805f953ca628ead4dd1a9cf7f97b416d9`, `xiaozhi.bin` sha256 `1447a9e16395ff09508ef1fc6b99185fc53a14ee371ea14b6f04a50295afb85d`, app partition 5% free, no compiler warnings in the new files, `sdkconfig` and `dependencies.lock` unchanged by the build. **Flashed 2026-12-08 21:05** on the owner's go (app only; backup `~/stackchan-robot-backup/<timestamp>` taken and re-verified first; NVS, otadata and phy_init byte-identical after). First boot: Wi-Fi in 5 s, internal RAM ~70 KB free as before, no `HgLinkWatch` warning.

```bash
# read-only plan
uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-link-run1
# backup, then app-only update (no erase: her Wi-Fi and settings are kept)
uv run --with esptool deploy/robot/flash_firmware.py --update --backup-now \
  --images ~/stackchan-fw-build/out/jenny-link-run1 \
  --expect-sums-sha256 d50ecce9ff593e900a1fbd21235fdca805f953ca628ead4dd1a9cf7f97b416d9
# rollback: restore the backup that run took
uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/<timestamp>
```

Check after flashing: the camera survives a few-second stall (the dashboard's fps dips, the picture continues); her serial log shows no `HgLinkWatch` line while the link is fine; robot health RAM stays near the 55-65 KB she had before.

### 17j. Camera frames over UDP (`cam-udp.patch`, `jenny-camudp-run1`)

On TCP one lost Wi-Fi packet held back every later frame until she resent it, and her resend wait doubles each time:
on 2026-12-08 the stream still ended after a stall of more than 6 s (23:39:14), even with link-resilience's deadline.
With this patch (applied after `link-resilience.patch`, only with it; `--no-cam-udp-patch` leaves it out, i.e.
`jenny-link-run1`) she adds `X-HG-Transport: udp` to her TLS upload. A Pi that agrees (`vision_sink.py`, "Frames over
UDP") answers first with `U <port> <session> <key>`: a fresh AES-256 key for this stream, inside the pinned TLS link. She
imports it into PSA (the line is wiped), and sends each frame as datagrams of at most 1230 bytes to the Pi's UDP port 8444:

    "HGV1" | session | frame number | part | parts | AES-256-GCM(part) + tag     (nonce from the header, header = AAD)

A datagram the Wi-Fi stack cannot take now is dropped (`MSG_DONTWAIT`), never waited for; the Pi drops any frame with a
missing part, and anything that does not authenticate. Head moves, the stop and the end stay on the TLS link. The Pi ends a
UDP stream after 20 s with no complete frame (a stall alone no longer ends it). An older Pi never sends `U`: after 3 s she
streams over TLS as before. Same protection as before: nobody else on the Wi-Fi can read, forge or replay frames.
Pure rules in `hg_stream_logic.h` (`ParseUdpLine`, `PackUdpHeader`, `UdpNonce`, `UdpParts`, `ReplyReader::TakeUdp`), host
test `host-tests/test_hg_cam_udp.cc` (ASan/UBSan; `tests/test_cam_udp_patch.py` also checks its bytes against the Pi's).

Image `jenny-camudp-run1` = `jenny-link-run1` + `cam-udp.patch`. In `~/stackchan-fw-build/out/jenny-camudp-run1/`:
`SHA256SUMS` sha256 `ba19f65ab035f84b801d3d27e0f0c6eff5ee8ccc06ad39b7d012756dbcc560c3`, `xiaozhi.bin` sha256
`042931e88f63cf04b54942b5a4c948c7a07381c85ebcd1fa6c263dbfb863c28a`, app partition 5% free, no compiler warnings in the
changed files. The tree `build.sh --prepare-only` makes from pristine dj7 is identical to the one built.

```bash
uv run --with esptool deploy/robot/flash_firmware.py --plan --images ~/stackchan-fw-build/out/jenny-camudp-run1
uv run --with esptool deploy/robot/flash_firmware.py --update --backup-now \
  --images ~/stackchan-fw-build/out/jenny-camudp-run1 \
  --expect-sums-sha256 ba19f65ab035f84b801d3d27e0f0c6eff5ee8ccc06ad39b7d012756dbcc560c3
uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/<timestamp>   # rollback
```

**Flashed 2026-12-09 00:12** (backup `~/stackchan-robot-backup/20261209-001145`). First run: UDP offered and taken on every stream; one stream ran 00:19:59 onward at a steady 5.0 fps for 900+ frames with about 2% of datagrams dropped, while 10-30% of pings to her were lost each minute. On TLS, that much loss ended the stream within about a minute. The one early end (00:17:32) was a conversation starting, which is by design.

Check after flashing: her log says `streaming encrypted UDP frames (control over TLS)` and every 10 s
`frame N over UDP, M datagrams dropped so far`; the Pi logs `camera stream: started by ... (frames over UDP)`; during a
Wi-Fi stall the dashboard picture pauses and carries on instead of the stream ending.

### 17k. Voice control over pinned TLS (`voice-tls.patch`, `jenny-vtls-run1`)

With voice over UDP the audio key travels in the MQTT hello, and stock firmware on port 8883 trusts only the public CA
list, which a self-signed Pi is not on. This patch (applied after `cam-udp.patch`, only with it; `--no-voice-tls-patch`
leaves it out, i.e. `jenny-camudp-run1`) gives her board its own network object (`HgNetwork`, upstream's `EspNetwork`
except for MQTT). Its MQTT client `HgMqtt` is adapted from esp-ml307's `EspMqtt` (Apache-2.0). On port 8883 with a
pinned certificate in NVS `hg/stream_ca` (the one the camera trusts) it trusts only that certificate and dials the
cached address of a `.local` name. Any other port is upstream's plain MQTT. No library or protocol file is changed.
Rule `hg_mqtt_tls::Choose` in `hg_mqtt_tls_logic.h`, host test `host-tests/test_hg_mqtt_tls.cc`;
`tests/test_voice_tls_patch.py`. Pi side: `VOICE_TLS=true` (`docs/standalone-pi.md`).

Image `jenny-vtls-run1` = `jenny-camudp-run1` + `voice-tls.patch`, `SHA256SUMS` sha256
`68a3d7532f1dae95a0c705fb4f883633b5dc36c746863a3c94a8070cab65da0a`, `xiaozhi.bin` sha256
`7bf29d94e7722d3955a893b812ba39de5d03b8a6ef795df0f5e3b1b94960a428`, app partition 5% free. Flashed 2026-12-09 00:44
(backup `~/stackchan-robot-backup/20261209-004312`). On plain 1883 it connected as before. With `VOICE_TLS=true` her
first TLS attempt after boot timed out on a weak link (-69 dBm; the same boot phase where her plain-HTTP OTA check had
timed out on the previous boot); the client's own retry connected, and the relay showed her session on 8883.

### 17l. A bus error no longer reboots her (`i2c-no-abort.patch`, `jenny-i2c-run1`)

2026-12-09 01:23 she rebooted mid-conversation: the status bar's battery read (`Axp2101::IsCharging` ->
`I2cDevice::ReadReg`) timed out after 100 ms and `ESP_ERROR_CHECK` called `abort()`. This patch (applied last;
`--no-i2c-no-abort-patch` leaves it out, i.e. `jenny-vtls-run1`) makes `ReadReg`, `ReadRegs`, `WriteReg` and
`WriteRegs` in `boards/common/i2c_device.cc` try 3 times with a 200 ms timeout. If all three fail, the error is logged
(`I2cDevice: read 0x.. reg 0x.. failed after 3 tries`; the first 5 failures, then 1 in 100) and she carries on: a
failed read returns zeros (for the battery: "not charging" for one status refresh). Rule in `i2c_retry_logic.h`, host
test `host-tests/test_i2c_retry.cc`, `tests/test_i2c_no_abort_patch.py`.

Image `jenny-i2c-run1` = `jenny-vtls-run1` + this patch, `SHA256SUMS` sha256
`f4f2159224fe7f7b31a048549cace661b8a42ff094b7207696d16a117ada4bcb`, `xiaozhi.bin` sha256
`6f92e092f2bd30325ca2a27ab66b42cdaa2809eb9adb832150f598b3bfa66af1`. Flashed 2026-12-09 01:44 (backup
`~/stackchan-robot-backup/20261209-014406`); booted cleanly, voice control reconnected over TLS (first attempt after
boot timed out, the retry connected; seen on both TLS boots so far).

