<!-- AI-drafted (Claude Sonnet 5.5); human review pending. -->
# Building the Nous-Girl firmware images

Scripts and two patches that turn a [nous-girl-stackchan](https://github.com/dax8it/nous-girl-stackchan) checkout
(`firmware-src/v3.6.7-dj7`) into the five flash images that `deploy/robot/flash_firmware.py` writes. Nothing here flashes
anything. The runbook, toolchain record and image checksums are in [`docs/nous-girl-firmware.md`](../../../docs/nous-girl-firmware.md).

| File | What it is |
|---|---|
| `build.sh` | copies the dj7 tree to a work directory, overlays the tribute art if the checkout has it, applies the wake-word patch, then the focus-timer overlay patch, then the focus-timer menu patch, builds with ESP-IDF |
| `collect.sh` | copies the five images of a finished build into a new directory and writes the `SHA256SUMS` that `flash_firmware.py` requires |
| `jenny-wake-word.patch` | the wake-word change: "Hey Jenny" instead of "Hey Nous-Girl" (see below) |
| `focus-timer-overlay.patch` | the focus timer on her screen: countdown badge, local alert at zero, Pi polling (see below) |
| `focus-timer-menu.patch` | Settings > Focus timer: presets 5, 15, 25, 50 min and Stop, sent to the Pi with a per-device key (see below) |
| `anki-deck-menu.patch` | Settings > Flashcards: pick the Anki study deck from a scrollable list (applied fourth; `--no-anki-patch` leaves it out; see `docs/nous-girl-firmware.md` section 12) |
| `anki-sync.patch` | the **Sync with AnkiWeb** button on that page (applied fifth, right after it; `--no-sync-patch` leaves it out; see `docs/nous-girl-firmware.md` section 14) |
| `perf-tune.patch` | applied last by default (`--no-perf-patch` leaves it out): "Hey Jenny" becomes the only wake word (the Jarvis WakeNet model is no longer built into the assets image, so the `assets` partition must be written too), Eye tracking becomes a Settings > Head switch that is off by default and stops the camera stream when off (a photo wakes it for 0.6 s), and the tracker checks 8x less often while nobody is there; the round-1 LVGL `-O2` and 16 ms refresh and a trial codec trim were measured to do nothing and are gone (see `docs/nous-girl-firmware.md` section 13) |
| `mww-tflm.patch`, `mww-engine.patch` | microWakeWord, the light "Hey Jenny" detector on TensorFlow Lite Micro, chosen by Settings > Wake words > Light wake word (applied after `perf-tune.patch`; `mww_model_header.py` installs the model; `--no-mww-patch` leaves them, `pmic-i2c.patch` and `camera-stream.patch` out; see `docs/nous-girl-firmware.md` section 16) |
| `pmic-i2c.patch` | the power-key poll (every 100 ms, shared I2C bus) skips one failed transfer instead of aborting, so one I2C timeout no longer reboots her (comes with the mww patches) |
| `camera-stream.patch` | applied last: `self.camera.stream`, the live camera pushed to the Pi dashboard (only with the light wake word; red lights while it runs; `end_chat` ends the conversation after her reply); `--no-stream-patch` leaves it out (see `docs/nous-girl-firmware.md` section 17) |
| `link-resilience.patch` | applied last, with `robot-status.patch`: the camera's frame send deadline 2 s -> 6 s, and `hg_link_watchdog` (a Wi-Fi link that is up but has answered no gateway ping for 60 s is dropped so she reconnects); `--no-link-resilience-patch` leaves it out (see `docs/nous-girl-firmware.md` section 17i) |
| `cam-udp.patch` | applied after `link-resilience.patch`: camera frames as AES-256-GCM UDP datagrams (key over the pinned TLS link; a lost datagram skips a frame instead of stalling the stream); `--no-cam-udp-patch` leaves it out (see `docs/nous-girl-firmware.md` section 17j) |
| `voice-tls.patch` | applied after `cam-udp.patch`: her voice-control MQTT link over TLS, trusting only the pinned certificate, when the Pi says port 8883 (`VOICE_TLS=true`); `--no-voice-tls-patch` leaves it out (section 17k) |
| `i2c-no-abort.patch` | applied last: a failed I2C read or write is retried 3 times, then logged and survived instead of `abort()` (section 17l); `--no-i2c-no-abort-patch` leaves it out |
| `diag-measure.patch` | optional measurement build (`build.sh ... --diag`, never applied by default): an `HgDiag` log line set every 10 s with per-task CPU, LVGL refresh/flush timing, touch-to-frame latency, scheduler lateness and heap low-water marks, plus the flushed area per refresh and a top-N table of LVGL functions by self time (LVGL's profiler hooks, `main/display/hg_prof_hooks.h`) (section 13) |
| `host-tests/test_hg_timer.cc` | host-side (g++) test of the overlay's pure logic; run by `tests/test_focus_timer_firmware_patch.py` |
| `host-tests/test_hg_timer_menu.cc` | host-side test of the menu's pure logic (request, reply classes, page text, queue); run by `tests/test_focus_timer_menu_patch.py` |
| `host-tests/test_hg_anki_sync.cc` | host-side test of the Sync button's pure logic (reply sync fields, request, texts, the bounded follow-up reads); run by `tests/test_anki_sync_menu_patch.py` on the header the two flashcard patches build |
| `host-tests/test_hg_diag.cc` | host-side test of the measurement build's pure logic (statistics, CPU-share arithmetic, integer formatting, the profiler table); run by `tests/test_perf_diag_patches.py` |
| `host-tests/test_hg_perf.cc` | host-side test of `perf-tune.patch`'s idle-throttle logic; run by `tests/test_perf_diag_patches.py` |
| `host-tests/test_hg_cam_udp.cc` | host-side test of the UDP frame rules (`ParseUdpLine`, header and nonce packing); run by `tests/test_cam_udp_patch.py` |
| `host-tests/test_hg_mqtt_tls.cc` | host-side test of the MQTT transport rule; run by `tests/test_voice_tls_patch.py` |
| `host-tests/test_hg_link_watchdog.cc` | host-side test of the watchdog's decision (`hg_link_watchdog_logic.h`); run by `tests/test_link_resilience_patch.py` |
| `host-tests/test_hg_stream.cc` | host-side test of the live camera's pure logic (`hg_stream_logic.h`: start check, stream URL, header safety, framing, pacing, session; `hg_end_chat.h`); run by `tests/test_camera_stream_patch.py` |

## What is not in this repository

**The tribute art is not included, and no firmware binary is.** The tribute face (GIFs, `hg_mouth_frames.h`, sprite sheets) is fan art
of Nous Research's Nous-Girl character, excluded from the MIT licence and **for personal, non-commercial use only**. It comes from
your own nous-girl-stackchan checkout (`faces/tribute/nous-girl/`) and the resulting images must not be published. Keep builds
outside git (`~/stackchan-fw-build/` is the convention here). The nous-girl checkout is only read, never modified.

## Steps

1. **ESP-IDF v6.1** (the version every Nous-Girl build used), once:
   ```sh
   git clone -b v6.1 --depth 1 --recursive --shallow-submodules https://github.com/espressif/esp-idf.git ~/esp/esp-idf-v6.1
   ~/esp/esp-idf-v6.1/install.sh esp32s3
   ```
2. **A nous-girl-stackchan checkout** at the commit recorded in the runbook, wherever you keep it (`<NOUS_GIRL_CHECKOUT>` below).
3. **Build** (the first run downloads the ESP-IDF components; the recorded Jenny build took about 4 minutes from an empty work directory on the build workstation):
   ```sh
   IDF_PATH=~/esp/esp-idf-v6.1 deploy/robot/nous-girl-build/build.sh <NOUS_GIRL_CHECKOUT> ~/stackchan-fw-build/src-jenny
   ```
   The tree is built in `~/stackchan-fw-build/src-jenny/fw`. `build.sh` refuses to reuse an existing directory, so a build always starts from a clean copy.
   `--prepare-only` stops after the copy, overlay and patch so you can inspect the tree; `--no-patch` builds stock dj7 ("Hey Nous-Girl"); `--no-timer-patch` applies only the wake-word patch (the previous Jenny build); `--no-menu-patch` stops after the overlay (`jenny-timer-run2`). `--no-perf-patch` leaves out the performance tuning (the build before it is `jenny-anki-run1`); `--no-mww-patch` leaves out microWakeWord, the I2C fix and the live camera (`jenny-camfix-run1`); `--no-stream-patch` leaves out only the live camera (`jenny-mww-run2`); `--diag` adds the measurement patch.
4. **Collect** the five images and their checksums:
   ```sh
   deploy/robot/nous-girl-build/collect.sh ~/stackchan-fw-build/src-jenny ~/stackchan-fw-build/out/jenny-run1
   ```
   It refuses a non-empty output directory, so a recorded image set is never overwritten.
5. **Record** the output of `collect.sh`, the `idf.py --version` line and `sha256sum` of `SHA256SUMS` (the one value `flash_firmware.py --expect-sums-sha256` pins).
6. **Flash** with `flash_firmware.py`: `--plan` first, then `--update --backup-now` on a robot that already runs this firmware, or `--write --backup-now` for a first install. See the runbook.

## The wake-word patch

`jenny-wake-word.patch` is a unified diff against the pristine `v3.6.7-dj7` tree (apply it with `patch -p1` from the tree root; `build.sh` does this). It changes two files:

* `main/audio/wake_words/custom_wake_word.cc`: the custom phrase on the `hg` / `ww_nous` switch becomes `"hey jenny"` plus the sound-alike `"hey jeannie"`, both reported to the server as `Hey Jenny`. Spelled for MultiNet7's English G2P as in the upstream [WAKE-WORDS.md](https://github.com/dax8it/nous-girl-stackchan/blob/main/docs/WAKE-WORDS.md): real English words, lowercase, no punctuation. Espressif's `multinet_g2p.py` gives `hey jenny` -> `hd qfNm;` and `hey jeannie` -> `hd qmNm;` (short vowel versus long e), so the second line catches the other way of saying the name.
* `main/boards/m5stack/core-s3/hg_settings.cc`: the Settings > Wake words label reads "Hey Jenny".

The NVS key stays `ww_nous` (default on), so Hey Jenny is on by default and a robot that already has the switch saved keeps its choice. Hey Jarvis (WakeNet9) and the sensitivity setting are untouched. To use another name, edit the two `push_back` lines and the label and regenerate the patch with `git diff --no-index`.

To check the spelling before a build: `pip install g2p_en pandas numpy`, then `python multinet_g2p.py -t "hey jenny"` from `managed_components/espressif__esp-sr/tool/` in the built tree.

## The focus-timer patch

`focus-timer-overlay.patch` (also `patch -p1` from the tree root, applied by `build.sh` after the wake-word patch; the two touch different files) adds three files under `main/boards/m5stack/core-s3/` and wires them into `m5stack_core_s3.cc`:

* `hg_timer_logic.h`: pure C++ (no ESP-IDF, no LVGL): derives the Pi URL from the saved `wifi.ota_url` (plain `http://host[:port]` only), builds the request and splits the reply, parses the Pi's reply, formats the clock, and the `Tracker` that decides what to show and when to alert (exactly once per timer, keyed on the timer's `id`, never for one that ended over 2 minutes ago). Host-tested.
* `hg_timer_overlay.h/.cc`: a priority-1 task that stays idle for the first 30 s after boot, then polls `GET <Pi>/xiaozhi/apps/focus-timer` on a plain socket (about every 5 s while idle, backing off on errors), draws the badge and the "Time's up" card on LVGL's top layer, plays the existing `success` chime, and keeps the last alerted id in NVS.
* `m5stack_core_s3.cc`: starts the task (with the LED hook), and a tap dismisses the alert.

**History: `jenny-timer-run1` crash-looped on the robot** (use-after-free in the ml307 `HttpClient` the first version polled with: its receive task outlived the client); it was rolled back to `jenny-run1`. This patch is the fixed version, built as `jenny-timer-run2` (plain socket, 30 s boot settle). Root cause and evidence: `docs/nous-girl-firmware.md` section 10. Not yet verified on the robot.

No sound, picture or model is added, so the assets image does not change and `flash_firmware.py --update` writes the app only. Design, limits and the owner's check list: `docs/nous-girl-firmware.md` section 10. Run the host test alone: extract the header (`tests/test_focus_timer_firmware_patch.py` does it from the patch) and `g++ -std=c++17 -fsanitize=address,undefined -I <dir> host-tests/test_hg_timer.cc`.

## The focus-timer menu patch

`focus-timer-menu.patch` (applied third, `patch -p1` from the tree root; it builds on the files the overlay patch creates) adds a **Focus timer** page to her Settings and the key plumbing it needs:

* `hg_timer_menu_logic.h` (new, pure C++, host-tested): the POST request builder (refuses to build one without a 64-hex key, a device id and a valid body), the reply splitter and status classes (ok, not authorised, too fast, refused, Pi error, unreachable...), the one-line texts for the 2" screen, and `ActionSlot`, the one-place queue between the tap and the overlay task (a newer press replaces an older one; a press made mid-conversation waits up to 8 s for her to be idle).
* `hg_timer_overlay.cc/.h`: the overlay task's socket code is now `Exchange()` (the same proven plain-socket code the poll used, shared), the poll and a new `Send()` sit on top of it. `Request()` only stores a command and wakes the task (safe from the LVGL tap, never touches the network); the task sends it while she is idle and updates the badge from the reply. The key is read from NVS `hg/apps_tok` at send time and wiped from the buffer after the request is built; it is never logged. Stack 6144 to 7168 bytes.
* `hg_settings.cc`: the tile, the page (presets, Stop, a status line and a result line that follow the overlay once a second through an LVGL timer that dies with the page) and the voice tool's page list.
* `ota.cc`: stores `apps.token` from the OTA reply into NVS `hg/apps_tok` when it is exactly 64 hex digits and differs from what is stored; an OTA reply without it leaves the stored key alone.

Security design, the exposure of plain-HTTP key delivery and the owner's steps: `docs/nous-girl-firmware.md` section 11.

To regenerate the patch after editing a built tree: `git diff --no-index` the pristine tree against it, once per file (new files against `/dev/null`), and rewrite the paths to `a/main/...` and `b/main/...`.
