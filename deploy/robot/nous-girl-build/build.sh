#!/usr/bin/env bash
# AI-drafted (Claude Sonnet 5.5); human review pending.
# Prepare a copy of the nous-girl-stackchan v3.6.7-dj7 firmware tree and build it. Never flashes anything.
#
# usage: IDF_PATH=<esp-idf v6.1 checkout> build.sh <nous-girl-stackchan checkout> <work dir> [--prepare-only] [--no-patch] [--no-timer-patch] [--no-menu-patch] [--no-anki-patch] [--no-sync-patch] [--no-perf-patch] [--no-mww-patch] [--no-stream-patch] [--no-wifi-add-patch] [--no-mdns-cache-patch] [--no-robot-status-patch] [--no-link-resilience-patch] [--no-cam-udp-patch] [--no-voice-tls-patch] [--no-i2c-no-abort-patch] [--diag]
#
#   <work dir>/fw   is created as a COPY of <checkout>/firmware-src/v3.6.7-dj7 (the checkout is only read).
#   The personal-use tribute art is overlaid if, and only if, the checkout has faces/tribute/nous-girl/.
#   jenny-wake-word.patch, then focus-timer-overlay.patch, then focus-timer-menu.patch, then anki-deck-menu.patch (all next to this script) are applied
#   unless --no-patch is given; --no-timer-patch applies only the wake-word patch (the build before the focus timer);
#   --no-menu-patch stops after the overlay (the focus timer without the Settings > Focus timer page, i.e. jenny-timer-run2).
#   --no-anki-patch leaves out Settings > Flashcards (the build before it, i.e. jenny-timer-run3).
#   anki-sync.patch (the Sync button on that page) comes right after it; --no-sync-patch leaves it out (the build before it, i.e. jenny-perf-run1).
#   perf-tune.patch (LVGL refresh period 16 ms, LVGL built -O2) is applied last by default; --no-perf-patch leaves it out (i.e. jenny-anki-run1).
#   mww-tflm.patch + mww-engine.patch (microWakeWord, the light "Hey Jenny" detector, off until Settings > Wake words turns it on)
#   come after perf-tune.patch, then mww_model_header.py installs the model named by $MWW_MANIFEST (default
#   ../mww-training/models/hey_jenny.json); pmic-i2c.patch (the power-key poll no longer reboots her on one I2C timeout) comes with
#   them. --no-mww-patch leaves all four out (i.e. jenny-camfix-run1). They need perf-tune.patch.
#   camera-stream.patch (self.camera.stream: the live camera to the Pi dashboard, only with the light wake word) comes
#   last, after pmic-i2c.patch; --no-stream-patch leaves it out (i.e. jenny-mww-run2). It needs the mww patches. mdns-cache.patch (a .local server resolved once, reused) goes after every other patch and needs the full chain; --no-mdns-cache-patch leaves it out (i.e. jenny-wifi-run1). robot-status.patch (the status header on her poll) goes right after it and only with it (--no-mdns-cache-patch skips both); --no-robot-status-patch leaves it out (i.e. jenny-wifi-run2). link-resilience.patch (camera rides out 6 s stalls; a Wi-Fi link that passes nothing for 60 s is redone) goes last, only with robot-status.patch; --no-link-resilience-patch leaves it out (i.e. jenny-status-run1). cam-udp.patch (camera frames as AES-256-GCM UDP datagrams, key over the pinned TLS link) goes after it, only with it; --no-cam-udp-patch leaves it out (i.e. jenny-link-run1). voice-tls.patch (voice-control MQTT over TLS, pinned to the camera's certificate, when the Pi says port 8883) goes after it, only with it; --no-voice-tls-patch leaves it out (i.e. jenny-camudp-run1). i2c-no-abort.patch (a failed I2C read or write is retried, then survived, never abort()) goes after it, only with it; --no-i2c-no-abort-patch leaves it out (i.e. jenny-vtls-run1).
#   --diag additionally applies diag-measure.patch (the measurement build: HgDiag log lines every 10 s; needs the overlay patch).
#   --prepare-only stops before the build, so you can diff the tree.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${IDF_PATH:?set IDF_PATH to your ESP-IDF v6.1 checkout (the one install.sh esp32s3 was run in)}"
[[ $# -ge 2 ]] || { sed -n '2,21p' "${BASH_SOURCE[0]}" >&2; exit 2; }
checkout="$(cd "$1" && pwd)"; work="$(realpath -m "$2")"; shift 2   # absolute: the lock check below runs from inside $fw
prepare_only=0; patch_it=1; timer_patch=1; menu_patch=1; anki_patch=1; sync_patch=1; perf_patch=1; mww_patch=1; stream_patch=1; diag_patch=0; wifi_add_patch=1; mdns_cache_patch=1; robot_status_patch=1; link_patch=1; cam_udp_patch=1; voice_tls_patch=1; i2c_patch=1
for a in "$@"; do
  case "$a" in
    --prepare-only) prepare_only=1 ;;
    --no-patch) patch_it=0 ;;
    --no-timer-patch) timer_patch=0 ;;
    --no-menu-patch) menu_patch=0 ;;
    --no-anki-patch) anki_patch=0 ;;
    --no-sync-patch) sync_patch=0 ;;
    --no-perf-patch) perf_patch=0 ;;
    --no-mww-patch) mww_patch=0 ;;
    --no-stream-patch) stream_patch=0 ;;
    --no-wifi-add-patch) wifi_add_patch=0 ;;
    --no-mdns-cache-patch) mdns_cache_patch=0 ;;
    --no-robot-status-patch) robot_status_patch=0 ;;
    --no-link-resilience-patch) link_patch=0 ;;
    --no-cam-udp-patch) cam_udp_patch=0 ;;
    --no-voice-tls-patch) voice_tls_patch=0 ;;
    --no-i2c-no-abort-patch) i2c_patch=0 ;;
    --diag) diag_patch=1 ;;
    *) echo "unknown option $a" >&2; exit 2 ;;
  esac
done

src="$checkout/firmware-src/v3.6.7-dj7"
[[ -d "$src" ]] || { echo "$src not found: is $checkout a nous-girl-stackchan checkout?" >&2; exit 1; }
fw="$work/fw"
[[ ! -e "$fw" ]] || { echo "$fw already exists; remove it or pick a new work dir (the build must start from a clean copy)" >&2; exit 1; }
mkdir -p "$work"
cp -a "$src" "$fw"

art="$checkout/faces/tribute/nous-girl"
if [[ -d "$art" ]]; then
  cp "$art"/gifs/* "$fw/fairy-assets/"
  cp "$art/hg_mouth_frames.h" "$fw/main/boards/m5stack/core-s3/"
  echo "overlaid the tribute art from the checkout (personal use only; do not publish the result)"
fi

if [[ $patch_it -eq 1 ]]; then
  (cd "$fw" && patch -p1 < "$here/jenny-wake-word.patch")
  if [[ $timer_patch -eq 1 ]]; then
    (cd "$fw" && patch -p1 < "$here/focus-timer-overlay.patch")
    if [[ $menu_patch -eq 1 ]]; then
      (cd "$fw" && patch -p1 < "$here/focus-timer-menu.patch")
      if [[ $anki_patch -eq 1 ]]; then
        (cd "$fw" && patch -p1 < "$here/anki-deck-menu.patch")
        if [[ $sync_patch -eq 1 ]]; then
          (cd "$fw" && patch -p1 < "$here/anki-sync.patch")
        fi
      fi
    fi
  fi
fi
if [[ $patch_it -eq 1 ]]; then
  [[ $perf_patch -eq 0 ]] || (cd "$fw" && patch -p1 < "$here/perf-tune.patch")
  if [[ $mww_patch -eq 1 ]]; then
    [[ $timer_patch -eq 1 && $menu_patch -eq 1 && $anki_patch -eq 1 && $sync_patch -eq 1 && $perf_patch -eq 1 ]] || { echo "the mww patches need the full chain up to perf-tune.patch (or pass --no-mww-patch)" >&2; exit 2; }
    manifest="${MWW_MANIFEST:-$here/../mww-training/models/hey_jenny.json}"
    [[ -f "$manifest" ]] || { echo "no wake-word model manifest at $manifest (train one: deploy/robot/mww-training, or pass --no-mww-patch)" >&2; exit 2; }
    (cd "$fw" && patch -p1 < "$here/mww-tflm.patch")
    (cd "$fw" && patch -p1 < "$here/mww-engine.patch")
    # pmic-i2c.patch: the power-key poll (every 100 ms, shared I2C bus) skips a failed transfer instead of aborting.
    (cd "$fw" && patch -p1 < "$here/pmic-i2c.patch")
    python3 "$here/mww_model_header.py" "$manifest" "$fw"
    [[ $stream_patch -eq 0 ]] || (cd "$fw" && patch -p1 < "$here/camera-stream.patch")
  fi
  if [[ $diag_patch -eq 1 ]]; then
    [[ $timer_patch -eq 1 ]] || { echo "--diag needs the focus-timer overlay patch (it hooks next to it)" >&2; exit 2; }
    (cd "$fw" && patch -p1 < "$here/diag-measure.patch")
  fi
  # wifi-add.patch: the MCP tool self.wifi.add_network (adds a network to her saved list, never switches or removes;
  # see docs/nous-girl-firmware.md). Applied after --diag, whose hunks sit next to its anchors; it needs none of the other patches.
  [[ $wifi_add_patch -eq 0 ]] || (cd "$fw" && patch -p1 < "$here/wifi-add.patch")
  # mdns-cache.patch: hg_host_cache (a ".local" server is resolved once, reused until it expires or a connect fails); hooks the
  # overlay's Exchange and camera-stream's Open, so it needs the whole chain (see docs/nous-girl-firmware.md). Applied last.
  if [[ $mdns_cache_patch -eq 1 ]]; then
    [[ $timer_patch -eq 1 && $menu_patch -eq 1 && $anki_patch -eq 1 && $sync_patch -eq 1 && $perf_patch -eq 1 && $mww_patch -eq 1 && $stream_patch -eq 1 ]] || { echo "mdns-cache.patch needs the full chain incl. camera-stream.patch (or pass --no-mdns-cache-patch)" >&2; exit 2; }
    (cd "$fw" && patch -p1 < "$here/mdns-cache.patch")
  fi
  # robot-status.patch: hg_status (the status header on her focus-timer poll: memory, Wi-Fi, chip temperature, uptime). Its
  # hunks sit on the overlay's Poll() as mdns-cache.patch leaves it, so it goes with that patch: --no-mdns-cache-patch skips both.
  if [[ $robot_status_patch -eq 1 && $mdns_cache_patch -eq 1 ]]; then
    (cd "$fw" && patch -p1 < "$here/robot-status.patch")
  fi
  # link-resilience.patch: hg_link_watchdog (redo a Wi-Fi link that passes nothing) + a 6 s camera frame deadline. Its hunks
  # sit on camera-stream.patch's hg_stream_logic.h and next to wifi-add.patch's lines, so it goes last, with robot-status.patch.
  if [[ $link_patch -eq 1 && $robot_status_patch -eq 1 && $mdns_cache_patch -eq 1 ]]; then
    (cd "$fw" && patch -p1 < "$here/link-resilience.patch")
  fi
  # cam-udp.patch: camera frames as encrypted UDP datagrams (a lost packet skips a frame instead of stalling the stream);
  # the key comes over the pinned TLS link. Its hunks sit on link-resilience.patch's hg_stream_logic.h, so it goes after it.
  if [[ $cam_udp_patch -eq 1 && $link_patch -eq 1 && $robot_status_patch -eq 1 && $mdns_cache_patch -eq 1 ]]; then
    (cd "$fw" && patch -p1 < "$here/cam-udp.patch")
  fi
  # voice-tls.patch: her MQTT (voice control) link over TLS, trusting only the pinned certificate, when the Pi's OTA
  # reply says port 8883 (VOICE_TLS=true). Its board hunk sits next to link-resilience.patch's include, so it goes last.
  if [[ $voice_tls_patch -eq 1 && $cam_udp_patch -eq 1 && $link_patch -eq 1 && $robot_status_patch -eq 1 && $mdns_cache_patch -eq 1 ]]; then
    (cd "$fw" && patch -p1 < "$here/voice-tls.patch")
  fi
  # i2c-no-abort.patch: boards/common/i2c_device.cc retries a bus error and carries on instead of abort() (a timed-out
  # battery read rebooted her mid-conversation, 2026-12-09). Independent of the others; applied last to keep the order.
  if [[ $i2c_patch -eq 1 && $voice_tls_patch -eq 1 && $cam_udp_patch -eq 1 && $link_patch -eq 1 && $robot_status_patch -eq 1 && $mdns_cache_patch -eq 1 ]]; then
    (cd "$fw" && patch -p1 < "$here/i2c-no-abort.patch")
  fi
fi
[[ $prepare_only -eq 0 ]] || { echo "prepared $fw"; exit 0; }

# keep the checked-in lock files honest: they must not change during the build
( cd "$fw" && sha256sum sdkconfig dependencies.lock ) > "$work/inputs-before.sha256"

# shellcheck disable=SC1091
. "$IDF_PATH/export.sh" >/dev/null
cd "$fw"
idf.py --version
idf.py -B build -DIDF_TARGET=esp32s3 '-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.defaults.cores3-k151' -DBOARD_NAME=m5stack-core-s3 build

( sha256sum sdkconfig dependencies.lock | diff - "$work/inputs-before.sha256" ) \
  || echo "WARNING: sdkconfig or dependencies.lock changed during the build" >&2
