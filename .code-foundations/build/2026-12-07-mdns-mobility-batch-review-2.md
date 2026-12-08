# Batch Review 2: Item A (00e13eb) and Item B (6c11b45)

## Executed Results
- `ci-tests.sh tests/test_deploy_pi.py tests/test_robot_firmware_tools.py tests/test_focus_timer_firmware_patch.py`: ruff clean, 135 passed.
- Full `ci-tests.sh`: ruff clean, 317 passed (+ dotty-behaviour run, coverage 89% over the 56% floor).
- Own fuzz of `default_address()` (16 hostnames x detect_ip in {"10.0.0.5",""}): every non-error return fullmatches `HOST_RE`; invalid labels (`my_pi`, "", `Pi Zero`, `-a`, `a-`, 64 x, unicode, `a\n`, ".") give the IP, or ConfigError when no IP. `a.b.c` gives `a.local` (short name). `main --init-env` with hostname `my_pi` and no IP returns 2 and `.env` does not exist.

## Item A: Phase 1 fix-forward
- Edge case (invalid DNS label must not produce a broken PI_IP): PASS. `LABEL_RE` (render_config.py:~155) is applied with `fullmatch` before `.local` is appended; the fallback IP is re-checked against `HOST_RE`; otherwise ConfigError. `init_env` calls `detect()` before `write_private`, so a failure leaves no `.env`; `main` maps ConfigError to exit 2. Tests: `test_DW_1_3_invalid_hostname_*`, `..._and_no_ip_is_a_clear_error` (assert rc 2 and no file).
- DW-1.3 (init_env without PI_IP writes `PI_IP=<hostname>.local`; IP path still validates): PASS. `test_DW_1_3_init_env_without_an_address_writes_hostname_local`, `test_DW_1_3_default_address_plain_hostname`, and `validate({... "PI_IP": "<LAN_IP>"})` pass.
- Defensive notes (no FAIL): `HOST_RE` uses `.match` with `$`, so a PI_IP with a trailing newline would pass; not reachable from `default_address()` and not a listed requirement.
- Verdict A: PASS.

## Item B: Phase 7 docs
### DW-7.1: PASS
- File exists with the six topics: sections 1 (one-time setup), 2 (venue), 3 (four WiFi ways: dashboard form, ssh+nmcli, hotspot anchor, ethernet/keyboard), 4 (recovery), 5 (multicast, captive portal, client isolation), 6 (name collisions).
- Linked from `docs/README.md:31` and `docs/standalone-pi.md:108,185`. AI-drafted marking present (header comment + banner linking AI_TRANSPARENCY.md). All relative links (AI_TRANSPARENCY, standalone-pi, nous-girl-firmware, SETUP) resolve.
- Accuracy checks, all matching code:
  - Anchor: `wifi-helper.sh` sets priority -10 only when `anchor` is true. `_wifi_robot` never passes anchor, so the robot gets an ordinary network. The checkbox is `name="anchor"` in `wifi.html`. Matches.
  - Route `/ui/pi/wifi` (router prefix `/ui/pi`), card under the Robot tab. Matches.
  - Row statuses saved / refused:<code> / not_connected / not_supported / timeout / unreachable match `_robot_add`, `_WIFI_NOTES` and `_wake_and_retry`. The wake-and-retry-once behaviour matches.
  - Robot error codes `current_network`, `list_full`, `invalid_ssid`, `invalid_password` and the 10-network limit match `wifi-add.patch`.
  - Polkit command matches the comment in `wifi-polkit.rules`. `install.sh` creates the user unit `stackchan-pi-wifi`.
  - Flash and OTA flags (`--plan`, `--update`, `--backup-now`, `--restore`, `--write URL --confirm-backup`) exist in the argparse of `flash_firmware.py` and `set_ota_url.py`.
  - mdns cache: 7-14 s stream breaks without the cache, as stated in 17f. `mdns-cache.patch` resolves once and reuses for 10 minutes.
  - `init-env` default and the :8443 pinned-cert camera stream match code and docs.
  - Factory portal `Xiaozhi-XXXX` / 192.168.4.1 matches SETUP.md.
- The firmware doc 17g quotes hash `5ec7c200...c032b`, plus the plan / update / rollback commands.

### DW-7.2: FAIL
`git diff pi...HEAD` added lines still contain the forbidden strings:
- `<HOME_SSID>` (a real SSID): `.code-foundations/build/2026-12-07-mdns-mobility-phase-4-discovery.md` ("netplan-wlan0-<HOME_SSID_5G>").
- `<LAN_IP>` (20 added lines):
  - `.code-foundations/build/2026-12-07-mdns-mobility-phase-3b-review.md` (TRACE line).
  - `deploy/robot/nous-girl-build/host-tests/test_hg_host_cache.cc` (many).
  - `tests/test_deploy_pi.py` (`<LAN_IP>` and `<LAN_IP>`).
- `taila4ae53`: none found.
- The hash and flash/rollback commands in the firmware doc are present (satisfied).

## Cross-check: PASS
`stackchan-pi.local` and `http://stackchan-pi.local:8003/xiaozhi/ota/` agree between travelling.md, `set_ota_url.py` usage, standalone-pi.md, and the earlier batch evidence (OTA reply `ws://stackchan-pi.local:8000/xiaozhi/v1/`).

## Correctness dimensions / loaded skills
- Error handling (EH-1, EH-5), boundaries, security (SE-1) for `default_address`/`init_env`: PASS, no silent fallthrough. A bad hostname with no IP fails loudly before any write.
- Concurrency, resources: N/A (single-shot CLI).
- Defensive programming: external input (hostname, socket) validated at the barricade. No assertions with side effects, no empty catches (`detect_ip` returns "" on OSError, which is surfaced as ConfigError downstream).

## Notes (non-blocking)
- `wifi-polkit.rules` hardcodes `subject.user == "nic"`. travelling.md installs the file as-is and uses `<PI_USER>` elsewhere, so a Pi user other than `nic` would get `nmcli_failed` without the doc saying so.
- travelling.md section 2: `timeout` on the Pi row really means the WiFi helper did not answer (check `stackchan-pi-wifi.service`), not a network mismatch.
- Kid Mode blocks the wake path (`not_connected`); not mentioned.
- `<!-- evidence: Phase 6 ... -->` placeholder remains in travelling.md (stated to come later).

## Issues
1. DW-7.2: forbidden strings in the branch diff.
   - Files: `.code-foundations/build/2026-12-07-mdns-mobility-phase-4-discovery.md` (<HOME_SSID>); `.code-foundations/build/2026-12-07-mdns-mobility-phase-3b-review.md`, `deploy/robot/nous-girl-build/host-tests/test_hg_host_cache.cc`, `tests/test_deploy_pi.py` (<LAN_IP>).
   - Demonstrated by: `git diff pi...HEAD | grep -E '192\.168\.1\.|<HOME_SSID>'` (20 added lines).
   - Fix: replace the SSID with `<home-ssid>`; use documentation addresses (192.0.2.x / 10.x) in the tests and the review text; re-run the tests (`test_hg_host_cache.cc` host tests as well).

**Verdict: FAIL (DW-7.2 scrub of the branch diff). Item A PASS; DW-7.1 PASS; cross-check PASS.**
