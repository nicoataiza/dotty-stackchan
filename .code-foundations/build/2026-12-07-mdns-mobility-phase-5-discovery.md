# Discovery + Design: Phase 5 - Dashboard "Add WiFi" form

## Files Found
- custom-providers/xiaozhi-patches/device_command.py (MCP_CALL_TOOLS, validate_mcp_call, call_tool, next_request_id)
- custom-providers/xiaozhi-patches/http_server.py (_dotty_mcp_call ~585, _dotty_resolve_conn, _dotty_not_advertised)
- custom-providers/xiaozhi-patches/vision_sink.py (loopback `/mcp/vision/stream/wake` + `/stop`: the Camera wake path)
- bridge/pi_dashboard.py (router /ui/pi, PiSettings, _SINK, _admin(), _render), bridge/templates/pi/*, dashboard_pi.html (Robot panel)
- tests/test_dashboard_pi.py (FakeStack + env/client/Page fixtures), tests/test_device_command.py (TestHttpServerWiring), tests/test_pi_wifi_helper.py, tests/fixtures/wifi_credential_cases.json, deploy/robot/nous-girl-build/host-tests/test_hg_wifi_add.cc

## Current State
- Assumption VERIFIED in the running container (read-only): upstream `MCPClient.register_call_result_future / resolve_call_result / cleanup_call_result` and `get_next_id` exist; `handle_mcp_message` resolves a future when `payload["id"] in mcp_client.call_results`, handing it `payload["result"]` (`{"content":[{"type":"text","text":...}],"isError":bool}`); error frames reject it. So the `wait` path works and the `sent` fallback is NOT needed.
- Upstream logging: outgoing frame only at DEBUG (`send_mcp_message`); reply `收到工具调用响应 ... 结果` at DEBUG; `call_mcp_tool` INFO line logs args but our route does not use `call_mcp_tool`. Our seam sends via `conn.websocket.send` directly, logging nothing.
- Our `next_request_id(conn)` counter is separate from upstream's `mcp_client.next_id`; for waiting calls the id comes from upstream's `get_next_id()` so a registered future cannot collide with an upstream call.
- Existing route returns 503 for no device; the Phase 5 contract wants 404 for `wait` calls only (non-wait stays 503: other clients depend on it).
- Camera wake = loopback POST to the sink `/wake {"seconds":10..600}` (403 in Kid Mode), the robot picks it up from her ~5 s focus-timer poll; `/stop` drops it.
- Dashboard container runs uid 1000 = the helper's user; `./data/wifi:/data/wifi` is mounted. No env var for the dir yet: add `STACKCHAN_WIFI_DIR=/data/wifi` (default in code is the same, so compose change is documentation only).
- CSRF is the header `X-CSRF-Token` (middleware) for every POST, not a form field.

## Gaps
- Plan says `404` for offline; existing helper gives 503 (kept for non-wait).
- Plan names field `csrf_token`; the dashboard's real mechanism is the header. Use the header (same as all forms).
- Unverified on hardware: whether a camera wake makes an idle robot open her WebSocket (the retry then succeeds) or only the HTTPS upload. If not, status stays `not_connected` with a hint to wake her by voice. Not a correctness risk.

## Code Standards
docs/code-standards.md present: tests named test_DW_x_y_*, AI-drafted docstring footer, loopback `_SINK` session, errors surfaced as spoken/plain text, no secrets in logs.

## Test Infrastructure
pytest; FakeStack (stdlib HTTP) in tests/test_dashboard_pi.py extended in the new test file by subclass-free monkeypatching of requests targets; test_device_command.py uses unittest + stubbed core modules.

## DW Verification

| DW-ID | Done-When Item | Status | Test Cases |
|-------|---------------|--------|------------|
| DW-5.0 | C++ host-test boundary values == shared fixture | COVERED | test_DW_5_0_cpp_boundary_vectors_match_shared_fixture (parses the BOUNDARY VECTORS block) |
| DW-5.1 | auth+CSRF, every shared vector, pi ok+robot ok, robot refused current_network/list_full, offline 404, 409, timeout 504, helper timeout, double submit, password absent from logs+page | COVERED | tests/test_dashboard_pi_wifi.py: test_DW_5_1_* |
| DW-5.2 | validate_mcp_call accepts valid, rejects missing password and non-strings | COVERED | tests/test_device_command.py::TestWifiAddNetworkAllowList |
| DW-5.3 | admin route `wait:true` returns stub reply via future, 504 when none | COVERED | tests/test_device_command.py::TestMcpCallWait |

**All items COVERED:** YES

## Design Decisions
- device_command.call_tool_wait(conn, tool, args, timeout): id from upstream `get_next_id`, register future, send through the serialized seam, `wait_for`, always `cleanup_call_result`. `WAIT_TOOLS` allow-list gates `wait`.
- Route `wait`: 404 offline, 409 not advertised / no MCP client, 504 timeout, 502 device error frame, 200 {"ok":true,"result":reply}. Route never logs arguments.
- Dashboard: validation (mirrors Phase 4 helper incl. blanks/CRLF) -> 400 form with ssid kept, password never echoed. Then Pi (spool write 0600 atomic, poll result by id <=5 s, remove request on timeout) and robot (admin mcp-call wait) run concurrently under a lock (double submit = serialized repeat, idempotent on both devices). Robot not connected: sink wake(10 s) -> wait <=12 s for the device list -> one retry -> sink stop (camera never stays on).
- Rows: pi / robot with status saved | refused:<code> | not_connected | not_supported | timeout (+ `unreachable` for a voice server that does not answer).

## Prerequisites
- [x] Phase 3 tool, Phase 4 helper present

## Recommendation
BUILD
