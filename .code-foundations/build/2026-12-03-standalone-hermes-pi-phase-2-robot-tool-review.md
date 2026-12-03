# Review: Phase 2 - robot NVS tool (set_ota_url.py / nvs_image.py)

## Executed Results (Step 0)
- `pytest tests/test_robot_nvs.py tests/test_robot_nvs_cli.py -q --cov=deploy/robot` -> 60 passed; coverage nvs_image 97% (uncovered 119,132,135,139,192), set_ota_url 99% (102)
- `ruff check deploy/robot tests/...` -> All checks passed
- Typecheck: none configured (N/A)
- esptool 5.7.0 `--help` checked: get-security-info, flash-id, read-flash ADDRESS SIZE OUTPUT (+ `--no-progress`/-p), write-flash <address> <filename>... (+ `--no-progress`), chip-id all exist; global `--port/--baud/--after {hard-reset|soft-reset|no-reset|no-reset-stub|...}` placed before the subcommand, as the wrapper builds it.
- Ad-hoc probes (my own scripts): generator output is v2 (0xFE) for v2 input and 0xFF for v1 input; 5 x 1900-byte blobs in a 0x4000 image leave 1 fully-erased page; oversize data is rejected by the generator ("Size parameter is less than the size of data"); empty string and empty blob build fine.

## Requirement Fulfillment

### R1 PASS
EVIDENCE: set_ota_url.py:198-205 (open_session: security, flash size, table), 120-127, 251-270 (do_backup), 224-229 (describe), main 358-369; nvs_image.py:196-215 (redaction).
TRACE: default argv -> detect_port/--port -> get-security-info must contain ESP32-S3 and "Flash Encryption: Disabled" (esptool cmds.py:2788-2790 prints exactly these) -> table read at 0x8000, MD5 verified, nvs_keys / encrypted flag / multiple NVS refused -> full flash + NVS read, cross-checked -> dir mkdir 0o700, files via os.open 0o600, `.sha256` per bin, nvs.json (full values, private) -> prints items with `<redacted>` for pass/pwd/psk/secret/token/key strings and blobs as length -> "wifi.ota_url: unset -> ..." or value.
Evidence: test_default_mode_backs_up_everything_and_writes_nothing_to_the_device (asserts 700/600, sha256, "hunter2" absent from output, unset text), test_default_mode_prints_existing_ota_url, test_refusals_for_unsafe_devices_apply_to_every_mode.

### R2 PASS
EVIDENCE: set_ota_url.py:232-240 make_plan, 361-367; nvs_image.py:149-193, 227-242, set_ota_url.py:64-81.
TRACE: items minus (wifi,ota_url) + new string -> nvs.build via Espressif generator -> parse(image) must equal intended sorted list else Refusal -> diff shows only ota_url value (reveal), all others hidden. URL: http/https, host, no creds/query/fragment, port 1-65535, ASCII <=255, must end /xiaozhi/ota/.
Evidence: test_plan_is_read_only_preserves_entries_and_hides_values, test_plan_replaces_existing_ota_url, test_bad_urls_are_refused_before_touching_the_device (12 cases), test_build_parse_round_trip_preserves_every_entry, test_blob_larger_than_one_page_round_trips_in_v2.

### R3 PASS
EVIDENCE: set_ota_url.py:273-286 verify_backup, 289-296 guarded_write, 299-311 do_write, 345-348.
TRACE: --write without --confirm-backup -> Refusal before any device access; verify_backup: exists, .sha256 sidecar present and equal to computed sha, length == flash size, embedded partition table == device's; guarded_write: len(data)==nvs size, write-flash at nvs offset only, read-back compare, reset only after equal.
Evidence: test_write_changes_only_the_nvs_partition_and_keeps_every_other_byte, test_write_refuses_without_confirm_backup_or_with_missing_file, test_write_refuses_on_sha_mismatch_missing_sidecar_wrong_size_and_other_partition_table, test_write_refuses_when_readback_differs_and_never_resets. The only write call site in the code is guarded_write.

### R4 PASS
EVIDENCE: set_ota_url.py:314-330; docs/standalone-pi.md rollback section; printed hint at set_ota_url.py:269.
TRACE: nvs.bin + sidecar must exist and match sha; partition-table.bin must equal device's; image must parse; guarded_write (size check, read-back). Docs give `esptool --port /dev/ttyACM0 write-flash 0x0 .../full-flash.bin` (valid esptool 5 syntax).
Evidence: test_write_then_restore_returns_the_original_nvs_bytes, test_restore_refuses_bad_backups.

### R5 PASS
Tests cover preservation, redaction (test_redaction_hides_passwords_blobs_and_all_diff_values, diff test, CLI output asserts), refusals: no backup, sha mismatch/missing sidecar/wrong size/other table, encryption (nvs_keys, flagged NVS partition, flash encryption via security text), wrong partition size (0x2000, 0x4100), bad URL, and restore.

### R6 PASS (with notes)
EVIDENCE: nvs_image.py:149-193 (generator invoked with version=2 for 0xFE, 1 for 0xFF), 52-146 (parser reads the page version byte and returns it), set_ota_url.py:232-240.
TRACE: existing image version byte -> make_plan passes it to build -> generator header byte 0xFE/0xFF (probe confirmed) -> output re-parsed with an independent CRC-checking parser (page header CRC, entry CRC, data CRC, span, blob index/chunks) and compared to intent. Generator itself reserves one free page (gen source: create_new_page reduces size by a page; probe showed a free last page and a hard error when data does not fit), so the firmware's NO_FREE_PAGES -> erase path is not reachable via capacity.
Notes: (1) the tool does not itself assert that the output has >=1 erased page; it relies on the generator's reservation. (2) Existing partitions with mixed v1/v2 pages (possible after IDF upgrades) are refused ("mixed NVS page versions") - safe, but the tool is then unusable on such a device. (3) CRC/format agreement with real firmware is evidenced only through Espressif's generator and the IDF layout, not by hardware.

### R7 PASS
EVIDENCE: set_ota_url.py:153-185.
TRACE: `python -m esptool --port P --after no-reset [--baud B] <cmd>`; read-flash `--no-progress 0x.. SIZE FILE`; write-flash `--no-progress 0x9000 FILE`; final `chip-id` with `--after hard-reset`. All flags verified against esptool 5.7.0 help. Write offset/size come from the device partition table, enforced by guarded_write.
Evidence: test_esptool_wrapper_builds_commands_and_resets_only_on_request (also asserts no erase-flash), test_esptool_wrapper_reports_failures.

**All requirements met:** YES

## Test-DW Coverage
- [x] Every requirement has tests that ran in Step 0.
- [x] Coverage level not stated in the prompt; treated as per-phase. Uncovered lines are error branches in parse (blob chunk CRC, missing chunks, size mismatch, orphan) and one partition-table branch.

## Dead Code
None blocking. Unused constant `TYPE_APP` (set_ota_url.py:41).

## Correctness Dimensions
| Dimension | Status | Evidence |
|---|---|---|
| Concurrency | N/A | single-threaded CLI; app-vs-tool race handled by `--after no-reset` and a "NVS changed during backup" check |
| Error Handling | PASS | esptool non-zero exit -> Refusal (tail of output only); generator SystemExit/Exception -> NvsError; parse errors -> Refusal; all return rc 2 |
| Resources | PASS | temp dirs context-managed; stdout/stderr restored in finally |
| Boundaries | PASS | size multiples, span bounds, URL length/port, 3-page minimum all checked and tested |
| Security | PASS | secrets never printed in tested paths; private perms; backup files created with 0600 under umask 077 |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|---|---|---|---|
| cc-defensive-programming | External input validated at entry (URL, device output, NVS bytes, backup files) | PASS | validate_url before device access; strict parse; sha/size/table checks on backups |
| cc-defensive-programming | No empty catch blocks | PASS | the only broad catch (nvs_image.py:184) re-raises NvsError with detail |
| cc-defensive-programming | No executable code in assertions / assertion vs error handling | PASS | no asserts in implementation; runtime conditions raise Refusal |
| cc-defensive-programming | Barricade / correctness over robustness for flash writes | PASS | all checks in open_session/verify_backup before the single write path; fail-closed |

## Notes (non-blocking)
- `--save-plan` onto an existing file keeps that file's old permissions (os.open mode applies only on creation); the image holds Wi-Fi passwords.
- `check_security` relies on esptool text; Secure Download Mode (chip line "in Secure Download Mode") would fail later at read-flash, not at the check.
- do_write only prints a note (not a refusal) when the live NVS differs from the backup.
- Backup freshness: --confirm-backup validates the full-flash file, not that it came from this run.
- Mixed-version NVS is refused (see R6).

## Issues (if FAIL)
None blocking.

**Verdict: PASS**
