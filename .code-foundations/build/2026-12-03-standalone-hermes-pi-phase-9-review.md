# Review: Phase 9 - Nous-Girl firmware build, compatibility and flash/restore tooling

## Executed Results (Step 0)
- `ruff check .` -> **1 error**: F401 `hashlib` imported but unused, `deploy/robot/flash_firmware.py:26` (auto-fixable).
- `pytest -q tests/test_robot_firmware_flash.py tests/test_robot_firmware_tools.py hermes-mcp/robot --cov=...` -> 129 passed. Coverage: `flash_firmware.py` 100%, `profiles.py` 100%, `tools.py` 100%, `server.py` 100%, `selftest.py` 100%. `set_ota_url.py` 48% and `nvs_image.py` 17% are pre-existing and out of this phase.
- `make check` -> 317 passed, coverage 88.57% (floor 56%).
- Own adversarial runs (scratchpad scripts, fake flash only; the robot was never touched): `load_regions` on the real `tribute-run1` and `tribute-run2` (both accepted); `check_restore_file` on the real owner backup `20261204-011757` (accepted, layout detected as `stock-v1.6.2`, so the hard-coded `STOCK_TABLE_SHA256` matches the real backup); a `subprocess.TimeoutExpired` injected in the app write after the erase (see Issue 2); a device already on the Nous layout run with `--backup-now`.

## Requirement Fulfillment

### DW-9.1
PREMISE:  the firmware builds reproducibly; image checksums are recorded.
EVIDENCE: `~/stackchan-fw-build/out/tribute-run1/SHA256SUMS`; `docs/nous-girl-firmware.md` section 2; `flash_firmware.py:122-174` (`read_sums`, `load_regions`).
TRACE:    I compared the two runs myself with sha256 and `cmp -l`. `partition-table.bin`, `ota_data_initial.bin`, `generated_assets.bin` and `flash_args.txt` are byte-identical (0 differing bytes). `xiaozhi.bin` differs in 69 bytes and `bootloader.bin` in 37. Both counts match the doc's claim, and the doc attributes them to the compiled-in `__TIME__` and the hashes derived from it. The sha256 values in the doc match run1's SHA256SUMS. `load_regions` accepts both runs.
VERDICT:  PASS, with a caveat. The recorded run-1 set is checksummed and the doc states plainly that the build is not byte-identical. So this is "reproducible except for the build timestamp", not bit-for-bit reproducible. If the owner reads "reproducibly" as byte-identical, this is PARTIAL (see Notes).

### DW-9.2
PREMISE:  a protocol and tool compatibility report lists every gap with the Pi stack, and the gaps that block voice or robot tools are fixed server-side.
EVIDENCE: `docs/nous-girl-firmware.md` sections 3-4 (G1-G12); `docs/nous-girl-firmware-tools.json` (50 tools); `custom-providers/xiaozhi-patches/device_command.py:96-107` (`MCP_CALL_TOOLS`); `hermes-mcp/robot/stackchan_robot/profiles.py`, `tools.py`. `grep -rn STACKCHAN_FIRMWARE` finds only the profile code, its tests and docs. It is not in `hermes-profile/`, compose files or the dashboard.
TRACE:    The report half is done. Every gap is listed with impact and status, and the manifest and report tests pass. The "fixed server-side" half is not done for the gaps that block robot tools:
  - **G1 (blocking, open).** On nous-girl, `robot_lights` calls `mcp-call` with `self.led.set_color` / `self.led.off` / `self.led.auto`. `robot_look` calls `self.servo.set_angles`. `MCP_CALL_TOOLS` holds none of these (I read the dict). `validate_mcp_call` refuses a tool not in the dict, so the route answers 400. Lights, head movement and the tool-use LED indicator all fail on nous-girl. The report itself says "Do not run DW-9.4 acceptance of lights/head before G1 and G2 are applied".
  - **G2 follow-up (blocking, open).** The profile is selected only by `STACKCHAN_FIRMWARE`, and nothing sets it. The default is `stock`, so on nous-girl firmware `robot_look` posts to `/xiaozhi/admin/set-head-angles`, which hard-codes `self.robot.set_head_angles` (`http_server.py:289`). The doc says that route answers `ok:true`, so the tool tells the user "Okay, looking there" while the device does nothing. Lights go to `self.robot.set_led_color`, which is allow-listed but unknown to nous-girl.
  - Voice is not blocked: the OTA, WebSocket and MCP handshake are compatible and `HermesVoiceLLM` sends no device tools. G3-G12 are reasonably accepted or deferred.
  - Both open items are blockers under this DW's own wording. The doc defers them as "outside Phase 9's file scope", which does not change what DW-9.2 says.
VERDICT:  **FAIL** (G1 and the G2 wiring are open and block robot tools; the fix is small: 4 allow-list entries plus one required-args entry, and an env line in 3 places).

### DW-9.3
PREMISE:  the flash script refuses without a fresh sha-verified full backup; restore is tested against a fake flash.
EVIDENCE: `flash_firmware.py:196-227` (`take_backup`, `require_backup`), `:251-267` (`do_write`), `:270-298` (restore); tests `test_DW_9_3_*` in `tests/test_robot_firmware_flash.py`.
TRACE:    `--write` with neither or both of `--backup-now` / `--confirm-backup` -> Refusal before any device call that writes. `--backup-now` -> full 16 MB read, consistency check against the table read earlier, second read of the first sectors, new timestamp directory created with `exist_ok=False`, file written at mode 600, sha256 sidecar, then the file is re-read from disk and compared to the in-memory digest. `--confirm-backup` -> `ota.verify_backup` (the file exists, the sidecar matches, the size is the device's, the table is the device's). Only then `erase_all`. Restore after write returns the original bytes (test passes; I also exercised it). Refusal paths run via the fake runner: no backup option, both options, bad sidecar, wrong size, wrong table, an inconsistent full read, a disk copy that differs, a non-S3 chip, encryption or secure boot on, non-16 MB flash, an unknown layout, a bad image set, a bad `--pi-ip` (refused before the erase), and a read-back mismatch. All were refused with exit code 2 and no erase.
VERDICT:  PASS for the stated requirement. Issue 2 below affects the error path after the erase.

### DW-9.4
PREMISE:  (owner-run, only on go) after flashing, the robot shows Nous-Girl's face, connects to the Pi and completes a spoken turn; or the backup is restored.
EVIDENCE: not run, as instructed.
TRACE:    n/a.
VERDICT:  PENDING (not failed). I did not touch the robot.

**All requirements met:** NO (DW-9.2).

## Flash-script safety checks
- **Allowed esptool commands.** `GuardedFlash._esptool` (`:89-92`) allows 6 names. `erase-flash` is reachable only through `erase_all`, whose only caller is `do_write` after `load_regions` and `require_backup` have succeeded. Every earlier failure raises before it. Unreachable without a verified backup: **yes**. The real factory builds `GuardedFlash`. The allow-list is applied to `args[0]` only, so a wrong flag within an allowed command is not caught, but nothing builds such arguments.
- **Backup verification.** The sha sidecar is written, and the disk copy is re-read and compared to the in-memory digest. The table in the backup is compared to the table read from the device. A second read of the first 0x8C00 bytes is compared. The size must be 16 MB. A confirmed backup gets sidecar, size and table checks. The sidecar is not re-read after writing (negligible).
- **Restore.** Offset 0x0, the full 16 MB (`check_restore_file` requires `len == flash_size`), a sha sidecar is mandatory, byte 0 must be 0xE9, the table must parse with a valid MD5, and the whole 16 MB is read back and compared. A mismatch says "NOT restored. Retry". The device's own table is deliberately not compared, which is correct for repairing a bad flash. `open_session` for restore does not require a known layout, so it works on an erased or half-written chip. Chip, S3 and encryption checks still apply. The real owner backup passes the checks.
- **Mid-write failure.** Esptool nonzero exit and read-back mismatch -> `Refusal` -> message with the exact restore command, chip left in the bootloader (`--after no-reset`). But non-`Refusal` exceptions escape (Issue 2).
- **Original backup safety.** The tool only writes into a new `root/<timestamp>` directory created with `exist_ok=False` (700). Files are `O_TRUNC` 600 inside that new directory. Restore and confirm only read. Nothing deletes or opens the old backup for writing. A same-second timestamp collision raises an uncaught `FileExistsError` before the erase, which is safe. The real backup directory is 700 and its files are 600. `os.umask(0o077)` is set process-wide (harmless here).
- **Stock-layout identification.** `STOCK_TABLE_SHA256` is the real sha of the owner's 0xC00 table bytes. I verified it on the real backup. Non-stock, non-Nous tables are refused for `--write`. The Nous table is matched by exact (label, type, subtype, offset, size) comparison.
- **Image validation.** All 5 files must be present, non-empty and match SHA256SUMS. The partition table must be the documented layout. Bootloader and app must have the 0xE9 magic and 16 MB in the header (nibble check is correct). Sizes must fit their partitions and regions must not overlap. Caveat: SHA256SUMS sits beside the images and is not pinned in the script, so it proves "unchanged since the build", not authenticity. The edge case "differs from the published checksum -> stop" is met only in that sense. The app sha differs from upstream BUILD.md by design and the doc explains it.
- **Port handling.** `detect_port` demands exactly one `/dev/ttyACM*`. Otherwise it refuses, or `--port` is used. There is no extra verification that the port is the robot beyond ESP32-S3 + 16 MB + known layout.
- **Backup permissions:** 700 directory, 600 files (verified on the real one; the code path uses `write_private`).

## Test-DW Coverage
- [x] DW-9.1, 9.2 (manifest/report only), 9.3 have named tests that ran. DW-9.1's reproducibility has no test; I verified it by observation (sha256 and `cmp -l`, above).
- [x] Coverage level (per-phase / 100% on new code): `flash_firmware.py`, `profiles.py` and `tools.py` are all 100% line coverage; gaps: none.
- No test covers a non-`Refusal` exception between erase and write (Issue 2).

## Dead Code
`import hashlib` unused at `flash_firmware.py:26` (also fails `ruff check .`). Nothing unreachable.

## Correctness Dimensions
| Dimension | Status | Evidence |
|-----------|--------|----------|
| Concurrency | N/A | Single-threaded CLI. |
| Error Handling | FAIL | Issue 2: `subprocess.TimeoutExpired` (real esptool timeout is 1800 s) raised in `write` after `erase_all` is not a `Refusal`. `do_write` only catches `Refusal`, and `main` only catches `Refusal`, so a traceback escapes without the "chip may be half-written, restore NOW" text. Reproduced: "UNCAUGHT TimeoutExpired, erases 1". |
| Resources | PASS | Temp dirs are context-managed; the backup is written once. |
| Boundaries | PASS | Size, offset, overlap and table-length checks traced; empty and short images refused. |
| Security | PASS | Untrusted input (CLI args, image dir) is validated at the barricade; `--pi-ip` goes through `validate_url`; secure boot / encryption refused. Minor: secure boot absence of the "Secure Boot:" line is not refused (Notes). |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|-------|-----------|--------|----------|
| cc-defensive-programming | External input validated at entry | PASS | Images, backups and device responses are validated before any write. |
| cc-defensive-programming | No empty catch blocks | PASS | Only `except Refusal` / `except Refusal` re-raise with context. |
| cc-defensive-programming | Assertions for bugs only / no executable code in assertions | PASS | No assertions used; runtime errors are `Refusal`. |
| cc-defensive-programming | Barricade holds at the destructive step (correctness over robustness) | PASS for the pre-erase barricade, FAIL for the post-erase exception path | Issue 2 (the same trace). |

## Licensing
- `git status --untracked-files=all`: no gif, `.h` mouth header, sprite sheet or binary in the new or changed files (grep for gif/mouth/sprite: 0 hits). `uv.lock` is untracked and unrelated to the art. The `firmware` entry is the pre-existing submodule.
- `docs/nous-girl-firmware.md` section 7 states: fan art of Nous Research's Nous-Girl, excluded from MIT, personal non-commercial only, do not publish builds, art kept outside the repo.
- Build artefacts live in `~/stackchan-fw-build/`, outside git. PASS.

## Notes (non-blocking)
- Reproducibility: `CONFIG_APP_REPRODUCIBLE_BUILD` (or an equivalent fixed build time) would make `xiaozhi.bin` and `bootloader.bin` byte-identical; not done (confidence moderate that the option exists in IDF 6.1).
- The OTA URL choice (set on the device instead of preset in NVS) is acceptable: it needs no private data baked in, the robot needs Wi-Fi typed in after the full erase anyway, and a post-flash NVS write is documented as an option. It costs one more manual step.
- `--write --backup-now` on a robot already on the Nous layout makes a backup of the Nous firmware, then prints "Undo (stock firmware back): --restore <that dir>". That text is wrong for that case. The original stock backup remains reachable and is documented in section 6.
- `--confirm-backup` has no age check, so "fresh" is only guaranteed with `--backup-now` (same as `set_ota_url.py`).
- The secure-boot check refuses only an explicit "Secure Boot: Enabled"; an absent line passes (flash encryption must be explicitly Disabled).
- `--restore` does not check that a backup belongs to this robot (by design; documented in the docstring).
- The doc says "Phase 9 file scope" prevented the G1 fix; that is a planning choice, not a technical one.
- `ruff` F401 above.

## Issues (if FAIL), ordered by risk to the device first
1. No issue found that can erase without a verified backup, overwrite or delete the owner's backup, or make the restore wrong. The device-safety guards hold.
2. **Error handling after the erase (device-adjacent, low-medium).**
   - File: `deploy/robot/flash_firmware.py:257-265` (`do_write`) and `:329` (`main`).
   - Demonstrated by: injected `subprocess.TimeoutExpired` in `write` at 0x20000 after `erase_all` -> traceback, no restore instruction, no `REFUSED` line, exit via exception. Esptool failures (nonzero exit) are handled; only timeouts and OS-level errors escape.
   - Fix: catch `Exception` (or at least `subprocess.TimeoutExpired`, `OSError`) in `do_write` between erase and reset and re-raise as `Refusal` with the restore command; add a test.
3. **DW-9.2: G1 open (blocking robot tools).**
   - File: `custom-providers/xiaozhi-patches/device_command.py:96-107`.
   - Demonstrated by: `MCP_CALL_TOOLS` lacks `self.led.set_color`, `self.led.off`, `self.led.auto`, `self.servo.set_angles`, so `robot_lights` / `robot_look` on the nous-girl profile get 400.
   - Fix: add the four entries and `self.servo.set_angles: ("yaw","pitch")` to `_MCP_CALL_REQUIRED`, plus tests in `tests/test_device_command.py` (the doc gives the exact patch).
4. **DW-9.2: G2 wiring open (blocking robot tools).**
   - Files: `hermes-profile/mcp/robot.yaml` env, Hermes profile `.env`, the xiaozhi container env, the dashboard env.
   - Demonstrated by: `grep STACKCHAN_FIRMWARE` finds no deployment wiring; the default profile is `stock`, so `robot_look` reports success via the hard-coded `self.robot.set_head_angles` route while the device ignores it.
   - Fix: wire `STACKCHAN_FIRMWARE` (unset until the owner flashes, then `nous-girl`) into those places.
5. **Lint (low).** `deploy/robot/flash_firmware.py:26` unused `hashlib` import; `ruff check .` fails. Fix with `ruff check --fix`.

**Verdict: FAIL** - DW-9.2 (G1 allow-list and the G2 env wiring, both blocking robot tools, are open although DW-9.2 requires them fixed), plus the uncaught exception path after the erase (Issue 2) and the ruff failure. DW-9.1 and DW-9.3 pass, DW-9.4 is pending (not run), licensing is clean, and the flash/restore guards could not be made to erase before a verified backup or to touch the original backup.
