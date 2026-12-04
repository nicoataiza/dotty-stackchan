# Review: Phase 7 - web search, calendar, tool-use indicator (post-gate)

## Executed Results (Step 0)
- `ruff check .` -> All checks passed.
- `make check` -> 317 passed (coverage 88.14%, gate 56%).
- `pytest -q tests hermes-mcp custom-providers/hermes_voice` -> 1674 passed, 1 skipped.
- Prompt coverage command -> 89 passed; `stackchan_calendar/{tools,server,selftest}.py` and `indicator.py` 100%. `hermes_voice.py` is 85% in that subset (it only runs test_indicator.py). Running its own suite with robot tests gives 303 stmts, 0 missed, so 100%; `robot/tools.py` 100%.
- Own probes (scratchpad, not committed):
  - Filler + indicator ordering test: FAILED the expectation, see Issue 1.
  - Hostile RRULE probe: see Issue 2.
- Pi read-only: Hermes `approval/threat_patterns.py` sha256 `2339e0c9...3bd4dd` equals the sha in the vendored header, and the vendored body hashes to the same value. Profile `.env` is 600. Pi config has `platform_toolsets.api_server: [memory]` (no `web`) and no calendar server, so the keyless state offers neither. No dashboard container is running on the Pi right now (only xiaozhi), so (e) is test-verified only.

## Requirement Fulfillment

### DW-7.1
PREMISE: "with a key set, a web question through the real voice path returns an answer citing fresh information; without a key, the `web` tools are absent from the turn's tool list."
EVIDENCE: hermes-profile/apply_overlay.py (`OPTIONAL_TOOLSETS`, `features`, `build_config`); config.overlay.yaml `web:` (extract_char_limit 4000, keyless_fallback/rescue false); soul/web.md.
TRACE: no key -> `on["web"]` False -> allow-list is `memory` only, SOUL block omitted. Confirmed on the Pi: config has only `memory`. With any of 7 provider keys the `web` toolset is added. Keyless providers are disabled. A fake-SearXNG run is recorded in the bench doc.
VERDICT: PASS for the keyless half (tests plus live Pi). The live-key half is OWNER-PENDING. Note: the result cap "limit 3" is only SOUL text (advisory); the hard cap is the 4000-char extract limit.

### DW-7.2
PREMISE: "calendar tools return correct events for fixture ICS files covering all-day, multi-day, recurring and DST cases, and for the owner's real ICS URL on the Pi."
EVIDENCE: hermes-mcp/calendar/stackchan_calendar/tools.py; tests/test_calendar_tools.py (100% coverage, 89 passed).
TRACE: ICS -> `_download` (2 MiB cap, 6 s deadline) -> icalendar -> recurring-ical-events -> `_Occurrence` -> `_speak`. Fixtures cover the four cases. Real URL is not supplied.
VERDICT: PASS for fixtures. Real-URL part OWNER-PENDING. Robustness exception: hostile RRULE, Issue 2.

### DW-7.3
PREMISE: "the indicator (LED + thinking face) appears within 0.5 s of a tool call starting and clears when the reply starts, shown in tests with the fake device and in a live log on the Pi."
EVIDENCE: indicator.py; hermes_voice.py `_ask_hermes` lines ~453-458 and the `response` loop (`on_reply_started` on first chunk); Pi log `phase7-indicator-20261204-082400.txt` (LED on +3.330, off +6.149, chip memory_lookup).
TRACE (failing path): a `web_*` or `calendar_*` tool starts -> `on_tool_started` (LED/face on) -> filler `ProviderText("Let me check.")` is yielded -> the generator's first-chunk branch calls `on_reply_started` -> indicator cleared while the tool is still running and before any answer text. Demonstrated: after `next(gen)` returned the filler, `ind._active == {}` and LEDs were `[(0,40,140),(0,0,0)]` with the answer not yet produced.
VERDICT: FAIL for the default configuration (tool_filler true, filler_tools web_/calendar_). The plain memory_lookup path works and is evidenced live. The live log has no web/calendar/filler turn, so it never exercised this path.

### DW-7.4
PREMISE: "provider/ICS timeouts and oversize content are handled as in Edge cases (tests)."
EVIDENCE: tools.py `_Deadline`, `_download` (size cap, timeout -> spoken apology), `_clean_title`, `MAX_EVENTS_SAID`; hermes_voice HermesError lines.
TRACE: slow/huge feed -> `_ToolError` -> "I couldn't reach your calendar just now." at <= 6 s. A hostile SECONDLY RRULE returned the apology at 6.005 s (the spoken-apology edge case holds), but see Issue 2 for the leaked worker.
VERDICT: PASS for the tested paths, with Issue 2 as a resource defect.

### DW-7.5
PREMISE: "plain-turn median first-audio latency is within 0.2 s of the Phase 5 number (2.34 s and 2.46 s in two runs); search and calendar turn latencies are recorded in `docs/pi-bench/`."
EVIDENCE: docs/pi-bench/2026-12-04-phase7.md (plain 2.10 / 2.06 / 2.12 s; calendar 3.91 s without filler, 2.15 s with; search 4.43 s / 2.20 s). The raw logs are on the Pi.
VERDICT: PASS (not re-run by me; the logs exist on the Pi). Filler-on rows measure time to the filler, which is what the indicator defect interacts with.

## Carry-overs
- (a) SOUL line. EVIDENCE: soul/untrusted.md (always included; not in OPTIONAL_SOUL). TRACE: render_soul includes it unconditionally. VERDICT: PASS.
- (b) Photo lock. EVIDENCE: robot/tools.py `_photo_lock`; check-and-set under the lock, rollback guarded by `== now`. TRACE: two threads: the second sees the updated `_last_photo_at` and is rate limited (a slightly stale `now` only makes it stricter). 100% coverage. VERDICT: PASS.
- (c) Strict threat scan. EVIDENCE: bridge/hermes_threat_patterns.py, hermes_memory.py `_clean` calls `scan_for_threats(scope="strict")`. TRACE: the Pi's file hash equals the vendored original hash and the vendored body hash. VERDICT: PASS.
- (d) Compress never loses a fact. EVIDENCE: hermes_memory.py `compress` no longer overwrites with the snapshot; tests `a_fact_saved_while_hermes_compresses_is_never_lost`. VERDICT: PASS.
- (e) Docs off. EVIDENCE: pi_profile.api_docs_kwargs used in bridge.py:488; tests `carry_over_38_pi_profile_serves_no_docs...`. TRACE: Pi profile -> docs/redoc/openapi urls None. VERDICT: PASS by tests (dashboard not running on the Pi to probe).

## Test-DW Coverage
- [x] Each DW item has tests or recorded evidence.
- [ ] Coverage level: new modules at 100% line coverage. But no test pins the filler + indicator interaction (Issue 1), so line coverage hid it. No unit-test gap by routine.

## Dead Code
None found. `uv.lock` is an untracked stray (see Notes).

## Correctness Dimensions
| Dimension | Status | Evidence |
|---|---|---|
| Concurrency | PASS | Photo lock correct; indicator uses a lock plus a one-thread LED worker; calendar cache lock. |
| Error Handling | PASS | `call` never raises; URL never in errors/logs (urllib3 logger raised to WARNING). |
| Resources | FAIL | Issue 2: abandoned expansion threads keep running. |
| Boundaries | PASS | days clamped 1..7; title/event/feed caps. |
| Security | PASS with notes | Secret URL not logged. SSRF/redirect: see Notes. |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|---|---|---|---|
| cc-defensive-programming | External input validated at entry (ICS body, env URLs, tool args) | PASS | `_days_arg`, `feed_urls`, `_clean_title`, size cap |
| cc-defensive-programming | No empty catches; failures logged or returned | PASS | all excepts log or convert |
| cc-defensive-programming | Hostile input cannot exhaust the process (trust-boundary parsing) | FAIL | Issue 2 |
| performance-optimization | Measured before and after (latency) | PASS | bench doc with 3 plain runs, calendar/search rows |
| performance-optimization | No unbounded work on a latency path | FAIL | Issue 2 (same trace) |

## Notes (non-blocking)
- SSRF: `requests` follows up to 3 redirects to any host including loopback; only owner-set URLs, and the model sees only a generic apology (the status code goes to the log only). Low risk. Plain `http://` is accepted.
- Several search keys at once leave the choice of provider to Hermes; the `.env.example` says "ONE of" but nothing enforces it.
- `uv.lock` at the repo root is untracked and unreferenced; `requests` is unpinned in calendar.yaml.
- The live indicator evidence covers only a memory tool turn, not web/calendar.
- Live-key web answer and the real ICS URL are owner-pending.

## Issues
1. HIGH (DW-7.3 and edge case "two tool calls ... indicator stays on until the reply"): the "Let me check." filler counts as the reply start, so `on_reply_started` clears the LED, face and chip as soon as a `web_`/`calendar_` tool starts, while it is still running. Default config. Files: custom-providers/hermes_voice/hermes_voice.py (`_ask_hermes` filler yield with the first-chunk branch in `response`). Fix: do not call `on_reply_started` for the filler (or clear on the first non-filler chunk), and add a test that the indicator stays on across filler and second tool call.
2. MEDIUM (Resources / edge case "huge or hostile ICS"): `_run_bounded` abandons a timed-out worker but cannot stop it. An event with `RRULE:FREQ=SECONDLY` (no COUNT, small file) made the call return the apology at 6.0 s, but the worker kept expanding: RSS 360 MB after one call, 726 MB after three, 1.4 GB 10 s later, on a 4 GB Pi. Files: hermes-mcp/calendar/stackchan_calendar/tools.py (`_occurrences`, `_run_bounded`). Fix: bound the expansion (reject or clamp frequencies finer than daily / cap occurrences per event, or run parsing in a killable subprocess), and add a test.

**Verdict: FAIL — Issue 1 (indicator cleared by filler, DW-7.3 and a listed edge case) and Issue 2 (hostile RRULE resource exhaustion, listed edge case). Live-key search and real ICS URL are owner-pending and do not count against the phase.**
