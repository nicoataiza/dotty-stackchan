<!-- AI-drafted (Claude Sonnet 5.5); human review pending. -->
# Building the Nous-Girl firmware images

Scripts and one patch that turn a [nous-girl-stackchan](https://github.com/dax8it/nous-girl-stackchan) checkout
(`firmware-src/v3.6.7-dj7`) into the five flash images that `deploy/robot/flash_firmware.py` writes. Nothing here flashes
anything. The runbook, toolchain record and image checksums are in [`docs/nous-girl-firmware.md`](../../../docs/nous-girl-firmware.md).

| File | What it is |
|---|---|
| `build.sh` | copies the dj7 tree to a work directory, overlays the tribute art if the checkout has it, applies the wake-word patch, builds with ESP-IDF |
| `collect.sh` | copies the five images of a finished build into a new directory and writes the `SHA256SUMS` that `flash_firmware.py` requires |
| `jenny-wake-word.patch` | the wake-word change: "Hey Jenny" instead of "Hey Nous-Girl" (see below) |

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
   `--prepare-only` stops after the copy, overlay and patch so you can inspect the tree; `--no-patch` builds stock dj7 ("Hey Nous-Girl").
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
