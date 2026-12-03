# Discovery + Design: Phase 5 - HermesVoiceLLM provider

AI-drafted (Claude Sonnet 5.5); human review pending.

## Files Found
- `custom-providers/pi_voice/pi_voice.py` (PiVoiceLLM: turn lock + supersede seq, kid-mode read, guard_tts_stream, routed intents) and `voice_intents.py` (`match_voice_intent`, `split_room_view`; must stay byte-identical).
- `custom-providers/openai_compat/openai_compat.py` (baseline provider; SSE loop, fallback lines, per-turn suffix in the last user message).
- `custom-providers/textUtils.py` (`build_turn_suffix`, `guard_tts_stream`, `enforce_face_stream`, `ProviderText`, `FALLBACK_EMOJI`).
- `hermes-mcp/voice/stackchan_voice/tools.py` (`call(tool, args, timeout_s)`; never raises; env-configured; stdlib + requests).
- `deploy/pi/{compose.yml,config.template.yaml,render_config.py,.env.example,install.sh,Dockerfile,bench_openai_compat.py,verify.py}`; `tests/test_deploy_pi.py`; `custom-providers/xiaozhi-patches/ota_handler.py` (`_timezone_offset_minutes`).
- Pi: xiaozhi container runs as root, Python 3.10, has tzdata, `TZ` honoured by libc (verified `TZ=Australia/Adelaide` -> `tm_gmtoff` 37800).

## Current State
- Pi runs `OpenAICompat` -> Hermes `127.0.0.1:8650` (Phase 2). `hermes_voice/` does not exist. `pyproject` coverage and the Makefile already list `custom-providers/hermes_voice`.
- Memory dir on the Pi: `~/.hermes/profiles/stackchan/memories` (uid 1000, files mode 600).

## Gaps
1. **Ownership of memory files.** The container is root. `tools.py` creates `MEMORY.md`/`PEOPLE.md`/`*.lock` as root, mode 600, so Hermes (uid 1000) could no longer read or lock them. `tools.py` is outside this phase's file scope, so the provider restores ownership to the memory dir's owner after each memory-writing direct tool call (`remember`, `remember_person`). Alternative (run the whole xiaozhi image non-root) rejected: writes under `/opt/xiaozhi-esp32-server` and `$HOME=/root`; too invasive.
2. **Secrets plumbing.** Plan says compose `env_file` from the profile `.env`; that would hand the container every secret in the Hermes profile. Instead `render_config.py` writes `deploy/pi/data/voice.env` (mode 600, gitignored) with only `API_SERVER_KEY` and `DEEPSEEK_API_KEY`.
3. **#26a DST** needs an OTA handler that resolves the offset per request. The only place that can is `ota_handler._timezone_offset_minutes` (outside `deploy/pi/**`; dispatcher's own example). Change is backward compatible: a new value `auto`.
4. Container PYTHONPATH is empty; add `pi_voice/` (for `voice_intents`) and `hermes-mcp/voice/` (for `stackchan_voice`) mounts plus `PYTHONPATH`.

## Hermes streaming findings (verified live on the Pi, `api_server_openai_routes.py` + a probe)
`POST /v1/chat/completions` with `stream: true` emits standard `chat.completion.chunk` frames plus named SSE events:
- `event: hermes.tool.progress` / `data: {"tool","emoji","label","toolCallId","status":"running"}` when a tool starts and `{"tool","toolCallId","status":"completed"}` when it ends. Tools whose name starts with `_` are not sent. `platforms.api_server.tool_progress_events: false` would drop them (it is on).
- Hermes lazy-loads MCP tools: a turn that uses `mcp__voice__memory_lookup` first shows `tool: tool_describe` running/completed, then the real tool. Phase 7 should treat `tool_describe` as "agent is working", not as a user-visible tool.
- Content deltas arrive after the tools finish (first delta was `"\n\n😊"`). `delta.reasoning_content` and `event: hermes.status` / `approval.request` also exist; the provider ignores them.
- Errors: the final chunk carries a top-level `"error": {"message","type"}` with `finish_reason != "stop"`; a crash sends a bare `finish_reason: "error"` chunk then `[DONE]`.
- Session: `X-Hermes-Session-Id` (needs the API key, which we have) loads the history from Hermes's own store and ignores earlier `messages`; the response echoes the id.
- `: keepalive` comment lines are sent during long waits.

## Code Standards
`docs/code-standards.md` read. Applied: face contract via `enforce_face_stream`/`guard_tts_stream`; kid-mode read fails closed; per-turn rules in the system prompt (not appended to every user turn); container-only imports get a dev fallback; new provider dir has `__init__.py`, `<name>.py`, `README.md`, `tests/` and is in `make test` and coverage source. Also following the neighbouring modules: `from __future__ import annotations`, f-string logging (xiaozhi's loguru does not apply `%` args), AI-drafted header, tests next to the provider, no new dependency beyond `requests`.

## Test Infrastructure
pytest + coverage (`make test` runs `custom-providers/hermes_voice/tests`); pi_voice tests load `textUtils` by path; `tests/test_deploy_pi.py` loads deploy scripts by path. Test module basenames must be unique across `hermes-mcp/*/tests`.

## DW Verification

| DW-ID | Done-When Item | Status | Test Cases |
|-------|---------------|--------|------------|
| DW-5.1 | every `ROUTED` case triggers exactly one direct `tools.call`; non-routed/negated/question text streams from Hermes | COVERED | `test_routed_cases_call_exactly_one_tool` (imports `ROUTED` from `pi_voice/tests/test_voice_intents.py`), `test_left_to_the_model_streams_from_hermes` (its `LEFT_TO_THE_MODEL`), room-view marker stripped before routing |
| DW-5.2 | first delta starts with a face emoji on normal/tool/fallback/empty paths | COVERED | `test_first_delta_has_face_*` (normal, whitespace-only first delta, tool ok, tool failure, think_hard preamble, Hermes down, empty ASR) |
| DW-5.3 | Hermes refused/timeout/500 -> spoken fallback within `timeout_s`; failed tool -> honest failure line | COVERED | client tests against a real loopback server (refused port, slow server, 500, mid-stream error frame); provider fallback-line table; `test_failed_tool_is_never_claimed_as_success`, tool raising, garbage result |
| DW-5.4 | filter off by default; on blocks configured words; unreadable state file -> on | COVERED | `test_kid_mode_*` (absent file -> default off, file true/false, unreadable (directory, bad bytes, garbage) -> on), filter replaces a blocked reply and a blocked direct-tool line |
| DW-5.5 | `make check` passes, coverage includes hermes_voice and hermes-mcp | COVERED | `make check` run; per-module coverage figures in the report |
| DW-5.6 | `voice_intents.py` unchanged | COVERED | `git diff --exit-code origin/main -- custom-providers/pi_voice/voice_intents.py` (plus a byte-compare test against `HEAD`'s blob is not needed) |
| DW-5.7 | Pi benchmark median <= baseline + 0.1 s | COVERED (measure on Pi) | `docs/pi-bench/2026-12-04-hermes-voice.md` |

**All items COVERED:** YES (7/7)

## Design: HermesVoiceLLM (design-it-twice)

### Approaches
1. **Subclass/wrap `OpenAICompat`**: reuse its streaming, add routing in front.
2. **One provider module doing HTTP, SSE, routing and policy inline** (pi_voice style).
3. **Provider + a small deep `HermesClient`** (SSE and error taxonomy hidden behind `stream(messages, session_id)`), turn bookkeeping in a private `_Turns` helper, tool routing table-driven.

### Comparison
| Criterion | 1 | 2 | 3 |
|---|---|---|---|
| Tool-progress signal for Phase 7 | no (text only) | yes | yes |
| Session header, per-session lock, abort | no | tangled | yes |
| Testability (real HTTP loopback vs fakes) | poor | poor | good: client against a fake server, provider against a fake client |
| Interface size | inherits 300 lines of config | one big class | client: 1 method; provider: `response()` + 2 hooks |

### Choice: 3
- `hermes_client.py`: `HermesClient.stream(messages, session_id) -> Iterator[Text | ToolProgress]`; raises one `HermesError(kind)`; hides SSE framing, auth header, session header, connect/read/first-token timeouts, `[DONE]`, error frames.
- `hermes_voice.py`: `LLMProvider.response(session_id, dialogue, **kw)`. Private: `_Turns` (per-session lock, newer turn supersedes, cleanup), `_TOOL_ROUTES` table (tool -> argument name, timeout), fallback-line table keyed by error kind, `_read_kid_mode(default)`.
- **Hook point for Phase 7:** `provider.on_tool_started(session_id, tool, label)` and `provider.on_reply_started(session_id)`, no-op defaults, exceptions swallowed. Fired for Hermes `hermes.tool.progress status=running` and for direct tool calls; `on_reply_started` fires once, with the first spoken chunk.
- **Conversation:** `X-Hermes-Session-Id: stackchan-<xiaozhi session id>` (sanitised). Only `[system, user]` are sent; the turn rules (`build_turn_suffix`) and room view go in the system message, so the stored history carries clean user text (the baseline appended ~1.3 k chars of rules to every stored user turn if we kept it in the user message).
- **Output:** every path (Hermes, direct tool, fallback) runs through `guard_tts_stream` (face first, fail-closed filter in Kid Mode).
- **Direct tools:** speak `say` from `tools.call`: face + say on `ok`, face + say on `ok: false` (tools phrase failures honestly) with a generic line when `say` is missing or the result is malformed. `think_hard` first speaks a `ProviderText` preamble. In Kid Mode `take_photo` is refused without calling the tool.

### Depth check
Interface: constructor config + `response()` + two hook attributes. Hidden: SSE parsing, error taxonomy, deadlines, session ids, supersede/abort, ownership repair, kid-mode state reading.

## Prerequisites
- [x] Phase 2 and 3 outputs present (`deploy/pi`, `tools.call`).
- [x] Hermes reachable on the Pi; probe done.

## Recommendation
BUILD.

## Outcome (after build)
- 7/7 DW COVERED. `custom-providers/hermes_voice` 100% line coverage (hermes_voice.py 254/254, hermes_client.py 117/117); CI-style combined gate 84.04% (>= 56). `make test` on its own stops at ~44% for the same reason it stops at ~40% on the base commit: dotty-behaviour's tests run in CI as a second, appended pytest process.
- DW-5.7: plain-turn median first audio 2.34 s and 2.46 s against the 2.55 s baseline (limit 2.65 s). Tool turns 4.55 s, direct-tool turns 1.12 s. Details and thermals: `docs/pi-bench/2026-12-04-hermes-voice.md`.
- Pi left on `HermesVoiceLLM`; rollback is `deploy/pi/switch-llm.sh OpenAICompat`.
- Live checks on the Pi: container healthy with the provider loaded; direct `remember` through the container wrote `MEMORY.md` as uid 1000 and a fresh Hermes session answered from it (test entry then removed); OTA reply offset 630 min (Adelaide, DST) from `auto`.
