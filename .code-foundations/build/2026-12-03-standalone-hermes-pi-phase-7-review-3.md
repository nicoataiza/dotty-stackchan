# Review 3: Phase 7 - calendar worker (R2 hostile ICS, R4 regressions)

## Executed Results
- `ruff check .` -> All checks passed.
- `make check` -> 317 passed, coverage 88.47% (gate 56%).
- `pytest -q tests hermes-mcp custom-providers/hermes_voice` -> 1739 passed, 1 skipped.
- Calendar coverage (`pytest hermes-mcp/calendar --cov=stackchan_calendar --cov-branch`) -> 113 passed. `_worker.py` 170 stmts, 0 missed lines, 1 partial branch (206->203); `tools.py` 100%; `selftest.py`, `server.py` 100%.
- Own probes: `/tmp/claude-1000/s/237264710621/scratchpad/probe.py`. Each case served the feed through `FakeFeed` and `tools.call("calendar_upcoming", {"days": 7}, timeout_s=6.0)`. I measured wall time, children's peak RSS (`ru_maxrss`), parent threads, and leftover `_worker.py` processes (checked via /proc cmdline) for 2-15 s after the call.

## R2: hostile ICS must not keep consuming CPU or memory after the call, and normal events must survive

PREMISE: "a hostile ICS must not keep consuming CPU or memory after the calendar tool call returns ... Each call must return within its <= 6 s budget with bounded memory, and no thread or process may outlive the call. Normal events in the same feed must still be returned. One hostile event must not cost the others."
EVIDENCE: `_worker.py:_too_costly` (iteration estimate, lines ~85-108), `_alarm`, `attempt()` and the budget shares in `run()`; `tools.py:_occurrences` (child process killed at the deadline).

Per-probe results (call time / worker peak RSS / leftover workers after 4-15 s / normal "Dentist" event returned):

| Probe | Result |
|---|---|
| SECONDLY, MINUTELY (no COUNT) | 0.06 s, 45 MB, 0 leftover, Dentist yes; hostile skipped |
| DAILY COUNT=999999999 | 0.06 s, 45 MB; treated as an ordinary daily event |
| YEARLY month x monthday x hour x minute cross product | 0.06 s, skipped, Dentist yes |
| HOURLY BYMINUTE x BYSECOND from 1970; HOURLY from 1900 | 0.06 s, skipped, Dentist yes |
| RDATE flood (30000 in one property; 4000 as separate lines) | 0.38 s / 0.13 s, skipped, Dentist yes |
| 6000 duplicate events then Dentist | 0.07 s, 1 Spam + Dentist |
| 5000 distinct SECONDLY events (UIDs differ) then Dentist | 0.07 s, Dentist yes |
| Mix: 3 hostile + 5000 spam + Dentist | 0.54 s, Dentist yes |
| UID collision (hostile with the Dentist's UID, skipped as costly) | Dentist yes |
| RECURRENCE-ID override of a daily series, and 5000-override flood | 0.06 s / 0.68 s, 48 MB; capped at 50 for the group |
| VTIMEZONE with 3000 wide YEARLY sub-rules; VTIMEZONE with SECONDLY | 0.47 s / 93 MB; 0.06 s; Dentist yes |
| Unterminated `BEGIN:VEVENT` x140000 (invalid feed) | returns at 6.01 s with `ok=False`, no leftover process (child killed) |
| Threads / processes | parent threads back to baseline after every call; 0 leftover `_worker.py` in every sample window, including 15 s windows |

Memory stayed well under the 768 MB RLIMIT_AS in every case (worst 312 MB).

**Demonstrated defect (fail).** The cost estimator `_too_costly` multiplies only the `BY_KEYS` list lengths. It does not account for how many candidates BYDAY expands to under YEARLY (~52 per BYDAY value) or MONTHLY. So wide rules pass the check and are then expanded for the full per-event alarm of 1 s (`EVENT_ALARM_S`). The recurring-group loop shares one 0.9 x budget (about 4.8 s). A few such events use it up, and every later recurring group is then dropped with `failed += 1`.

Probe `slow_pass_xN`: N distinct events `RRULE:FREQ=YEARLY;BYDAY=MO,TU,WE,TH,FR,SA,SU;BYHOUR=0..23;BYMINUTE=<10 values>` with DTSTART 1900 (estimate ~211k, under the 300k limit), followed in file order by a normal recurring event, "Weekly standup" (`FREQ=WEEKLY;BYDAY=SA`), and a one-off Dentist.

| N | Call time | Peak RSS | Weekly standup | Dentist |
|---|---|---|---|---|
| 1 | 1.07 s | 87 MB | returned | returned |
| 2 | 2.08 s | 150 MB | returned | returned |
| 3 | 3.09 s | 197 MB | returned | returned |
| 4 | 4.07 s | 211 MB | returned | returned |
| 5 | 4.87 s | 250 MB | **dropped** | returned |
| 6 | 4.88 s | 312 MB | **dropped** | returned |
| 10 | 4.88 s | 311 MB | **dropped** (11 failed) | returned |
| 60 | 4.86 s | 208 MB | **dropped** (51 failed) | returned |

TRACE: 5+ distinct estimator-passing hostile events -> each burns the full 1 s alarm and then fails -> `left(0.9)` reaches <= 0 -> `attempt()` returns [] for the remaining groups -> the normal recurring event is lost. The prompt's own list ("wide YEARLY/HOURLY rules with large BYxxx cross products", "a mix of several hostile events with a normal one", "normal event placed after a flood in file order") covers this case. The one-hostile-event case passes; the several-hostile-events case does not.

Resource bounds hold: every call returned in <= 6.01 s and no process or thread outlived it. The shortfall is the "normal events must still be returned" half.

Fix: add the BYDAY (and BYSETPOS-free weekday) expansion factor to the estimate, using ~52 for YEARLY and ~4.3 for MONTHLY. Or give each recurring group a per-event slice of the remaining budget (for example remaining / groups_left), so a run of slow events cannot starve later ones. Or lower the alarm after the first few failures.

VERDICT: FAIL

## False-drop check (skip heuristics vs legitimate personal events)

Run at worker level, window = 7 days from 2026-04-04 08:00 Adelaide. None was skipped or failed.

| Rule | Window occurrences |
|---|---|
| DAILY since 1990 | 7 |
| DAILY since 1970 | 7 |
| DAILY since 1900 | 7 |
| WEEKLY BYDAY=MO..FR since 1990 | 5 |
| MONTHLY BYDAY=2TU since 1990 | 0 (correct; the 2nd Tuesday is 14 April) |
| MONTHLY BYDAY=-1FR since 1990 | 0 (correct) |
| YEARLY since 1950 | 1 |
| YEARLY BYMONTH=4;BYMONTHDAY=7 since 1990 | 1 |
| DAILY BYHOUR=9,12,15 since 1990 | 21 |
| DAILY BYHOUR x BYMINUTE since 1990 | 28 |
| HOURLY INTERVAL=3 since 1990 / 2000 | 50 (capped at 50 per event) |
| WEEKLY with UNTIL | 1 |

No false drops. Only HOURLY INTERVAL=1 since about 1990 (more than 300k estimated iterations) would be skipped; that is not a plausible personal event.

## R4: no regressions

PREMISE: "`ruff check .` must be clean. `make check` must pass. `pytest -q tests hermes-mcp custom-providers/hermes_voice` must pass. New and changed calendar modules must have 100% coverage."
EVIDENCE: the commands above.
TRACE: all three commands exit 0. Calendar modules show 100% line coverage; the single partial branch is `_worker.py` 206->203.
VERDICT: PASS

## Dimensions and loaded skills

- Defensive programming (barricade): the worker is a hard barricade around the untrusted feed. It is a child process with RLIMIT_AS and RLIMIT_CPU, per-event alarms, and a parent kill at the deadline. The `except (_Slow, Exception)` handlers are not empty: they count `failed` and log it. PASS apart from the budget-starvation defect above.
- Performance (measure-first): the estimate-versus-actual mismatch for BYDAY was measured, not guessed, using the `slow_pass_xN` series above. The defect is demonstrated, so it is FAIL.

## Notes (non-blocking)
- `unterminated` (invalid feed): the `_VEVENT` regex scans from every `BEGIN:VEVENT` with no `END`, which is quadratic. It runs before any alarm, and the parent kills the child, so the call ends at 6.01 s. That is 10 ms over the budget, and the invalid feed is lost anyway.
- Thousands of distinct, plausible same-day events (4000 one-offs, or 300 distinct hourly rules) fill the 500-occurrence time-ordered cap, so a later 2 PM event is cut. This is a by-design cap, not a resource issue, so it is noted rather than failed.
- My `uid_collide_override` probe (non-hostile daily "Boom" sharing the Dentist's UID with no RECURRENCE-ID) returned only Boom. Same-UID components are merged by the library, and a duplicate UID is invalid ICS, so I did not treat it as a defect.

**Verdict: FAIL** (R2: several distinct estimator-passing hostile recurrence rules exhaust the shared 0.9 x budget and drop a normal recurring event placed after them. R4 passes.)
