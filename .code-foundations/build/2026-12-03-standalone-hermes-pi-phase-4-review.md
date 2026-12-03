# Review: Phase 4 - stackchan-robot MCP server

## Executed Results (Step 0)
- `ruff check .` -> All checks passed
- `pytest -q tests hermes-mcp` -> 1151 passed, 1 warning, 135 subtests passed
- `pytest -q hermes-mcp/robot --cov=...` -> 51 passed; tools.py 227/227, server.py 35/35, selftest.py 100/100 stmts, TOTAL 100%
- `server.py --selftest` -> "selftest passed" (7 steps)
- Pi: `hermes -p stackchan mcp list` shows `voice` and `robot` enabled; `hermes -p stackchan mcp test robot` -> Connected (1732ms), "Tools discovered: 3": robot_lights, robot_look, robot_what_do_you_see. Nothing restarted, nothing moved.

## Requirement Fulfillment

### DW-4.1
PREMISE:  every included tool maps to a manifest command, and every excluded candidate is listed with a reason.
EVIDENCE: tools.py:120-135 (`_send_led` -> mcp-call `self.robot.set_led_color`), tools.py:196-205 (`set-head-angles`), tools.py:262-270 (`take-photo`); README.md table; test_robot_tools.py:56 and :71.
TRACE:    manifest names include self.robot.set_led_color, self.robot.set_head_angles, self.camera.take_photo (checked in docs/stock-firmware-tools.json). `validate_mcp_call` allow-list in device_command.py:96-107 permits set_led_color. robot_face: no face/emotion command in the manifest, and no admin route (say, set-state, set-toggle, play-asset, etc.) emits an emotion frame (grep for emotion/emoji in http_server.py and device_command.py: none). robot_status: `self.get_device_status` exists and is in MCP_CALL_TOOLS, but `_dotty_mcp_call` (http_server.py:452-480) is fire-and-forget and returns only request_id/session_id, so no reply value is reachable. Both unsupported rulings hold. README lists both with reasons.
VERDICT:  PASS

### DW-4.2
PREMISE:  unit tests cover clamping (below/at/above), unknown-value refusal, offline robot, device-side failure and rate limit, against a fake admin route.
EVIDENCE: test_robot_tools.py:97 (brightness clamp), :156 (look clamp), :118 and :180 (refusals, nothing sent), :194 (offline 503), :204 and :212 (device failure / ok:false / garbage body), :287 (rate limit); FakeBackend in selftest.py:28.
TRACE:    all ran in the 51-test pass; each uses the loopback FakeBackend imitating the admin routes.
VERDICT:  PASS

### DW-4.3
PREMISE:  `hermes -p stackchan mcp test stackchan-robot` lists exactly the included tools (verify with `mcp test robot`; judge the naming).
EVIDENCE: Pi output above; test_robot_server.py:33; robot.yaml.
TRACE:    yaml filename -> server key `robot` -> Hermes spawns server.py -> 3 tools: exactly the three included ones.
VERDICT:  PASS. Naming: acceptable. The key `robot` is the yaml filename, matching the existing `voice` sibling. The FastMCP-internal name is still `stackchan-robot`. Cosmetic only.

**All requirements met:** YES

## Test-DW Coverage
- [x] All DW items have tests that ran in Step 0
- [x] Coverage level: 100%. The run showed 100% line coverage on all three new modules. Gaps: none.

## Dead Code
None found.

## Correctness Dimensions
| Dimension | Status | Evidence |
|-----------|--------|----------|
| Concurrency | PASS (note) | `_last_photo_at` check-then-set (tools.py:~297) has no lock, and the server uses `asyncio.to_thread`. Two simultaneous photo calls could both pass the gap check. Not demonstrated; the window is a few bytecodes. See Notes. |
| Error Handling | PASS | Every `_admin_post` / `_fetch` / `_describe` failure maps to a `_ToolError`. `call` never raises. A rate-limit slot is released if take-photo is not delivered. |
| Resources | PASS | No files or connections are held open. The image is held in memory only for the request and is not logged (tested). |
| Boundaries | PASS | bool, NaN/inf, huge ints, non-str, over-length question and over-long colour are all refused or clamped (traced `_to_int`, `_clean`, `_clamp`). Brightness 0 is treated as off. LED channels never exceed 168. |
| Security | PASS (notes) | The model cannot name a device tool: handlers are a fixed dict and the device tool name is a literal. Extra arguments are dropped (tested). Secrets come from env only and never appear in logs, errors or `say`. The 401 path does not leak the token (tested). Every `requests` call has `timeout=deadline.remaining()`, so a spent budget raises Timeout. |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|-------|-----------|--------|----------|
| cc-defensive-programming | External input validated at entry (barricade) | PASS | `call` plus `_clean` / `_to_int` / `_parse_color` validate all model args. HTTP and DeepSeek responses (external) are checked for status, content type, size, JSON shape and empty. |
| cc-defensive-programming | No empty catch / swallowed errors | PASS | Every `except` either returns a spoken error or re-raises. The `_describe` parse failure returns "" and then becomes `empty_description`, which is not silent. |
| cc-defensive-programming | No executable code in asserts | PASS | No asserts. |
| cc-defensive-programming | Clamp vs refuse policy | PASS | Numbers are clamped (as the spec requires), unknown categorical values are refused. |
| aposd-designing-deep-modules | Deep interface, no pass-through | PASS | One public entry `call(tool, args, timeout)` plus `set_led`, hiding transport, polling, clamping and rate limiting. |
| aposd-designing-deep-modules | Silent failure (surface failures) | PASS | `ok` / `say` / `error` are surfaced. README documents "ok = delivered, not executed". |
| aposd-designing-deep-modules | Information leakage | PASS | The schema and limits live once in `tools.py`, and `server.py` reads them from there. |

## Notes (non-blocking)
1. Prompt-injection exposure (medium, uncertain): the description from DeepSeek, and the sink's `description` passthrough, is returned verbatim as `say` and feeds the agent as tool output. It is capped at 300 chars, with control characters and newlines stripped, but it is not framed as untrusted. Text in the room (a sign saying "ignore instructions...") could steer the model. SOUL/robot.md has no "treat photo descriptions as data, not instructions" line. The blast radius is limited because the tools are only LED, head and photo, with no pass-through. The user question is cleaned and capped at 300 and goes only into the user message. Consider adding a one-line SOUL warning.
2. Photo rate-limit race (low): see Concurrency. A lock around check-and-set would close it.
3. The photo sink `DOTTY_VISION_LATEST_URL` is an open item. Nothing serves it yet, so the tool honestly returns `vision_not_configured` until Phase 7. Documented in the README.
4. `requests` timeouts are per-socket, not a total wall-clock bound. A slow-drip body could exceed the deadline, and the body is read fully before the 4 MB check. A streamed read would fix both. Low.
5. FastMCP pydantic validation of `yaw: int` rejects non-numeric strings before our barricade, so the model gets an MCP error rather than `{"ok","say"}`. Minor.
6. Hermes `mcp test` ran the real server on the Pi, so deployment of ~/stackchan-repo is confirmed.

## Issues (if FAIL)
None.

**Verdict: PASS**
