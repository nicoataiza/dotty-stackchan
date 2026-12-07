# Review 2: Phase 9 - Nous-Girl firmware, compatibility and flash/restore tooling (re-review after fix round)

## Executed Results (Step 0)
- `ruff check .` -> All checks passed (F401 gone).
- `pytest -q tests/test_device_command.py tests/test_robot_firmware_flash.py tests/test_robot_firmware_tools.py tests/test_robot_firmware_wiring.py tests/test_deploy_pi.py hermes-mcp/robot --cov=...` -> 268 passed. `flash_firmware.py` 100% (253 stmts, 0 missed), `profiles.py`, `tools.py`, `server.py`, `selftest.py` 100%. `set_ota_url.py` 48% and `nvs_image.py` 17% are pre-existing and not in this phase.
- `make check` -> 317 passed, coverage 88.59% (floor 56%).
- Own adversarial runs, fake flash only (scratchpad `inject.py`); the robot was never touched, no esptool was run. Pi checks were read-only (one authenticated POST, answered 503/400 and sent nothing).

## Previous findings, re-verified

### Issue 2 (post-erase exceptions)
PREMISE:  `TimeoutExpired`/`OSError` between the erase and the last read-back must give the restore instruction; also around reset and restore.
EVIDENCE: `deploy/robot/flash_firmware.py:279-292` (`do_write`), `:295-305` (`do_restore`).
TRACE:    I injected `TimeoutExpired`, `OSError`, `FileNotFoundError` and `PermissionError` into a fake flash at erase, write #1, #2 and #5, read-back #1 and #3, and reset (28 runs). Every one exits 2 with `REFUSED`. Every erase/write/read-back one prints "Restore NOW: ... --restore <dir>". Reset prints "everything was written and verified, but the reboot failed ... replug" and not the half-written text. In restore, injected at write, read-back and reset (2 exception types each): all "NOT restored. Retry". I also drove the real `GuardedFlash` with a fake runner raising at `erase-flash`, `write-flash` and `chip-id` (reset): restore hint for the first two, reboot message for the third. Zero uncaught exceptions.
VERDICT:  FIXED.

### F401
`ruff check .` is clean. FIXED.

### Pin `--expect-sums-sha256`
EVIDENCE: `flash_firmware.py:140-148`, `:351-354`, `:336`.
TRACE:    The pin is checked in `load_regions`, which runs in `do_write` before `require_backup`, so a wrong pin means no backup read, no erase (test `test_a_wrong_pin_refuses_before_any_backup_or_erase`, and the bk dir is not created). Upper case and whitespace are accepted. An empty or non-hex pin is `is not None` and mismatches, so it is refused. `--plan` prints the sha. The pin is optional; without it SHA256SUMS only proves "unchanged since the build" (Note).
VERDICT:  FIXED (as an opt-in guard).

### Undo hint
EVIDENCE: `:251-253`, `next_steps` `:256-268`.
TRACE:    Stock device -> "Undo (stock firmware back)". Nous layout device -> "the firmware that was on the robot before this run back" plus a pointer to the original stock backup. Test passes. FIXED. (The pointer hard-codes the owner's `20261204-011757`; see Notes.)
VERDICT:  FIXED.

### Earlier guards (no regression)
- Erase is called only in `do_write` (`:281`), after `pi_ota_url`, `load_regions` (pin included) and `require_backup`. Every refusal path in the suite shows `erases == 0`. `GuardedFlash._esptool` allow-list is unchanged (6 names; `erase-flash` only via `erase_all`).
- No backup is ever overwritten: `take_backup` creates `root/<timestamp>` with `exist_ok=False`, and the old backup is only read (restore, confirm). A timestamp collision raises before the erase.
- Restore checks (sidecar sha, 16 MB, 0xE9, table MD5, full read-back) unchanged and tested.

## Requirement Fulfillment

### G1 - Nous-girl LED and servo tools on the allow-list, validation matches the firmware
PREMISE:  "Nous-girl LED and servo tools are on the `device_command` allow-list. Check that their argument validation matches the firmware schemas."
EVIDENCE: `custom-providers/xiaozhi-patches/device_command.py:107-127`, `:153-155`; firmware `main/boards/m5stack/core-s3/cores3_py32_led.cc:780-840` and `cores3_servo.cc:364-372`.
TRACE:    Firmware: `self.led.set_color` r,g,b 0..255 (default 0), bright 0..100 (default 100); `self.led.off` and `self.led.auto` take none; `self.servo.set_angles` yaw -128..128, pitch 3..87, speed 0..1000 (default 600). Allow-list: set_color {r,g,b,bright} ints with ranges identical; off/auto `{}`; set_angles {yaw,pitch} with -128..128 and 3..87. Range checks run after the type check, so bool and float are refused (tests). `speed` is not allow-listed (the firmware default 600 applies; a request that includes `speed` is refused as an unknown argument, which is stricter, not looser). Required args r,g,b and yaw,pitch are stricter than the firmware's defaults, which is safe. Edge values -128/128/3/87 pass, 129/2/88/256/-1/101 are refused. Stock tools remain unranged (tested). On the live Pi: `mcp-call self.servo.set_angles yaw=500` -> 400 "must be -128..128". `tools.py` sends yaw -90..90 and pitch 3..85 (inside the range). Executed: `TestNousGirlAllowList`.
VERDICT:  PASS

### G2 - one STACKCHAN_FIRMWARE setting reaches robot MCP, xiaozhi and the dashboard
PREMISE:  "A single `STACKCHAN_FIRMWARE` setting reaches the robot MCP, xiaozhi (indicator and HermesVoiceLLM) and the dashboard."
EVIDENCE: `deploy/pi/compose.yml:38,115`, `.env.example`, `render_config.py` (default and validation), `hermes-profile/apply_overlay.py:50-53,236-282`, `hermes-profile/mcp/robot.yaml:21-22`, `hermes-mcp/.../profiles.py:active`, `deploy/pi/set-firmware.sh`; tests `tests/test_deploy_pi.py` (firmware tests) and `tests/test_robot_firmware_wiring.py`.
TRACE:
- Unset behaviour in Hermes. On the Pi `_expand_env_vars` leaves an unresolved `${VAR}` verbatim ("Unresolved refs stay verbatim"), and the live profile `config.yaml:53` holds `STACKCHAN_FIRMWARE: ${STACKCHAN_FIRMWARE}` while the profile `.env` lacks the key. `profiles.active()` maps empty or `${`-prefixed to `stock`. I ran it on the Pi with the placeholder in the env: `stock`. An unknown value (not a placeholder) is refused as `bad_firmware`, not guessed.
- Containers. `docker exec ... printenv STACKCHAN_FIRMWARE` is `stock` in both xiaozhi and the dashboard. The compose `${STACKCHAN_FIRMWARE:-stock}` default holds when `.env` lacks it.
- `apply_overlay`. `apply_env` copies the value when present, replaces the line in place when it differs (one line only), is a no-op on a second run (returns `[]`), skips when deploy `.env` lacks the key, and refuses unknown names before touching the profile (tests, including quotes and case).
- `set-firmware.sh`. `case` limits the argument to two names (exit 2 otherwise); `.env` missing -> exit 1 before any change; temp file made beside `.env` (`mktemp`), chmod 600 then `mv` (atomic, trap cleans); `grep -v` removes the old line, so it is idempotent with a single line; the value is a validated constant, nothing quoted wrongly, no secret is read or printed (the evidence log is `docker logs` of the server, chmod 600). Order: `.env` -> render (validates) -> profile install -> gateway restart -> save log -> recreate (so the log is saved before the recreate: yes). The test checks the order and a second flip back to stock. `bash -n` OK.
VERDICT:  PASS (Notes: partial-failure state and umask on the log).

### 409 not-advertised check
PREMISE:  "the 409 cannot be bypassed; admin auth still enforced; stock path not broken including an unknown advertised list; tools map the 409 correctly."
EVIDENCE: `http_server.py:163-170` (`_dotty_not_advertised`), `:294-298` (set-head-angles), `:495-499` (mcp-call); `device_command.py:166-181`; `tools.py:190-191`.
TRACE:
- Auth. The middleware (`:115-143`) is unchanged and runs before every `/xiaozhi/admin/*` handler. Live Pi: no token -> 401; valid token and no device -> 503; so the 409 sits behind auth.
- Bypass. In `mcp-call`, order is JSON -> `validate_mcp_call` (allow-list, types, ranges) -> resolve conn (503) -> 409 check -> `call_tool`. `set-head-angles` is resolve -> 409 check -> spawn. There is no other path to `call_tool` for a device tool in these two routes. `advertised_tools` returns None only when the mapping is missing, empty, or not a dict; otherwise the tool must be in the original or sanitised names. The test sends a stock LED call and `set-head-angles` to a Nous-only device (409) and a Nous call (200), and only one frame is sent.
- Stock robot and unknown list. A conn without `mcp_client`, or an empty or garbage `name_mapping`, means None and "proceed as before" (tested). Every stock tool the allow-list holds is in `docs/stock-firmware-tools.json` except `self.robot.set_led_multi`. That one is not in the stock manifest, so it would get 409 once the list is known, where before it returned a false "ok". I take that as correct, not a break.
- Live container: `core/utils/device_command.py:169` uses `conn.mcp_client.name_mapping`, which exists upstream (`device_mcp/mcp_handler.py:68`, sanitised -> original).
- Tools. `_admin_post` maps 409 -> `unsupported_by_device` ("My body can't do that."), distinct from 400 `rejected` and 503 `robot_offline`; tested at 100% coverage.
VERDICT:  PASS (Note on tool-list paging).

### flash_firmware.py
PREMISE:  see "Previous findings" above.
EVIDENCE: as above.
TRACE:    see above.
VERDICT:  PASS

### Licensing
PREMISE:  "No tribute art (gifs, mouth header) or binaries are in the diff."
EVIDENCE: `git status --short --untracked-files=all` and `git diff HEAD --name-only` filtered for gif/bin/png/jpg/h/elf/zip/mouth/sprite: none. `grep GIF89a` hits only three pre-existing tracked test files (test data, not in the diff). Docs section 7 states the exclusion.
VERDICT:  PASS

### Pi deploy state (read-only)
PREMISE:  containers healthy, default stock, stock admin routes as before.
EVIDENCE: `docker ps`: `stackchan-dashboard` and `xiaozhi-esp32-server` Up and healthy. `STACKCHAN_FIRMWARE=stock` in both. Deploy `.env` and the profile `.env` do not set it (default applies). Authenticated `POST /xiaozhi/admin/set-head-angles` -> 503 (no device connected; same as before); without a token 401; authenticated `mcp-call` of a Nous tool -> 503 "no device connected"; out-of-range -> 400. The Pi runs the patched `device_command.py`, and `http_server.py` has 3 references to `_dotty_not_advertised`.
VERDICT:  PASS

### DW items
- DW-9.1: unchanged and PASS as in review 1 (checksums recorded; the build is reproducible apart from the build timestamp, which the doc states).
- DW-9.2: PASS. G1 and G2 were the blockers and are fixed server-side, with tests and live-Pi confirmation of the stock path. The report is updated (lines 160-161).
- DW-9.3: PASS (guards re-checked, restore tested against the fake flash, exceptions wrapped).
- DW-9.4: NOT run; PENDING, not failed.

**All requirements met:** YES (DW-9.4 pending by design).

## Test-DW Coverage
- [x] Every DW item and every re-reviewed fix has a test that ran (e.g. `test_DW_9_3_timeouts_and_os_errors_after_the_erase...`, `TestNousGirlAllowList`, `TestAdvertised`, `test_routes_answer_409...`, `test_set_firmware_*`, `test_firmware_is_copied_then_flipped...`).
- [x] Coverage level: 100% on the new Python files; gaps: none.

## Dead Code
None found.

## Correctness Dimensions
| Dimension | Status | Evidence |
|-----------|--------|----------|
| Concurrency | N/A | Single-threaded CLI; the 409 check is a read of a dict snapshot (see paging Note). |
| Error Handling | PASS | 28 injected faults after the erase plus 6 restore and 6 real-GuardedFlash runs: no uncaught exception, correct message. |
| Resources | PASS | Temp dirs context-managed; `set-firmware.sh` temp file cleaned by trap. |
| Boundaries | PASS | Range edges -128/128, 3/87, 0/255, 0/100 pass; one past each is refused. |
| Security | PASS | Admin auth still 401/503 fail-closed; the 409 sits after auth and validation; no secrets printed by the script. |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|-------|-----------|--------|----------|
| cc-defensive-programming | External input validated at entry | PASS | `validate_mcp_call` checks allow-list, types, required keys and ranges before the connection is used; `STACKCHAN_FIRMWARE` is validated in render_config, apply_overlay and `profiles.active`; the pin is validated by comparison. |
| cc-defensive-programming | No empty catch blocks | PASS | Each `except` in `flash_firmware.py` re-raises a `Refusal` with context; `grep -v ... \|\| true` in the script is deliberate (no match is fine). |
| cc-defensive-programming | Assertions only for bugs / none with side effects | PASS | No assertions in the new code. |
| cc-defensive-programming | Barricade holds at the destructive step; security-critical path validated again | PASS | Erase stays behind pin, image check and a verified backup; the admin route re-validates inside the barricade and the auth middleware is untouched. |

## Notes (non-blocking)
- Tool-list paging: `add_tool` fills `name_mapping` one tool at a time; while a multi-page `tools/list` is partly loaded the mapping is non-empty but incomplete, so a call in that window could get a false 409 (transient, retryable). Using `is_ready()` to treat "not ready" as unknown would close it. Not demonstrated.
- `set-firmware.sh` rewrites `.env` before `render_config.py` validates the rest; if render or the profile install fails, `.env` is changed but nothing is recreated (rerun fixes it). The saved server log is created with the default umask and chmod 600 afterwards (a brief window; `umask 077` would remove it).
- apply_overlay does not remove `STACKCHAN_FIRMWARE` from the profile `.env` if the key is later deleted from deploy `.env` (stale value). `set-firmware.sh` always writes it, so only a hand edit causes this.
- `docs/nous-girl-firmware.md` lines 119, 124, 125, 147 still say "blocked by G1" although line 160 marks G1 fixed (stale wording).
- In restore, a reset failure after a verified write reports "NOT restored. Retry"; the data was written and verified. Inaccurate but safe (retry is harmless).
- `next_steps` hard-codes the owner's backup path `~/stackchan-robot-backup/20261204-011757`.
- A `KeyboardInterrupt` after the erase is not wrapped (no restore text); the Ctrl-C case was not asked for.
- `--expect-sums-sha256` is optional; without it the "published checksum" edge case is met only as "unchanged since the build".
- The reproducible-build caveat from review 1 stands (timestamp bytes differ).

## Issues (if FAIL)
None. No issue was found that can erase without a verified backup, overwrite a backup, or leave a failed flash without its restore instruction.

**Verdict: PASS** (DW-9.4 pending, not run, per instructions)
