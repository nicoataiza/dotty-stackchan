# Discovery + Design: Phase 4 - Robot-tools MCP server

## Files Found
- Pattern to mirror: `hermes-mcp/voice/stackchan_voice/{tools,server,selftest}.py`, `hermes-profile/mcp/voice.yaml`, tests `hermes-mcp/voice/tests/`.
- Admin routes: `custom-providers/xiaozhi-patches/http_server.py` (set-head-angles, take-photo, mcp-call, devices) and `device_command.py` (`MCP_CALL_TOOLS` allow-list, `validate_mcp_call`).
- Manifest: `docs/stock-firmware-tools.json` (11 tools). `hermes-profile/soul/` holds only `.gitkeep`; `apply_overlay.py` appends `soul/*.md` as marked blocks, merges `mcp/*.yaml` by file stem.
- Pi live (read-only): xiaozhi container healthy, `/devices` empty (robot offline at discovery time), `vision_explain` points at xiaozhi's own `/mcp/vision/explain` (stock VLLM handler).

## Current State / Gaps
- All admin device routes are fire-and-forget: the response confirms delivery to the WebSocket, never the device's reply (reply is only in the xiaozhi log). So `ok` means "command sent", and no admin route can return `get_device_status` values -> `robot_status` cannot be built honestly.
- No server-side emotion/face route exists: `say`, `inject-text`, `play-asset` carry no emotion frame; the face is set only by the leading emoji of an LLM reply (Phase 5's `enforce_face_stream`). So `robot_face` is unsupported as a tool.
- Photo image bytes: the device POSTs the JPEG to xiaozhi's `/mcp/vision/explain`; nothing on the Pi stores it. The tool reads a "latest photo" sink at `DOTTY_VISION_LATEST_URL` (image bytes, or Dotty's JSON `{description}`); producing that sink is an open item (see Decisions).
- `set-head-angles` route always sends both axes (missing -> 0), so both yaw and pitch are required; manifest range is yaw -128..128 / pitch 0..90, plan clamps to -90..90 / 3..85 (strictly inside).
- LED: `self.robot.set_led_color` takes 0..168 per channel, no brightness param -> brightness (0-80) scales the colour's peak channel.

## Code Standards
No docs/code-standards.md; follow voice package conventions (`_ok/_fail`, `_ToolError` barricade, `call()` never raises, env only config, secrets never logged).

## DW Verification
| DW-ID | Item | Status | Tests |
|---|---|---|---|
| DW-4.1 | every included tool maps to a manifest command; every excluded candidate listed with reason | COVERED | test_DW_4_1_tools_map_to_manifest (reads docs/stock-firmware-tools.json, asserts every device tool the module sends is in it and allow-listed server-side), README table, test that README names all 5 candidates |
| DW-4.2 | clamping (below/at/above), unknown-value refusal, offline, device failure, rate limit vs fake admin | COVERED | test_DW_4_2_* in test_robot_tools.py |
| DW-4.3 | `hermes -p stackchan mcp test stackchan-robot` lists exactly the included tools | COVERED | test_DW_4_3_server_lists_included_tools + live Pi run |
**All items COVERED:** YES

## Design (design it twice)
A. One `robot_command(tool,args)` tool: shallow, a pass-through -> rejected (OUT of scope).
B. One tools library `call(tool,args,timeout_s)` + thin MCP wrapper, three handlers over one private `_admin` seam. **Chosen**: mirrors voice, Phase 5 can import it, callers see 3 simple tools.
C. A module per tool: classitis.
Depth: public API = `call`, `set_led`, `TOOLS`; hidden: colour table, brightness scaling, clamping, admin error mapping, photo polling, DeepSeek image request.
Helpers (`_Deadline`, `_clean`, admin request) are duplicated from the voice package on purpose: each MCP server is its own uv process and must not import the other.

## Recommendation
BUILD. Tools: robot_lights, robot_look, robot_what_do_you_see. Unsupported: robot_face, robot_status.
