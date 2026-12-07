# Review: jenny --update, wake-word patch, build scripts, image set

## Executed Results
- `ruff check .` -> All checks passed
- `pytest -q tests/test_robot_firmware_flash.py tests/test_robot_firmware_tools.py --cov=deploy/robot` -> 105 passed; flash_firmware.py 336 stmts, 0 missed, 100%
- `make check` -> 317 passed, total coverage 88.59% (gate 56%)
- Own fault injection (scratchpad inj.py, fake runner only; robot never touched): see R1.
- Patch: `git apply --check -p1` and `patch -p1 --dry-run` on a scratch copy of v3.6.7-dj7 -> clean; applied to the copy, checkout untouched.
- `sha256sum -c` in jenny-run1 -> 5/5 OK; `sha256sum SHA256SUMS` = 68419b53...d0234c.

## R1 --update mode
PREMISE: refuse unless 16m_hg36 and otadata (read from device) says ota_0, else refuse; same backup gate as --write; write only app (+assets if different), read back each; never NVS/otadata/bootloader/table; restore command on failure after a write starts; --plan shows mode; --write/--restore/--plan unchanged; 100% coverage; false "nothing is written until --write" footer fixed.
EVIDENCE: flash_firmware.py update_regions (layout check, boot_slot, assets compare), boot_slot, require_backup, do_update (try block from first write, restore hint), show_mode_plan, do_write uses footer=False.
TRACE and injected results:
- Layout stock/odd -> REFUSED before backup, no writes (tests + parametrized).
- otadata ota_1 (seq 2), newest-wins (1,2), bad CRC, zeroed sector, equal seq, seq 0, state pending/invalid -> REFUSED, no backup, no writes. Blank 0xFF*8192 or seq1/seq3 -> ota_0. CRC form (zlib.crc32 init 0xFFFFFFFF) equals IDF crc32_le(UINT32_MAX); state set {UNDEFINED, VALID} correct.
- Missing backup option -> REFUSED, writes [].
- Success: writes [(0x20000), (0xB00000)] when assets differ, only the app when equal; erases 0, one reset; bytes 0x9000-0x10000 and everything below 0x20000 identical to before (checked by me and by tests).
- OSError on app write, TimeoutExpired on assets write (after app written), TimeoutExpired / OSError on app read-back, OSError on the post-write NVS re-read: all rc 2, no reset, message "Restore NOW: flash_firmware.py --restore <backup dir>".
- Corrupt read-back and NVS clobbered-underneath covered by tests, same hint.
- Existing --write/--restore/--plan tests unchanged and passing; --write output no longer contains the false footer (test_write_no_longer_claims_nothing_is_written).
VERDICT: PASS

## R2 wake-word patch
PREMISE: adds "hey jenny" plus a variant on the existing switch, default on; Hey Jarvis untouched; applies cleanly.
EVIDENCE: jenny-wake-word.patch: custom_wake_word.cc pushes "hey jenny" and "hey jeannie" under `GetInt("ww_nous", 1)` (default 1), hg_settings.cc label. Jarvis lines absent from the diff. Applied to the scratch copy; the built xiaozhi.bin contains "hey jenny", "hey jeannie", "Hey Jenny".
VERDICT: PASS

## R3 build.sh / collect.sh / README
PREMISE: no personal paths; inputs by argument/env; refuse to overwrite; no art/binaries in git; README AI marker.
EVIDENCE: grep for /home/<user>, 192.168.1.x, MACs over the new files, docs and tests -> none. build.sh takes checkout and work dir as arguments plus IDF_PATH; I ran `--prepare-only` into scratch (ok) and a second time (REFUSED, fw exists). collect.sh refuses a non-empty out dir (ran it). Untracked files are the four text files only; no gif/bin tracked. README line 1 and both scripts carry the AI-drafted marker.
VERDICT: PASS

## R4 image set
PREMISE: jenny-run1 matches SHA256SUMS; SHA256SUMS sha256 equals the doc pin (section 9).
EVIDENCE: sha256sum -c 5/5 OK; file hash 68419b533b12e5804cafe8494c5066cdd08db25cb95862ead2ed52f987d0234c equals docs/nous-girl-firmware.md lines 237, 259, 262.
VERDICT: PASS

## Coverage, dead code, dimensions
- Coverage 100% (stated level) met; every DW has a test. Dead code: none.
- Error handling: all esptool failures reach the user as Refusal; post-write failures carry the restore command. Boundaries/Security (untrusted input = device bytes, SHA256SUMS): otadata size, CRC, state checked. Concurrency N/A.
- cc-defensive-programming: external device data validated at entry (boot_slot, layout); no assertions used for runtime errors; no empty catches; fail-closed on unsure.

## Issues, ordered by device risk (none blocking)
1. Robot left in ROM download mode by --plan and by pre-write refusals. `--plan` calls get-security-info/flash-id/read-flash with `--after no-reset` and never calls reset(); a refused --update likewise. Neither the --plan output, the section 9 steps, nor the README tells the owner to press reset / replug USB-C afterwards (the only reset advice, doc line 204 and the two reboot-failure messages, concerns restore and reboot failure). The next --update/--write re-enters the bootloader fine, so no data risk, but a dark robot after a "read-only" plan will look broken. Fix: one line at the end of --plan and of refusals, and in section 9 step 1.
2. A USB OSError/TimeoutExpired in the pre-write phase (e.g. reading otadata, injected) escapes main() as a traceback, not a REFUSED line. Fails closed, nothing written, nothing at risk. Same for pre-existing --write.
3. Module docstring still says "Nothing is written without an explicit --write or --restore" (omits --update).
4. The doc/patch use the robot's name "Jenny" by design; confirm that is acceptable in a public repo (requirement 1 forbids a person's name; this is the wake phrase the task asked for).
5. Restore hint prints `flash_firmware.py --restore <dir>` without the `uv run --with esptool deploy/robot/` prefix (pre-existing style).

**Verdict: PASS**
