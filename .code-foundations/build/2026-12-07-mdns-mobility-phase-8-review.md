# Review: Phase 8 - robot status header and dashboard card

## Executed Results (Step 0)
- Targeted: ci-tests.sh (5 files) -> 275 passed; ruff clean.
- Patch tests with NOUS_GIRL_CHECKOUT (test_robot_status_patch, test_mdns_cache_patch) -> 23 passed (patch applies after mdns-cache.patch on pristine dj7; switches and usage header tested).
- Full ci-tests.sh (no checkout): last stage dotty-behaviour 317 passed, coverage 89%; script is `set -e`-style sequential, earlier stages were not individually displayed (I saw only the tail).
- Host test: g++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined -> 63/63 checks passed.
- Image: SHA256SUMS sha256 981d9af9... matches docs; xiaozhi.bin 0x52e090 in 0x570000 partition -> 0x41f70 free = 4.74% (>= 2%). Build log compiles hg_status.cc, no warnings from hg_status/hg_timer.

## Requirement Fulfillment
### DW-8.1 PASS
EVIDENCE: robot-status.patch (hg_status_logic.h Encode; hg_status.cc Sample; Poll hunk); test_hg_status.cc; tests/test_robot_status_patch.py.
TRACE: Poll (GET only) -> Sample reads heap_caps, RSSI, chip temp, esp_timer, no battery call (comment + no Board call) -> Encode into 160-byte stack buffer -> AddHeader inserts before final CRLF -> Exchange. Header text is ~90 chars; out-of-range/absent fields omitted.
Image jenny-status-run1 built, 4.74% app free.

### DW-8.2 PASS
EVIDENCE: robot_apps.py parse_status_header / RobotStatusRegistry; http_server.py focus-timer GET (offer after device_ok, getall) and /xiaozhi/admin/robot-status under _ADMIN_PREFIX middleware.
TRACE: I ran 22 adversarial values: leading zeros, -0, Arabic-Indic digits, newline/CR suffix, duplicate keys, out-of-range, non-ASCII, bytes/None/int, empty tokens, unknown-key tokens -> all None or the correct dict, none raised. 100 distinct device ids -> 8 stored. Two header instances -> not stored; bad device id -> not stored. No logging of the raw value in the diff.

### DW-8.3 PASS
EVIDENCE: bridge/pi_robot_health.py, templates/pi/robot_health.html (Jinja autoescape; only ints/derived strings rendered), dashboard_pi.html card (same hx-trigger style, every 10 s), tests/test_dashboard_pi_robot_health.py, test_robot_status.py.
TRACE: fetch handles 401/404/non-JSON/non-list/exceptions -> None -> "voice server unreachable"; no rows or age > 60 -> offline; online shows last seen N s ago.

**All requirements met:** YES

## Test-DW Coverage
- [x] Every DW has tests that ran.
- [x] Level covered (changed Python routines and the host-tested encoder have tests); gaps: none. The on-target ESP-IDF glue (hg_status.cc Sample/ChipTemp) cannot be host-tested; it compiled in the real build.

## Dead Code
None found.

## Correctness Dimensions
| Dimension | Status | Evidence |
|---|---|---|
| Concurrency | PASS | Registry mutated only on the event loop (no await between pop and insert). Firmware: Sample called only from the one timer task; static sensor init is single-caller by documented design. |
| Error Handling | PASS | No ESP_ERROR_CHECK in hg_status.cc; install/enable failure logged once, tried once (tried flag), later reads silently return absent. Battery never read (PMIC ESP_ERROR_CHECK path avoided). |
| Resources | PASS | No new task; request std::string freed at end of Poll; 160-byte stack buffer. Task stack 7168 B with a documented measured peak of 2.8 KB; added frame ~160 B plus snprintf, well inside the margin. Registry bounded at 8. |
| Boundaries | PASS | Encoder omits out-of-range values; Encode returns 0 on small cap; Python parse caps length 200 and tokens 16. |
| Security | PASS | Untrusted header parsed strictly, only after device_ok gate; admin route behind token middleware (prefix match, tested 401); HTML autoescaped. |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|---|---|---|---|
| cc-defensive-programming | External input validated at entry (header) | PASS | parse_status_header total, adversarial run above |
| cc-defensive-programming | No empty catch / swallowed errors | PASS | fetch catches specific exceptions and returns None (surfaces as "unreachable" state) |
| cc-defensive-programming | No side-effecting assertions | PASS | none used |
| cc-defensive-programming | Security-critical paths re-validate | PASS | view() re-validates ranges of the admin reply; registry re-validates device id |
| aposd-verifying-correctness | RC/CS/EH/RM/BC/SE items | PASS | see dimension table |

## Notes (non-blocking)
- Registry cap of 8 means a LAN host sending polls with 8+ invented Device-Ids (when no allowlist is configured) can evict the real robot's report; the card then shows offline. Same trust level as the existing SeenRegistry; unlisted requirement.
- Any LAN host knowing the real Device-Id can spoof a status report (no auth on the GET poll, by existing design).
- Server accepts bat/chg keys though firmware never sends them (forward compatible; card shows battery n/a).
- Full-suite earlier stages were seen only via the final tail; targeted runs cover all phase files.
- Stack margin is argued from a documented earlier measurement, not re-measured on device (cannot, by constraint).

**Verdict: PASS**
