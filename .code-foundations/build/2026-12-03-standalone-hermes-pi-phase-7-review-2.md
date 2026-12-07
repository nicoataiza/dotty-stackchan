# Review 2: Phase 7 (focused re-review of R1-R4)

Probes: /tmp/claude-1000/s/237264710621/scratchpad/probe_r1.py, probe_r2.py, probe_r2b.py (local HTTP feed server, ALLOW_PRIVATE=1 only in the probe).

## Executed results
- `ruff check .` -> All checks passed.
- `make check` -> lint + tests green: 1803 passed, 1 skipped; dotty-behaviour 317 passed; combined coverage gate met (88.2% vs 56%).
- `custom-providers/hermes_voice` alone: 208 passed, `hermes_voice.py` 100%, `indicator.py` 100%.

## R1 - indicator stays on through the filler (DW-7.3, two tool calls)
PREMISE: LED/face/chip must stay on through filler or preamble text and clear only at the first real answer chunk.
EVIDENCE: hermes_voice.py:380-390 (`first and not isinstance(chunk, ProviderText)`; `on_turn_ended` in `finally`); textUtils.py:436 keeps the ProviderText marker through the face guard; tests test_indicator.py:399 and :417.
TRACE (own probe, `next(gen)` stepping, real ToolIndicator with fake LED):
- web_search running, then Text: filler chunk -> LED events 1, active, chip on; next chunk -> LED off, chip gone. PASS.
- calendar running, completed, web running, then Text (two tools): same, one LED on, one LED off. PASS.
- Same with filler then no text (error): filler keeps it lit; apology chunk clears. PASS.
- Matches the Pi evidence file (filler line chip=on, LED off at the first answer chunk).
VERDICT: PASS.
Notes (not failures, undemonstrated as defects against the stated rule):
- Model-authored narration is a plain Text event, so it counts as the reply. Probe "tool1, Text('Now I'll check the web.'), tool2, answer": LED on, off at the narration, on again at tool2, and it then stays on through the final answer until the generator ends (`first` is already False). Two tool calls with narration between them therefore flicker. Narration is not distinguishable from an answer, so this is a design limit.
- Model text before the first tool: the indicator comes on after the text and clears only at turn end (probe "model preamble BEFORE tool"). Harmless.

## R2 - hostile ICS
PREMISE: each call returns within the 6 s budget; memory bounded; no thread or process outlives the call; normal events in the same feed still returned.
EVIDENCE: tools.py:_occurrences (child process killed at the deadline, kill+communicate on every exit path); _worker.py (RLIMIT_AS 768 MiB, RLIMIT_CPU 8 s, SECONDLY/MINUTELY dropped, 500-occurrence cap).
TRACE: normal "Dentist" event in each feed, plus one hostile event. Call time, thread delta after call, child peak RSS, worker processes for 15 s afterwards:

| hostile rule | time | result |
|---|---|---|
| SECONDLY / MINUTELY / lowercase / MINUTELY+COUNT=2e9 | 0.06 s | Dentist returned, worker skipped. PASS |
| DAILY COUNT=2e9 from year 1; DAILY from year 1 | 0.8 s | Dentist returned. PASS |
| RDATE flood | 0.1 s | 500 hostile kept, Dentist lost to cap (not spoken: "And 492 more") |
| 20000 same-time events | 1.9 s | Dentist lost to the 500 cap |
| YEARLY BYYEARDAY x BYHOUR x BYMINUTE | 0.9 s | 500 hostile kept, Dentist lost to the cap |
| YEARLY BYMONTH x BYMONTHDAY x BYHOUR x BYMINUTE x BYSECOND | 2.9 s | worker hits the 768 MiB limit (child peak 733 MB) -> whole feed `bad_ics`, Dentist NOT returned |
| HOURLY x BYMINUTE x BYSECOND | 4.8 s | whole feed `bad_ics`, Dentist NOT returned |
| DAILY x BYHOUR x BYMINUTE x BYSECOND | 3.0 s | whole feed `bad_ics`, Dentist NOT returned |
| HOURLY from year 1 (not filtered) | 6.02 s | killed at deadline, whole feed `timeout`, Dentist NOT returned |

In every case: elapsed <= 6.02 s, parent threads delta 0, parent RSS 33-41 MB, `pgrep -f '[_]worker.py'` empty immediately and for 15 s after. The time, memory, thread and process bounds hold.
What fails: the requirement that normal events in the same feed are still returned. Only SECONDLY/MINUTELY are filtered per event, and the feed's own tests use only a mild YEARLY rule (336 hits a year, test_calendar_tools.py:320). Any other expensive rule (a wide YEARLY with BYHOUR/BYMINUTE/BYSECOND, HOURLY with a wide BYSECOND, or a long-running HOURLY) kills or exhausts the single worker, and the owner's legitimate events in that feed are lost too ("I couldn't reach your calendar"). Floods that stay under the limits also push normal events past the 500 cap, because the cap is applied in start-time order rather than per event.
VERDICT: FAIL (bounds PASS; "normal events still returned" demonstrated unmet for a wide YEARLY rule).
Fix: expand each recurring event separately (per-event worker or per-event time and occurrence budget, dropping only the offending event), or reject rules whose BYxxx cross product is large; apply the occurrence cap per event, not per feed. Add a test with a wide YEARLY/BYHOUR/BYMINUTE rule beside a normal event.

## R3 - private address refusal
PREMISE: refuse loopback, link-local, private addresses for the URL and every redirect hop unless the owner override is set.
EVIDENCE: tools.py:_check_public called for every hop in `_download` (redirects followed by hand, `allow_redirects=False`, max 3).
TRACE (`_check_public` probe, override unset): refused 127.0.0.1, localhost, ::1, ::ffff:127.0.0.1, ::ffff:7f00:1, 0.0.0.0, 2130706433, 0x7f.1, 169.254.169.254, 10/8, 192.168/16, 100.64/10, fe80::, ::ffff:10.0.0.1, 2002:7f00:1::, ftp://; allowed example.com. Redirect hop checking and the `.is_global` rule are in the existing tests that passed.
Override: only the exact string "1" in `STACKCHAN_CALENDAR_ALLOW_PRIVATE` lifts it; default is unset (safe). Documented in README.md (Environment table, Limits paragraph), .env.example and calendar.yaml pass-through.
VERDICT: PASS.
Residual: DNS rebinding (the name is resolved again by the connection, TOCTOU) is acknowledged in the `_check_public` docstring but not in the README. For an owner-set URL this matters little: the owner picks the host, and the attack needs a hostile feed host plus a reachable internal service that answers a GET and leaks through titles only. `64:ff9b::7f00:1` (NAT64 prefix) is judged global, which only matters behind a NAT64 gateway. With the override on, the check is fully off, including for redirects.

## R4 - regressions
- ruff clean; make check green with the combined coverage gate met.
- New/changed modules: `indicator.py` 100%; `hermes_voice.py` 100% in its own suite. In the combined `make check` run it shows 98% (lines 110-113 and 242-243: import-fallback branches that depend on which modules other tests have already loaded). A note, not a defect.
- `selftest.py`, `tools.py`, `server.py` 100%.
- `_worker.py` runs only in a subprocess so it is outside coverage. Real-subprocess tests exercise SECONDLY drop, cap, floating times, cancelled, DST, and the kill path (test_calendar_tools.py:322, :343, :363, :472); adequate, but the memory-limit failure path is not tested (see R2).
VERDICT: PASS.

## Correctness dimensions (affected areas)
Resources: process, thread and memory bounded (verified). Error handling: failures degrade to speech, never raise. Boundaries: R2 cap loses normal events. Security: R3 pass.

## Issues
1. Hostile recurrence rules still destroy the owner's normal events in the same feed (wide YEARLY with BYHOUR/BYMINUTE/BYSECOND; HOURLY with wide BYSECOND; HOURLY from an ancient DTSTART; per-feed 500 cap).
   - File: hermes-mcp/calendar/stackchan_calendar/_worker.py:main (single expansion for the whole feed), tools.py:_occurrences
   - Demonstrated by: probe_r2b.py cases `yearly-wide`, `hourly-bysecond`, `daily-bysecond`, `hourly-year1`, `yearly-wide-2`.
   - Fix: per-event isolation/budget as described under R2.

**Verdict: FAIL** (R2 only; R1, R3, R4 pass).
