# Review: Phase 5 (review 2) - advertised_tools waits for mcp_client.ready

## Executed Results
- `ci-tests.sh tests/test_device_command.py tests/test_dashboard_pi_wifi.py` -> ruff "All checks passed", 88 passed.
- Full `ci-tests.sh` -> 317 passed, coverage 89.28% (gate 56%).
- Probe (python -I): ready absent -> gated; ready None/1/"yes" -> unknown (None); ready True -> gated; ready False -> is_advertised True.

## Requirement checks
1. Upstream: `core/handle/helloHandle.py:56 conn.mcp_client = MCPClient()` (fresh per connection); `MCPClient.__init__` sets `self.ready = False` (plain attribute); `set_ready(True)` is called only in mcp_handler.py `else:` of `nextCursor` check (after the last page); no set_ready(False) elsewhere. The code reads `getattr(conn, "mcp_client")` = same object. PASS.
2. Callers: only http_server.py `_dotty_not_advertised` (set-head-angles line 421; mcp-call line 632, before the wait/non-wait split). Unknown -> None -> proceeds; wait path then hits call_tool_wait: no client -> NoMcpClient -> 409 (unchanged); no device -> 404 (before gating, unchanged); not-ready client -> call sent. Known+missing -> 409 `tool not advertised`. PASS.
3. Once ready is True the gate is by name exactly as before; a tool absent from a complete list returns 409 / is skipped. Not-ready only widens to "unknown". PASS.
4. Tests (tests/test_device_command.py TestAdvertised): unknown/empty/None/garbage mapping, partial list with ready False -> proceed then ready True flips to gated, non-bool ready ("yes") -> unknown, known list gating by original/sanitised name. PASS. (Not covered: ready=None/1 individually; probe shows they behave as non-True.)

## Notes (non-blocking)
- The change is in the working tree (modified device_command.py + test), NOT in the HEAD commit (5174b55 does not touch them). Commit before relying on "HEAD".
- Sibling with the same partial-list flaw, not a caller of is_advertised: `receiveAudioHandle.py:23 _advertised_tools` (no `ready` check) used at lines 37 and 501. With a partial list, `_mcp_call_tool` silently drops a tool on a later page, and the toggle sync (line 501-507) sets `_dotty_toggles_synced = True` and returns if `set_toggle` is on an unfetched page. Out of scope of the stated change; recommend the same `ready is not True` guard.
- Missing `ready` attribute is treated as ready (default True); upstream always has it.
- If a tools/list page lacks a "tools" key, upstream never sets ready, so the list stays unknown (fail-open, acceptable).

**Verdict: PASS**
