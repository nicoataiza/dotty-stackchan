# Discovery + Design: Phase 7 - Calendar, web search and tool-use indicator

## Files Found
- Provider: `custom-providers/hermes_voice/{hermes_voice,hermes_client}.py` (hooks `on_tool_started`, `on_reply_started` exist, default no-op).
- Robot LED helper `hermes-mcp/robot/stackchan_robot/tools.py::set_led` (never raises, 0..168).
- Server pattern to mirror: `hermes-mcp/{voice,robot}/stackchan_*/{tools,server,selftest}.py` + `hermes-profile/mcp/{voice,robot}.yaml`.
- Profile installer: `hermes-profile/{install.sh,apply_overlay.py,verify.sh,stackchan/config.overlay.yaml,soul/robot.md}`.
- Thinking face frame: `receiveAudioHandle.py:1245` sends `{"type":"llm","text":"🤔","emotion":"thinking","session_id"}` once at the start of every turn. `core.portal_bridge.active_connections` (device-id -> ConnectionHandler, `.session_id`, `.loop`) and `core.utils.device_command.send_serialized` are importable in the container.
- Dashboard chip reader: `bridge/pi_dashboard.py::_active_tool` (`{"tool","ts"}`, fresh <= 30 s) at `STACKCHAN_ACTIVE_TOOL_FILE` (`/data/state/active-tool.json`); `deploy/pi/data/state` is already mounted rw in xiaozhi (Kid Mode) and in the dashboard.
- Hermes (Pi, v0.23.6): `tools/web_tools.py` (backend autodetect order tavily, perplexity, exa, parallel, keenable, firecrawl, brave-free, ddgs; keyless free tiers when `web.keyless_fallback`), `approval/threat_patterns.py` (`scan_for_threats`).

## Current State
Phases 1-6 committed. Nothing writes the chip file. No calendar server. `web` toolset not in the allow-list. No search key or ICS URL on the Pi (#22 open).

## Gaps
- Tool progress events do arrive in the stream (Phase 5 verified) so no MCP-wrapper fallback is needed for detection.
- Stock firmware has no LED getter in `docs/stock-firmware-tools.json`, so "restore" = off.
- The thinking frame is already sent when a turn starts; the indicator re-sends it on the first tool (keeps the face thinking after a filler or earlier emoji) and is a no-op when the robot is not connected.
- Hermes `web` has keyless fallbacks: enabling it without a key could send queries to a free tier the owner never chose. Mitigated: the toolset is added only while a key is set, and `web.keyless_fallback/keyless_rescue` are false.
- Hermes's `web_extract` has a model-settable `char_limit` (min 2000) and `web_search.limit` (<=100) that the profile cannot cap; SOUL says "limit 3", and the config default extract limit is 4000 chars.
- Phase 6 review notes (#38): (1) strict threat scan, (2) Compress lock, (3) API docs.

## Code Standards
`docs/code-standards.md` applied: side effects never raise into a voice turn (indicator swallows and logs); container-only imports get a dev fallback (`core.portal_bridge`, `stackchan_robot`); typed errors at the transport boundary; `from __future__ import annotations`; py310-compatible code inside the xiaozhi image (the vendored threat file needs 3.11+ and only runs in the 3.12 dashboard image); new dirs added to `make test`/coverage/CI; tests beside the provider; no hard-coded hosts or keys.

## Test Infrastructure
pytest; `make check` = ruff + two pytest runs with combined coverage gate 56%. Robot/voice servers use loopback fakes (`FakeBackend`); calendar mirrors it (`FakeFeed`). CI installs deps explicitly (`.github/workflows/ci.yml`): added icalendar + recurring-ical-events and the calendar tests dir.

## Library choice (calendar)
`icalendar` (RFC 5545 parser, maintained, pure Python, py>=3.8) + `recurring-ical-events` (RRULE/RDATE/EXDATE/RECURRENCE-ID expansion, DST-correct via zoneinfo; depends on icalendar, python-dateutil, tzdata, x-wr-timezone). Rejected hand-rolling RRULE (error-prone, DST traps) and `ics` (weaker recurrence support). Both installed through `uv --with` like the other servers; ~7 small pure-Python wheels, no native build on arm64.

## DW Verification

| DW-ID | Done-When Item | Status | Test Cases |
|-------|---------------|--------|------------|
| DW-7.1 | with a key set, a web question through the real voice path returns an answer citing fresh information; without a key, the `web` tools are absent from the turn's tool list | COVERED (no-key side live; live search OWNER-PENDING) | `test_DW_7_1_*` in `tests/test_hermes_profile_install.py` (key on/off, 7 providers, placeholders, rerun after removal, verify.sh), `test_DW_7_1_no_url_means_not_configured`; Pi: `hermes tools list` with and without a fake key in a scratch profile |
| DW-7.2 | calendar tools return correct events for fixture ICS covering all-day, multi-day, recurring and DST, and for the owner's real ICS URL | COVERED (fixtures live; real URL OWNER-PENDING) | `test_DW_7_2_*` in `hermes-mcp/calendar/tests/test_calendar_tools.py` (all-day, multi-day, RRULE/EXDATE/RECURRENCE-ID, Apr/Oct DST, UTC, floating, cancelled, merge of two feeds), server list test, Pi `--selftest` + `mcp test` |
| DW-7.3 | indicator (LED + thinking face) within 0.5 s of a tool call starting and clears when the reply starts, in tests with the fake device and a live log on the Pi | COVERED | `test_DW_7_3_*` in `custom-providers/hermes_voice/tests/test_indicator.py`; live: fake device + xiaozhi log on the Pi |
| DW-7.4 | provider/ICS timeouts and oversize content handled as in Edge cases | COVERED | `test_DW_7_4_*` (slow feed within budget, oversize, HTTP errors, garbage, hostile titles), filler + Hermes-timeout apology in `test_indicator.py` / existing provider tests |
| DW-7.5 | plain-turn median within 0.2 s of Phase 5; search and calendar latencies recorded in `docs/pi-bench/` | COVERED (plain turn live; search/calendar via fixtures/fake provider, live OWNER-PENDING) | `deploy/pi/bench_hermes_voice.py` on the Pi, `docs/pi-bench/phase-7.md` |

**All items COVERED:** YES (DW count 5 = prompt count 5)

## Design Decisions
- **Indicator** = new deep module `hermes_voice/indicator.py::ToolIndicator` with three hooks (`on_tool_started`, `on_reply_started`, `on_turn_ended`). Wired as the provider's default hooks; a new `on_turn_ended` fires from a `finally` so an aborted/errored/superseded turn cannot leave the LED on. Components (LED, face, chip) are injected callables, so tests need no robot.
- LED: one-thread executor (FIFO keeps on-before-off), `set_led` call uses its default 3 s timeout; the voice thread never waits. Colour soft blue (0,40,140). Restore = off (no getter).
- Debounce = per-session "active" state; only the first tool of a turn lights the LED/face; `tool_describe` and `_`-prefixed tools never name the chip; the chip never shows Hermes's `label` (it carries the user's query).
- Chip file: atomic `os.replace`, mode 644 (dashboard is another uid), removed on clear; the dashboard already ignores files older than 30 s.
- Filler "Let me check." is a `ProviderText` yielded on the first slow tool (default fragments `web_`, `calendar_`), once per turn, only if no reply text has started; flag `tool_filler` (default on) and `tool_filler_tools`.
- **Calendar server**: `stackchan_calendar` (tools/server/selftest). ICS URLs from `STACKCHAN_CALENDAR_ICS_URLS` (<=4, https/http/webcal), 2 MiB cap, 6 s total budget, feeds fetched concurrently by daemon threads, 60 s parse cache, titles only (<=80 chars, control-stripped), <=8 events spoken. URL never logged (urllib3 debug logging silenced). Server registers no tools when no URL.
- **Optional features** are gated in `apply_overlay.py`: `web` toolset needs one of 7 provider keys; an mcp yaml may declare `stackchan_requires_env` (calendar). Not set -> no toolset, server removed from config.yaml, SOUL block omitted. install.sh/verify.sh now check against the effective allow-list in the profile's config.yaml.
- **Carry-overs**: (a) `soul/untrusted.md` always on; (b) `_photo_lock` in robot tools; (c) vendored `bridge/hermes_threat_patterns.py` (MIT, hash-pinned, parity test when a Hermes checkout exists) used by `HermesMemory._clean` for all targets; (d) Compress no longer overwrites the file on growth (flag `grew`), because the lock cannot be held while Hermes works; (e) `api_docs_kwargs()` disables docs/redoc/openapi on the Pi profile.

## Prerequisites
- [x] Required files exist
- [x] Dependencies available (icalendar, recurring-ical-events installed into .venv; uv on the Pi)
- [ ] Owner keys (search provider, ICS URL): not available; live parts owner-pending

## Recommendation
BUILD.
