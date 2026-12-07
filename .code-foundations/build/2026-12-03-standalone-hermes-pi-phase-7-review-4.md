# Review 4: Phase 7 calendar worker - R2 (hostile ICS) and R4 (regressions)

## Executed Results
- Existing probe (`scratchpad/probe.py`), 24 cases: every call returned in <=1.8 s (unterminated-only 0.94 s). Peak worker RSS <=104 MB. No `_worker.py` left after the call (0 for 2 s after each case). Threads back to the baseline of 2.
- New probes (`scratchpad/r4/p2.py`, `est.py`, `p3.py`, `p4.py`, `fd.py`): 30 worker-level rules, plus hostile-count sweeps through `tools.call`.
- `ruff check .`: All checks passed.
- `make check`: rc=0 (1863 + 317 passed). An earlier `make=2` came from running it while another copy was still going in the background, so I reran it alone.
- `pytest -q tests hermes-mcp custom-providers/hermes_voice`: 1761 passed, 1 skipped.
- Calendar coverage (`--cov-branch`): `_worker.py` 192 stmts 0 missed (partial branches 168->165 and 237->234 only), `tools.py` 100%, `server.py` 100%, `selftest.py` 100%. Line coverage is 100%.

## R2 - hostile or huge ICS content
PREMISE: "A hostile ICS must not keep consuming CPU or memory after the calendar tool call returns. Each call returns within its <= 6 s budget, memory stays bounded, no thread or process outlives the call. Normal events in the same feed must still be returned. One or many hostile events, in any file order, must not cost a normal recurring or one-off event."
EVIDENCE: `_worker.py` `_estimate` (l.~95-130), `_drop_duplicate_blocks`, `attempt()` and its per-event `_alarm`, `MAX_RECURRING_GROUPS=300`. `tools.py` l.293-303 (Popen, kill on deadline).

TRACE, what holds:
- SECONDLY, MINUTELY, huge COUNT, YEARLY/HOURLY/MONTHLY cross products, BYDAY under YEARLY/MONTHLY, BYWEEKNO, BYSETPOS, negative BYMONTHDAY, BYYEARDAY ranges, multiple RRULEs on one event, DTSTART in year 1 or 1900, UNTIL 9999, an INTERVAL of 1e20, RDATE and EXDATE floods, 6000 duplicates, 4000 distinct junk events, 5000 RECURRENCE-IDs, a 5 MB SUMMARY, and 20000 VALARMs were each dropped or bounded quickly. All finished in <=1.8 s and the dentist was returned in each. I wrote 30 worker-level probes. No wide-BY probe in the set was underestimated enough to reach the 1 s alarm, apart from the INTERVAL=0 rule below.
- Process and thread lifetime: the worker is killed at the deadline, and the leftover count was 0 in every run.
- Memory: peak RSS was <=130 MB, with a 768 MB RLIMIT_AS ceiling.
- Unterminated component: the call returns in <=1.4 s with `bad_ics`. Bounded, but see Finding 2.

**Finding 1 (FAIL): cheaply-estimated hostile rules defeat the estimate, and many of them cost normal recurring events.**
- `RRULE:FREQ=DAILY;INTERVAL=0` is estimated at `max(1,int(0))` -> a few hundred iterations, but the real expander spins until the 1 s alarm. `FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30` (a rule that never matches), and the WEEKLY/HOURLY variants, are the same: the estimate is tiny, the real run is unbounded.
- They sort first (cheapest-first queue) and each burns its alarm share. Distinct SUMMARYs keep the dedupe from collapsing them.
- Measured via `tools.call`, feed = N hostile + Dentist (one-off) + weekly-since-1990 + daily-since-1950:
  - N=1: 1.11 s, all kept.
  - N=5: 3.5 s, all kept.
  - N=50: 4.7 s, all kept.
  - N=100, 150, 250, 301, 400: t≈4.85 s. The dentist survives (simple events run first), but the weekly and the daily series are GONE (`events: 1`). Hostile events were placed both before and after the normal ones, with the same result.
- N=400 also gives `102 skipped, 300 failed`. The same loss happens with the never-matching Feb-30 rule (25 MB RSS, so it is a CPU/time-share loss, not memory).
- Call time, memory, and process lifetime stay bounded, so the first half of R2 holds. The "many hostile events must not cost a normal recurring event" half does not: the loss starts somewhere between 50 and 100 hostile events.
- Fix options: reject `INTERVAL<1` in `_estimate`, run a hard cap on a group's total alarm time across the queue (for example, stop after K consecutive alarm failures and always reserve a slice for the rest), or sort the queue by something that is not a guess (a normal-looking rule first).

**Finding 2 (minor, Note-level unless the owner counts it): an unterminated component fails the whole feed.**
- A feed with one or more unterminated `BEGIN:VEVENT` anywhere (head, tail, 5000 then normal events) -> `all_feeds_failed`, and the normal dentist event is lost. It fails fast (0.06-0.13 s) and loudly, so there is no resource problem. It is a reduction in "normal events must still be returned".

**False drops:** none. 20 personal rules (DAILY, weekday, 2TU, -1FR, BYMONTHDAY, last weekday via BYSETPOS, yearly, HOURLY;INTERVAL=4, BYHOUR lists, etc.) from DTSTART 1950/1970/1990/2020 against 7/30/365-day windows: 0 over either threshold. A bare `FREQ=HOURLY` since 1950 (about 666k iterations) would be dropped, which is not a personal-calendar rule.

Other Notes:
- A flood of distinct junk events (4000 spam, or 300 distinct hourly rules) fills the 500-occurrence earliest-first cap, so a later same-day dentist can drop out of the final list. That is cap-by-time as designed, and indistinguishable from real events.
- `_estimate` over-counts BYWEEKNO and BYSETPOS and so drops some odd rules; not a regression.

VERDICT: FAIL (Finding 1).

## R4 - no regressions
- ruff clean: PASS.
- `make check`: PASS (rc=0 on a clean rerun).
- `pytest -q tests hermes-mcp custom-providers/hermes_voice`: PASS (1761 passed).
- Calendar modules at 100%: PASS on lines (0 missed in all four modules). Two partial branches in `_worker.py` (168->165, 237->234); the project gate does not use branch coverage.
VERDICT: PASS.

## Severity and likelihood
Overall: **FAIL**, severity LOW-to-MEDIUM, and very unlikely for an owner-chosen URL.
- The remaining case needs a feed with at least about 50-100 distinct events that each carry a never-matching or INTERVAL=0 rule. A calendar the owner picked and subscribed to themselves will not have that, short of an attacker who controls the feed. No CPU, memory, thread, or process leak was found, and every call stayed within the budget.
- The effect is that the recurring events are silently dropped from one answer; the tool still answers, and says "N failed to expand".
- One or two bad rules (for example a stray INTERVAL=0) cost about 1 s each and nothing else.

**Verdict: FAIL** (R2 Finding 1; R4 passes).
