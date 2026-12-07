# Discovery + Design: Phase 9 - Nous-Girl firmware (build only: DW-9.1 to 9.3)

## Files Found
- Source (read-only): `~/projects/stackchan/nous-girl-stackchan` commit 0e38f2a: `firmware-src/v3.6.7-dj7/` (BUILD.md, partitions/v2/16m_hg36.csv, sdkconfig, dependencies.lock, components/), `faces/tribute/nous-girl/`, `VERSIONS.md`, `docs/SPRITES.md`.
- Existing mirror targets: `deploy/robot/set_ota_url.py`, `deploy/robot/nvs_image.py`, `tests/test_robot_nvs_cli.py`.
- Server pieces: `custom-providers/xiaozhi-patches/{http_server,device_command}.py`, `receiveAudioHandle.py`, `hermes-mcp/robot/stackchan_robot/`, `docs/stock-firmware-tools.json`.
- Backup: `~/stackchan-robot-backup/20261204-011757/` (sha ok; stock table sha256 48da0866...).

## Current State
Nothing for Phase 9 existed. ESP-IDF not installed; no `/dev/ttyACM*` access for this user (not in `uucp`), so the robot was never touched.

## Gaps (plan vs reality)
- The dj7 snapshot already embeds the tribute GIFs and mouth header; only `_emote_aliases.json` differs from `faces/tribute`. `hg_face_layout.h` is not read by this snapshot.
- `HermesVoiceLLM` sends no device tools; the admin `mcp-call` route is a stock-only allow-list; `set-head-angles` hard-codes a stock tool name; the server cannot list a device's advertised tools through any admin route. So "choose by what the device advertises" became an explicit `STACKCHAN_FIRMWARE` profile.
- Fixes needing files outside Phase 9 scope are listed as open in `docs/nous-girl-firmware.md` (G1, G2).

## Code Standards
`docs/code-standards.md`: typed refusals at boundaries, fail closed, no raising into voice turns, placeholders for hosts, AI-drafted marker on docs. Applied.

## Test Infrastructure
pytest + fake flash (`tests/test_robot_nvs_cli.py` pattern); unittest-style robot tests under `hermes-mcp/robot/tests` with `FakeBackend`.

## DW Verification
| DW-ID | Done-When Item | Status | Test Cases |
|---|---|---|---|
| DW-9.1 | firmware builds reproducibly; checksums recorded | COVERED | two real builds (identical modulo build time); `load_regions` accepts the real images; `test_DW_9_3_*` image validation |
| DW-9.2 | compatibility report lists every gap; blocking gaps fixed server-side | COVERED (G1/G2 partly open, outside scope) | `tests/test_robot_firmware_tools.py`, `hermes-mcp/robot/tests/test_robot_profiles.py` (`test_DW_9_2_*`) |
| DW-9.3 | flash script refuses without verified backup; restore tested on fake flash | COVERED | `tests/test_robot_firmware_flash.py` (`test_DW_9_3_*`, restore returns byte-equal) |
| DW-9.4 | owner flash | OWNER-PENDING | not run |

**All build-only items COVERED:** YES

## Design Decisions
- `flash_firmware.py` reuses `set_ota_url` (Refusal, EsptoolFlash, verify_backup, check_security, parse_partition_table); `GuardedFlash` allows only six esptool commands; image set is trusted only through its own `SHA256SUMS` and the documented `16m_hg36` table; known device layouts: stock V1.6.2 (by table sha) or Nous-Girl.
- Backup gate: exactly one of `--backup-now` (read, consistency check, write 600 + sha sidecar, re-read from disk) or `--confirm-backup` (existing `verify_backup`).
- Profiles in `hermes-mcp/robot/stackchan_robot/profiles.py`: default stock (no change for the live Pi), unknown name refused.

## Prerequisites
- [x] ESP-IDF v6.1 installed in `~/esp` without sudo; gperf/ccache/dfu-util were not needed.
- [x] Build outside git in `~/stackchan-fw-build/`.

## Recommendation
BUILD (done).
