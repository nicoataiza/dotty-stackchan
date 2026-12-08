# Discovery + Design: Phase 3 - Firmware tool self.wifi.add_network

## Files Found
- deploy/robot/nous-girl-build/{build.sh,collect.sh,camera-stream.patch (tool + registration exemplar)}, host-tests/test_hg_stream.cc, tests/test_camera_stream_patch.py (patch-test helpers), docs/nous-girl-firmware-tools.json (alphabetical schema list, test compares description to the C++ literal).
- Pristine checkout: /home/nic/projects/stackchan/nous-girl-stackchan (NOUS_GIRL_CHECKOUT). SsidManager/WifiManager in components/78__esp-wifi-connect.

## Current State
- No wifi tool exists. `SsidManager::AddSsid` overwrites an existing SSID's password in place, inserts new at front, and pops the LAST entry when 10 are saved. `WifiManager::IsConnected()/GetSsid()` give the current network (mutex-guarded). core-s3 board dir GLOBs *.cc, so a new .cc needs no CMake change.

## Gaps
- Plan says "needs not disturb connection": AddSsid only edits the list + NVS; no reconnect. OK.
- SsidManager has no lock; WifiStation may call UpdateSsidChannel from the event task on connect. Rare race, accepted (see Decisions).
- build.sh header is pinned to 21 lines by an existing test, so the new switch goes on the usage line and the description is a body comment.

## Code Standards
Section 7: new `<feature>.patch`, `--no-<feature>-patch`, host test, tests/test_<feature>_patch.py, schema JSON. Section 5: patch text helpers. (Doc section in nous-girl-firmware.md and MCP_CALL_TOOLS entry belong to later phases per plan scope.)

## Test Infrastructure
g++ -std=c++17 -Wall -Wextra -Werror ASan/UBSan, `N/N checks passed` line; pytest extracts headers from patch text.

## DW Verification
| DW-ID | Item | Status | Test Cases |
|---|---|---|---|
| DW-3.1 | host tests: each refusal, accept, update; sanitizers | COVERED | test_hg_wifi_add.cc (boundary vectors array, current/list_full/update/accept, reply JSON) run by test_DW_3_1_host_test_passes_under_sanitizers |
| DW-3.2 | Python patch tests pin files, no password in log; pristine-apply when NOUS_GIRL_CHECKOUT | COVERED | test_DW_3_2_* |
| DW-3.3 | build with all patches + wifi-add, collect, >=2% free | COVERED | build + collect.sh; build.sh order test (test_DW_3_3_*) |

**All items COVERED:** YES

## Design Decisions
- Pure `hg_wifi_add_logic.h` (`Decide(ssid, password, saved, current) -> Plan`, `Reply(Plan)`), glue `hg_wifi_add.cc` registers the tool from the board constructor next to `InitializeSensors()`. Check order: invalid_ssid, invalid_password, current_network, existing -> update, list_full.
- Patch anchors on lines no other patch edits (-U1), so it applies regardless of the other switches; applied last in build.sh.
- Log line carries outcome and count only (no password, no SSID).

## Prerequisites
- [x] checkout, ESP-IDF v6.1, prior patches present

## Recommendation
BUILD
