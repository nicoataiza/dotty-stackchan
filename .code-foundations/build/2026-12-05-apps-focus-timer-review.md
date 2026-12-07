# Review: Apps pane + Focus Timer

## Executed Results
- ruff check . -> All checks passed
- pytest (apps, test_dashboard_pi_apps, test_dashboard_pi) -> 173 passed; coverage: pi_apps.py 100%, focus_timer.py 100%, server.py 100%, tools.py 100%
- make check -> 317 passed, total coverage 89% (gate 56%), exit 0

## R1 Apps pane + Focus Timer
PREMISE: Apps pane that can hold more apps; Focus Timer with presets, custom, start, stop, +5, live remaining.
EVIDENCE: bridge/templates/pi/focus_timer.html (presets, custom number input, Stop, +5 min, role=timer clock); bridge/pi_apps.py routes; apps screenshot 375x812 and 1280x800.
TRACE: GET /ui/pi/apps/focus-timer -> panel; POST start/stop/extend -> timer ops -> panel; 1s poll with rev -> 204 when unchanged. Tests pass.
VERDICT: PASS

## R2 Mobile friendly
PREMISE: touch >=44px, no horizontal scroll at 375px, readable type, features/Basic auth/CSRF kept.
EVIDENCE: dashboard_pi.html:55-64 (44px floor for .btn/.btn-sm/.input/.select, 16px inputs), :32 overflow-x hidden, tab bar min-height 3.5rem; kid_mode.html min-h-11; robot.html grid layouts. Screenshots: apps and robot at 375 show no sideways overflow, large targets. (robot-full shows the fixed tab bar overlapping content, which is a full-page-capture artefact of a fixed bar.)
TRACE: viewed screenshots; CSS rules read. Not measured in a live browser by me.
VERDICT: PASS

## R3 Shared state, concurrency, bounds, restart
PREMISE: one shared state; phone and voice interchangeable; concurrency safe; durations bounded; survives restarts.
EVIDENCE: focus_timer.py flock + atomic replace (threads and multi-process tests pass); parse_minutes 1..180; extend ceiling on REMAINING time (focus_timer.py extend()); _coerce requires 0 < duration_s <= 180*60 (focus_timer.py ~L100).
TRACE (DEFECT, reproduced): start(175); +10 min of clock; extend(5) -> duration_s=10800 OK; +5 min; extend(5) -> remaining check passes (<=180 min) but duration_s becomes 11100 > 10800. The next _load -> _coerce raises ValueError("duration_s") -> record replaced by idle. Observed output: state "running" returned by extend, then status() -> "idle", remaining 0. The running timer silently vanishes, its expiry never fires, and the phone and robot lose the timer. Triggered by plain "+5 min" use on any long timer (or any timer whose accumulated extensions push duration past 180 min, e.g. start 180, wait 100, extend 100). The tests cover duration sums only far below the ceiling (60+80 min).
VERDICT: FAIL (bounds validator contradicts extend; data loss of a running timer)

## R4 Expiry once, honest reporting
PREMISE: robot told if reachable; phone shows expiry; fires once incl. across restart; unreachable reported honestly.
EVIDENCE: claim_expiry flips pending->claimed under lock; record_announce outcomes spoken/robot_offline/stale/error; ANNOUNCE_TEXT; Pi logs show "finished (robot_offline)" and "finished (spoken)"; state file announce "spoken".
TRACE: watcher -> claim (once) -> POST admin/say -> 503 => robot_offline, no fake success. At-most-once is documented in the module docstring. Minor: crash between claim and record leaves "claimed" forever (phone shows "Telling the robot..."); acceptable under documented at-most-once.
VERDICT: PASS (but a timer lost by the R3 defect never expires)

## R5 Security
- All /ui/pi/apps routes carry the router-level dash._verify_dashboard_auth dependency; CSRFMiddleware is app-wide; tests assert 401 anonymous and forged-token POST changes nothing. PASS
- Voice path: server only reads STACKCHAN_FOCUS_TIMER_FILE from env (set in Hermes config, not model-controlled); model args reach only parse_minutes/clean_label; no path argument. PASS
- Corrupt/hostile file: _load catches OSError/ValueError, _coerce checks types, NaN/inf/bool/negatives, label sanitised; tests cover. PASS (note the over-strict duration rule above feeds R3).
- Secrets: apps.yaml has no keys; test asserts it. PASS
- Container: Pi docker inspect: user 1000:1000, CapDrop [ALL], ReadonlyRootfs true. PASS
- tailwind SRI: sha384 of bridge/static/tailwind.min.css = Bb03MdEF+...Y6O, matches integrity in dashboard.html and dashboard_pi.html. PASS
- Public-repo hygiene: grep of new/changed files for LAN IPs, MAC, /home/<user>, owner name, raspberrypi.local found none. PASS
VERDICT: PASS

## R6 Coverage, make check, robot-card fix
EVIDENCE: 100% line coverage on all four new modules; make check exit 0 (317 passed). robot.html adds hx-target="this" on #songs-list and #pi-photo (inherited hx-target had replaced the robot card) and a #dance-result target.
VERDICT: PASS (100% line coverage did not catch the R3 defect: the extend-then-reload path at the ceiling is untested)

## R7 Deployed Pi consistency
EVIDENCE: docker ps: stackchan-dashboard healthy; Hermes config stackchan profile has mcp_servers.apps (uv ... server.py, env state file); SOUL.md contains "Your timer" block; state file focus-timer.json mode 600 owned by uid 1000 shows announce "spoken"; logs show watcher outcomes and no tracebacks; sha256 of pi_apps.py and focus_timer.py match across local, Pi repo and the container. (`hermes` not on the non-interactive PATH; used the profile config instead.)
VERDICT: PASS

## Notes (non-blocking)
- "claimed" can stick after a crash (documented at-most-once).
- State file mode 0600 relies on mkstemp; fine for uid 1000 shared by the host user.
- Start while a finished+pending timer exists drops the unclaimed announcement (reasonable).

## Issues (by severity)
1. HIGH - Running timer silently becomes idle after extensions push duration_s past 180 min.
   - File: hermes-mcp/apps/stackchan_apps/focus_timer.py (_coerce duration_s check vs extend() duration_s += mins*60)
   - Demonstrated: script above (start 175, extend 5 twice with clock advance -> status idle).
   - Fix: bound only the remaining time (already done in extend); relax _coerce to a sane larger cap (e.g. duration_s <= 2*MAX) or keep duration_s capped (min(duration, MAX)) in extend; add a test extending to and past 180 total then reloading.

**Verdict: FAIL** (R3 blocker; R1, R2, R4, R5, R6, R7 pass)
