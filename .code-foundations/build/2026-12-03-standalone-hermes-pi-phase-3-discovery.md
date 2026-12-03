# Discovery + Design: Phase 3 - Voice-tools MCP server

## Files Found
- Sources to port: `dotty-pi-ext/src/tools/{remember,remember_person,recall_person,memory_lookup,think_hard,play_song,take_photo}.ts`, `lib/xiaozhi_admin.ts`.
- Admin contract: `custom-providers/xiaozhi-patches/http_server.py` (`GET /xiaozhi/admin/songs` -> `{base, files}`; `POST play-asset {asset, after_turn}`; `POST take-photo {question}` -> `{ok}` fire-and-forget, 503 no device; 401 on bad `X-Admin-Token`).
- Overlay machinery: `hermes-profile/apply_overlay.py` (`mcp/<name>.yaml` -> `mcp_servers.<name>`), `${VAR}` / `${userHome}` interpolation by Hermes MCP config; bare `uv` resolves to Hermes-managed uv.
- `hermes-mcp/` did not exist (Makefile/pyproject already tolerant).

## Current State
Nothing for this phase exists. TS arg names equal the plan's signatures (`fact`; `name`+`fact`; `name`; `query`; `question`; `name`; none). No deviation.

## Assumption verification (Hermes memory, MED -> VERIFIED)
Hermes `memory` toolset = two flat files per profile: `<HERMES_HOME>/memories/MEMORY.md` and `USER.md`, entries joined by `"\n§\n"`, char budget 2200 / 1375, injected FROZEN into the system prompt at session start. Writers coordinate through `flock(LOCK_EX)` on `<file>.lock` and atomic temp+rename; the source explicitly anticipates "external writers (MCP bridges)". So an MCP server (or the xiaozhi container with the dir bind-mounted rw) can read/write it safely by following the same protocol; no Hermes API needed. A new session reads the files fresh, so DW-3.2 holds. Hermes scans entries for injection patterns at load (`[BLOCKED]`), so we screen too.
Limits: 2200 chars is small. `remember` entries go to MEMORY.md (so Hermes natively sees them in-prompt); when full, `remember` says so (ok False). Raising `memory.memory_char_limit` in the profile is an owner/overlay choice (outside this phase's file scope).
Person facts go to a sibling file `PEOPLE.md` (same format/locking, NOT in the prompt, so no prompt growth): `person:<id> | fact` approved, `person_pending:<id> | fact` held. `memory_lookup` searches MEMORY.md + USER.md + approved PEOPLE.md.

## Gaps
- Kid-safety review gate used dotty-behaviour (`/api/voice/person_review_status`), absent in standalone. Replace with env `STACKCHAN_REVIEW_NAMES` (comma list of names whose facts are held pending); empty default = no hold. Conservative, reversible.
- `take-photo` is fire-and-forget; the description comes from a vision sink. Contract used: after POST, GET `DOTTY_VISION_LATEST_URL` with `?since=<epoch>` expecting `{"description": str}` (the dotty-behaviour `/api/vision/latest/{device}` shape). Unset -> friendly "can't see" (ok False). Phase 5/6 must set it; flagged as a decision.
- think_hard: llama-swap -> DeepSeek direct `https://api.deepseek.com/v1/chat/completions`, model `deepseek-flash`, `reasoning_effort: high` (envs `STACKCHAN_THINK_MODEL`, `STACKCHAN_THINK_EFFORT`, `DEEPSEEK_BASE_URL`).

## Code Standards
Typed errors at transport boundary, never raise into a voice turn; `from __future__ import annotations`; fake HTTP in tests; no hard-coded hosts/keys; ruff E,F.

## Test Infrastructure
pytest + unittest style; `make test` collects `hermes-mcp/*/tests`. Tests put `hermes-mcp/voice` on sys.path.

## DW Verification
| DW-ID | Item | Status | Test Cases |
|---|---|---|---|
| DW-3.1 | `hermes mcp test` lists 7 tools w/ schemas | COVERED | `test_DW_3_1_server_lists_seven_tools_with_schemas` (in-process FastMCP list_tools) + on-Pi `hermes -p stackchan mcp test stackchan-voice` |
| DW-3.2 | remember in one session -> memory_lookup in a new one | COVERED | `test_DW_3_2_remember_then_lookup_new_store`; on-Pi live check via two separate processes |
| DW-3.3 | every tool vs fake admin/memory incl. not-found, timeout, 401, oversized, question, rate-limit | COVERED | `test_DW_3_3_*` per tool/path |
| DW-3.4 | `--selftest` offline on Pi | COVERED | `test_DW_3_4_selftest_passes` + run on Pi |
| DW-3.5 | tools imports w/o `mcp` | COVERED | `test_DW_3_5_tools_imports_without_mcp` (subprocess with `mcp` import blocked) |
**All items COVERED:** YES

## Design (design-it-twice)
Approaches: (A) one module per tool + registry; (B) `tools.py` deep module with single `call(tool,args,timeout_s)` entry, handlers private; (C) class-per-backend injected objects. Choice B (hybrid with small private `_MemoryFile` helper): public interface = `call` + `TOOLS` (name -> JSON-schema spec, consumed by server.py so schemas live once). Hides file format, locking, matching, admin protocol, rate limiting. `call` never raises (barricade): validates tool name/arg types/strings, strips control chars, caps lengths, returns `{ok, say, data}`. Config read from env at call time (testable via monkeypatch). Server is a thin FastMCP wrapper registering the 7 tools from `TOOLS`.
Validation policy: arguments are untrusted -> type check, trim, strip control chars/`§`, cap (fact 500, name 60, question 500, query 200, song 100), reject injection phrases and question-facts; person ids restricted to `[a-z0-9 _-]`.
