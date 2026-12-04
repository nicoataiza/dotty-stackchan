# Review: robot focus timer (Pi endpoint + firmware overlay)

## Executed results
- `ruff check .` -> FAIL: E741 at tests/test_focus_timer_firmware_patch.py:51 (`l` as a variable name). It is the only error.
- `pytest -q tests/test_focus_timer_endpoint.py tests/test_focus_timer_firmware_patch.py` -> 63 passed. This includes the g++ `-fsanitize=address,undefined -Wall -Wextra -Werror` host test, which I ran myself through the pytest.
- `make check` -> 317 passed, 89.15% total coverage (gate 56%), exit 0.
- Branch coverage of the new `http_server.py` ranges (176-270 and the handler), measured with the endpoint tests: 0 missing lines.
- Both patches applied in order to a scratch copy of pristine dj7. rc=0, no .orig or .rej files, checkout untouched.
- `jenny-timer-run1`:
  - `sha256sum -c SHA256SUMS` is OK for all 5 files.
  - The sha256 of SHA256SUMS is 968aaa1f..., which equals the pin at docs/nous-girl-firmware.md:304,321,323.
  - Against jenny-run1: flash_args, ota_data, partition table and generated_assets are identical; `xiaozhi.bin` and the bootloader differ.
- My own sanitizer fuzz of `ParseSnapshot` plus `Tracker` (300k mutated replies, a 5000-deep `{`, a 40-digit number) was clean: 111k parsed, no ASAN or UBSAN report.

## Requirement 1: Pi endpoint
PREMISE: read-only; minimal fields; no secrets or paths; tolerant of a missing, corrupt or hostile file; cannot create or alter files; no way around admin auth. Judge the device gate.
EVIDENCE: http_server.py `_dotty_focus_timer_view`, `_dotty_focus_timer_device_ok`, `_dotty_focus_timer` (route in `start()`); compose.yml env.
TRACE:
- The file is opened `"rb"` only, with no lock and no write. Reads are capped at 8193 bytes. Only 7 whitelisted keys are returned. The path comes from an env var and is never echoed.
- Probes, each answering idle: deep nesting (8000 `[`), a 4000-digit number, invalid UTF-8.
- The route is registered through `web.get` with no admin-token check, but it exposes only countdown data, so it does not bypass the admin routes.
- Gate: a regex-validated `Device-Id` plus the optional `allowed_devices` allowlist. For read-only countdown data on a LAN port that already serves the OTA route this is adequate. It is not authentication, since anyone on the LAN can read a timer label of at most 40 characters. The docs say this honestly.
VERDICT: FAIL on one demonstrated item (finding 3): a FIFO at the state-file path blocks the event loop. Everything else PASS.

## Requirement 2: Firmware overlay
PREMISE and TRACE, per sub-item:
- **Polling:**
  - Polls at 5 s, 1 s in the last 10 s, with 10/20/40/60 s backoff (`NextPollDelayMs`, tested).
  - Only when `GetDeviceState()==kDeviceStateIdle` (overlay.cc, Task), so it does not poll in conversations or in Wi-Fi config.
  - `BaseFromOtaUrl` accepts only plain `http://host[:port]` and rejects https, empty, userinfo, IPv6 and a bad port. It reads NVS `wifi/ota_url`, the same key `ota.cc:51` uses.
  - Timeouts are 2.5 s with no keep-alive. Body reads are bounded to about 2.3 KB and `ParseSnapshot` rejects n>2048.
  - The `Http` unique_ptr is destroyed on every path, and `Close()` is called on the paths after a successful open. PASS.
- **Display:**
  - The countdown ticks locally from `deadline_ms_`.
  - `alerted_id_` is persisted in NVS `hg/tm_alert` before the alert is shown. The alert is keyed on `id`, not `rev`, and survives a reboot (tested in `TestRebootDoesNotRepeat`).
  - Finished timers with `finished_ago_s > 120` are not alerted (tested).
  - The chime goes through `Application::Schedule` and `PlaySound(OGG_SUCCESS)`, and only when idle. LEDs go through `ApplyLight`, as `hg_agent_tools.cc:306,309` does.
  - PASS by trace and host tests. The on-device behaviour is unverified, and the docs say so.
- **Parser hardening:**
  - The parser is a bounded cursor; the end pointer is checked on every read.
  - Key and value strings are capped at 32 and 16 chars, or 40 for the label. Numbers are limited to 32 chars, rejected unless finite, and clamped before the int cast.
  - Nesting is refused, so there is no recursion. The `int64` deadline cannot overflow. `snprintf` is bounded and the buffer is 16.
  - Fuzz and the sanitizer host test were clean. PASS.
- **LVGL locking:**
  - Every LVGL call is in `Render`, under `DisplayLockGuard(g_display)`. `hg_settings::IsOpen()` is an atomic. Objects are created and deleted only by the task, on `lv_layer_top()`.
  - The tap handler only sets an atomic and notifies the task. PASS.
  - Note: `DisplayLockGuard` proceeds without the lock if the 30 s lock times out. That is the dj7 convention, not this patch's.
- **Task:**
  - Priority 1, 6144-byte stack, a >=1 s loop, and no polling outside idle. No audio task is starved: audio_input is at 8 and audio_output at 4.
  - Nothing leaks on repeated errors. `errors_` is capped at 20 and the backoff is capped at 60 s.
  - The stack size cannot be verified without hardware.
- **Regressions:**
  - The patch touches only new hg_timer_* files and `m5stack_core_s3.cc` (include, a tap branch, `Start()`).
  - The tap branch sits after the meme branch and before Settings, and acts only while an alert shows.
  - `build.sh` applies `focus-timer-overlay.patch` after the wake-word patch. `--no-timer-patch` is a new flag. The wake-word patch files are untouched.
VERDICT: PASS (not verified on hardware).

## Requirement 3: Patch and tooling
Both patches apply cleanly to a copy of pristine dj7 (rc=0, no rejects). `build.sh` order and the new flag are verified. The only binaries in the diff are none. No tribute art in the diff.
Public-repo scan of the patch, host test, tests, docs and README found no `/home/`, MAC, owner name or real IP. Test addresses use the 192.0.2.x documentation range. The only 192.168.4.1 hit is the existing stock hotspot address at docs/nous-girl-firmware.md:191.
VERDICT: PASS.

## Requirement 4: Images
Checksums verified. The pin matches. Only the app differs from jenny-run1, plus the bootloader (the docs say so, and `partition_table` is identical). The assets, ota_data and flash_args are identical. Section 10's sizes and hashes are consistent with the directory. I did not re-hash each region individually.
VERDICT: PASS.

## Requirement 5: Tests
New Python is at 100% line and branch for the new endpoint code (measured). The sanitized C++ test is green. `make check` is green. `ruff check .` fails with E741 (finding 2).
VERDICT: PARTIAL, because of lint.

## Requirement 6: Docs
The docs state: tap-to-stop was not built; the spoken idle alert was not built; the on-robot behaviour is unverified (section 10 header, "Check after flashing", standalone-pi.md, the CHANGELOG "not flashed yet"). They also state the LED reset side effect, the same-second id edge case, and the Device-Id gate exposure. The docs claim the tap does "nothing else", and I confirmed it: hold and swipe are swallowed for at most 20 s.
VERDICT: PASS.

## Cross-cutting dimensions
- **Error handling:** PASS. Pi parse errors answer idle; firmware errors back off.
- **Resources:** PASS. The Python read is bounded. See the FIFO issue below.
- **Concurrency:** PASS. A single task owns the Tracker; the cross-task state is two atomics.
- **Security:** PASS with notes below.

## Issues, ordered by device risk
Nothing found that crashes, boot-loops or bricks the robot. All firmware findings are from desk review and fuzzing; none is verified on hardware.
1. (Pi, medium) A FIFO at `STACKCHAN_FOCUS_TIMER_FILE` blocks the xiaozhi event loop forever.
   - File: http_server.py `_dotty_focus_timer_view`, the `open(path,"rb")` / `fh.read` call.
   - Demonstrated: `os.mkfifo`, then calling the view in a thread. It did not return within 3 s, and still did not after a writer fd was opened (the read blocks). The handler is synchronous inside the async handler, so the whole voice server stalls. This breaks the "hostile state file answers idle" requirement. It needs write access to the state dir (the host user or Hermes).
   - Fix: `os.open(path, O_RDONLY|O_NONBLOCK|O_NOFOLLOW)`, `fstat`, require `S_ISREG`, then read. Add a FIFO test.
2. (Lint, low) `ruff check .` fails with E741 at tests/test_focus_timer_firmware_patch.py:51. Rename `l`.
3. Notes (non-blocking):
   - A spoofed LAN reply with a fresh `id` each poll triggers repeated alerts plus an NVS write per alert (the server is unauthenticated plain HTTP). Flash wear is limited by NVS wear-levelling.
   - `DisplayLockGuard` continues without the lock after a 30 s timeout (dj7 convention).
   - The task stack of 6144 bytes is unverified on hardware, as is the whole overlay. `hg_timer_overlay.cc` is not host-testable, and the docs say so.
   - Sync file I/O in an async handler is acceptable only because the read is capped (up to 8 KB).

**Verdict: FAIL.** The blockers are the FIFO hang (1) and the ruff E741 lint failure (2). No device crash, boot-loop or brick risk was found. Requirements 2, 3, 4 and 6 pass.
