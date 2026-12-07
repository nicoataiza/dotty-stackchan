# Review: Phase 3 - wifi-add.patch (self.wifi.add_network)

## Executed Results
- Targeted: NOUS_GIRL_CHECKOUT=... ci-tests.sh tests/test_wifi_add_patch.py tests/test_robot_firmware_tools.py -> lint clean, 16 passed (pristine-apply parametrized tests ran, not skipped)
- Full gate: ci-tests.sh -> 317 passed, coverage 89.20%
- Host test direct: g++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined (logic header extracted from the patch) -> 59/59 checks passed, rc 0
- Mutation probes: removing the current-network check -> 55/59 (fails); `>=`->`>` on list-full -> 57/59 (fails). Tests are discriminating.
- Image: `sha256sum -c SHA256SUMS` in out/jenny-wifi-run1 -> all 5 OK; "self.wifi.add_network" string present in xiaozhi.bin; build log shows patching of hg_wifi_add.{cc,h,_logic.h}, no rejects/fuzz; hg_wifi_add.cc.obj compiled.
- Free space (build-wifi1.log:3863): 0x43440 of 0x570000 = 4.83% free (>= 2%).

## Requirements
DW-3.1 PASS - host-tests/test_hg_wifi_add.cc covers: boundary vectors (SSID 0/1/32/33, pw 0/7/8/63/64/non-printable), current refusal (:~83-85), list_full (:~88), invalid_ssid/password, accept (:~74), update incl. full list (:~79-80), check order, reply JSON. Passes under -Wall -Wextra -Werror ASan/UBSan (also run by test_DW_3_1_host_test_passes_under_sanitizers).
DW-3.2 PASS - test_wifi_add_patch.py pins the 4 files touched (exact set), asserts no ESP_LOG statement mentions pw/pass/secret/ssid variable, no printf/cJSON, Reply() has no password; pristine-apply test ran with NOUS_GIRL_CHECKOUT (3 parametrizations passed) and is skipif with a reason otherwise.
DW-3.3 PASS - build.sh:93 applies wifi-add.patch last (after --diag) with --no-wifi-add-patch switch; real build log shows all existing patches plus wifi-add; SHA256SUMS verifies; 4.83% free.

## Edge cases
- Current network refused: Decide() current check, uses wifi.IsConnected()?GetSsid(); tested and mutation-checked. PASS
- Saved-not-current updates password: update_existing path, passes even when list is 10. PASS
- List full (10) refuses new with list_full: tested at 10 and 9. PASS
- Validation SSID 1-32 bytes (NUL rejected), pw empty or 8-63 printable ASCII: PASS
- Password never in ESP_LOG or reply: the only log prints outcome name and count; Reply has fixed words. Upstream AddSsid logs only the SSID, not password (ssid_manager.cc:90-121). PASS

## Test-DW coverage (100%)
Every routine in the patch's logic header (ErrorName, ValidSsid, ValidPassword, Decide, Reply) has host tests. hg_wifi_add.cc Init() is ESP-IDF glue, covered by patch-text tests, the pristine-apply test, and the real build; no host unit test is possible. Gaps: none against the stated level.

## Dead code
None found.

## Dimensions
Concurrency: N/A-ish; MCP handler reads SsidManager/WifiManager singletons, check-then-add is a TOCTOU window (connection could change between Decide and AddSsid) - note only, not demonstrated. Error handling PASS (all failures return a coded reply). Resources PASS (no acquisition). Boundaries PASS (0/1/max/over vectors). Security PASS (input validated before use, secret not logged/returned).

## Loaded-skill criteria
- cc-defensive-programming: external input validated at entry (Decide before AddSsid) - PASS; no side-effecting assertions, no empty catch - PASS.
- aposd-verifying-correctness: RC (each DW mapped), SE-4 secrets not logged - PASS; EH-5 refusals surface to caller - PASS.

## Notes (non-blocking)
- ssid_manager's own ESP_LOGW logs the SSID name ("SSID %s already exists") on update; not the password.
- Handler is not atomic with a concurrent reconnect (TOCTOU), unlisted.
- Free space 4.83% vs "was 4.96%": consumed ~0.13%.

**Verdict: PASS**
