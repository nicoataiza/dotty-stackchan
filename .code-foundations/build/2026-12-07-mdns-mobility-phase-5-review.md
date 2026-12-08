# Review: Phase 5 - Add WiFi dashboard card + wait-capable mcp-call

## Executed Results
- Targeted: ci-tests.sh (4 files) -> ruff clean, 219 passed
- Full: ruff clean; pytest tests/ + provider/hermes-mcp suites -> 2854 passed, 27 skipped; dotty-behaviour suite 317 passed, coverage 89% (>=56)

## Requirements
- DW-5.0 PASS: tests/test_dashboard_pi_wifi.py:139 parses the BOUNDARY VECTORS block of test_hg_wifi_add.cc and asserts equality with the fixture (ssid and password lists, order included).
- DW-5.1 PASS: auth/CSRF (:154), shared ssid/password vectors (:284,:293), pi+robot ok (:165), robot current_network/list_full (:181), 404 wake-and-retry (:246), 409 (:192), 504 (:197), helper timeout w/o request file (:215), double submit (:328); SECRET canary absent from caplog (DEBUG) and rendered pages.
- DW-5.2 PASS: tests/test_device_command.py TestWifiAddNetworkAllowList (valid accepted; missing key and non-str rejected).
- DW-5.3 PASS: test_DW_5_3_* (reply returned via futures; 504 on no reply); also 404/409/502/400 and non-wait 503 covered.

## Edge cases
Each-device independence, no password echo, 0600 atomic spool (tmp O_EXCL 0600 + os.replace), request.json unlinked on helper timeout, idempotent double submit, password not logged (call_tool_wait / wait handler / dashboard log only statuses): all handled and tested.

## Coverage (100%): every new routine has a test; gaps: none.
## Dimensions: Concurrency PASS (module asyncio.Lock serialises spool; single loop in production), Error handling PASS, Resources PASS (future always released), Boundaries PASS, Security PASS.
## Loaded skills (defensive programming, verifying correctness): no demonstrated violation.

## Notes (non-blocking)
- _robot_add maps a 503 (e.g. admin auth misconfigured) to not_connected, triggering a wake attempt.
- Unauthenticated test accepts 401 rather than a redirect (existing dashboard behaviour).
- A non-OSError in the Pi thread would 500 the whole POST (gather without return_exceptions); not demonstrated reachable.
- Password absence in xiaozhi-side logs is by construction (no logging of arguments); no log-capture test there.

**Verdict: PASS**
