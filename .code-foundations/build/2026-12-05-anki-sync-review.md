# Review: flashcard Sync (dashboard, robot, voice)

## Executed results
- `ruff check .` -> All checks passed.
- Suite pytest (the listed files) -> 492 passed, 4 skipped.
- `NOUS_GIRL_CHECKOUT=.../firmware-src/v3.6.7-dj7 pytest tests/test_anki_sync_menu_patch.py` -> 3 failed. This is an environment error, not a code error: build.sh wants the repo root (it appends `firmware-src/v3.6.7-dj7` itself). With `NOUS_GIRL_CHECKOUT=~/nous-girl-stackchan`: 16 passed. That covers the patch chain with and without `--diag` (perf-tune is in the default order) and the g++ -Wall -Wextra -Werror ASan/UBSan host test.
- `make check` -> exit 0 (317 passed in the final stage).
- Coverage of new code: session.py, syncer.py, tools.py, anki_study.py and stackchan_apps/tools.py are all 100%. The new robot_apps.py lines are not in the missed list.
- Probe tests I wrote to demonstrate defects were deleted afterwards. No repo file was left modified by me.
- Privacy scan of the changed and untracked files: 0 deck names from the Pi state file that are not already in HEAD. The only IP/MAC hits are placeholders (192.168.1.5, 192.168.4.1, aa:bb.., 11:22..). No `/home/<user>` paths.

## 1. AnkiWeb safety -- PASS for uploads, with one request-rate defect (Issue 1)
PREMISE: no path can perform a full upload; the syncer guard is intact.
EVIDENCE: syncer.py:48-51 (the only `full_upload_or_download`, literal `upload=False`), :60 `sync_collection(auth, False)`, :70-73 FULL_UPLOAD and unknown values -> FullUploadRefused. The AST tests in test_anki_syncer.py:126-143 pass. The conftest.py never_reach_ankiweb guard is unchanged (git shows no diff) and wraps sync_login, sync_collection and full_upload_or_download.
TRACE: a repo-wide grep for sync_collection, full_download and syncer.sync finds the calls only in syncer.py and session.py:217 (`_do_sync`). Every caller reaches it through `_sync()`: the review's own syncs (session.py:167, :232), `sync_now` (:241), the voice tool `sync_flashcards` (:260) and the poll's `serve_sync_request` (:308). The dashboard POST and the xiaozhi route only call `AnkiStudy.request_sync`, which writes the file. The `_failed()` change only builds the exception; the arguments sent are unchanged.
VERDICT: PASS (no upload path, guard intact).

## 2. Request path -- FAIL (Issues 1 and 2)
PREMISE: debounce (30 s), coalescing, hold during a review, no loop or loss, no double open, thread-safety.
EVIDENCE and TRACE:
- Writers: `request_sync` / `hold_sync` / `serve_sync` / `record_sync` all go through `_transact`, which takes a lock, then does an atomic save. Duplicate requests coalesce (`sync_state` in pending/waiting returns False). Tested.
- The collection is opened only under `_mutex`. `serve_sync_request` uses a non-blocking acquire and `_close()` in `finally`. `_open` goes through CollectionLock (flock), so a second process gets Busy, recorded as "busy". No double open found.
- FAIL, demonstrated (Issue 2): the sync-attempt memo `self._last_attempt` (session.py:109, :197) is the same attribute as the grading memo `self._last_attempt: dict` (:125, :488, :509). After any `check` followed by `grade`, `_last_attempt` is a non-empty dict. Probe: start("Chess"), check("x"), grade("good"), then `serve_sync_request()` with a pending request -> `KeyError: 0` at session.py:208 (`at[0]`). The poll catches it, sets `waiting = True` and retries every 2 s with a warning, forever, until the review ends. `hold_sync` is never reached, so the dashboard shows pending then "stalled" instead of "waiting", and the request is not served. The same probe via the voice tool `sync_flashcards()` raised `KeyError: 0`, so "sync my flashcards" fails in the middle of a graded review, which is the main case the SOUL text advertises. Conversely `_reset_session` (:125) overwrites the sync memo with `{}`, so after a download or a reset the 30 s debounce is silently lost. A sync between a grade and a regrade would hand a tuple to `**` in `_record` (:509); I did not run that case.
- FAIL, demonstrated (Issue 1): see below.
VERDICT: FAIL.

## 3. Robot route -- PASS
EVIDENCE: robot_apps.py:`AnkiDeckApi._gate` (503 when not enabled, `authenticate()` with hmac.compare_digest at robot_apps.py:182, a failure limiter, and a per-device `syncs` limiter of 6 per minute), `handle_sync` (MAX_SYNC_BODY=16 checked on content_length and on a bounded read, 413/400), and http_server.py `_dotty_anki_sync` (same device check as the timer; browser-header rejection is in `authenticate`). The log line carries only the device id; the test asserts the key is not in the log (test_robot_apps_anki_sync.py:189). `robot_view` counts the new scalars in its size budget before trimming decks to 24000 bytes (tested, len < 24 KB).
VERDICT: PASS.

## 4. Firmware patch -- PASS (no crash defect found; two notes)
EVIDENCE: anki-sync.patch.
- The tap (hg_settings.cc Sync button) calls only `hg_timer::RequestDecks`, which takes `g_mu`, calls `Submit` and notifies the task.
- All network I/O is in the overlay task via `DeckSend` (existing lwIP exchange path). `FollowSync` reuses it; there is no HttpClient anywhere in the patch.
- `SyncWatch` is bounded: at most 8 polls, 3 s apart, with a hard 45 s deadline, and it only polls while idle and while the page is open (`Stop()` when `g_deck_open` is false).
- LVGL is touched only in the existing 500 ms lv_timer (`FollowText(p->sync...)`), which runs under the display lock, and in the page build. The page deletion handler tears the timer down as before. The shared state is `std::shared_ptr` under `g_mu`, so there is no use-after-free when the page closes mid-sync.
- Parsing: `ScanString` is capped at 64 bytes, `ReadNumber` is clamped, and unknown keys are skipped. The host test is clean under ASan/UBSan. Applies to pristine dj7 in build order with and without `--diag`.
VERDICT: PASS.

## 5. Dashboard -- PASS
EVIDENCE: bridge/pi_apps.py `flashcards_sync` is behind the router's `_verify_dashboard_auth` dependency, and `_flash_run` goes through the CSRF check (test_dashboard_pi_flashcards.py:55-66: 401/403 anonymous, 403 with a missing or forged token). The status text comes from fixed tables (SYNC_ERRORS and SYNC_WAITING) and is rendered with Jinja autoescape. The poll interval is 1 s only while `sync_state == 'pending'`. `pending` turns into `stalled` after SYNC_STALL_S=90 s, and the interval goes back to 5 s, so the polling is bounded.
VERDICT: PASS.

## 6. Voice -- PASS
`anki_sync` is registered in server.py and TOOLS, and `call()` routes it. The reply is one short sentence, e.g. "Synced. N due in <deck>.", with no secrets (errors use the fixed SyncRefused texts). The hermes_voice test shows the filler "Let me check" fires once for anki_sync and no other anki tool is in DEFAULT_FILLER_TOOLS. Note that Issue 2 breaks this tool during a graded review.

## 7. test_indicator change -- PASS
The only change waits (`wait_for(len(rec.leds) >= 1)`) for the background LED thread before sampling. The assertions on `chip.exists()` and the LED count are untouched. The test passes.

## 8. Tests -- PASS with a gap
Coverage is 100% for the new Python code and the host tests pass under sanitizers, but no test combines `check` + `grade` with a sync request or the voice tool, which is how Issue 2 slipped past 100% line coverage.

## Issues, by severity
1. AnkiWeb request rate (no data risk; no upload). Unexpected (non-SyncRefused) exceptions leave the request pending, with no attempt recorded, so the 30 s debounce does not apply.
   - File: session.py:187-194 (`_sync` only records SyncRefused), :308-314, tools.py loop (`waiting = True` on any exception).
   - Demonstrated: a probe with `syncer.sync` faked to raise RuntimeError and 5 polls produced 5 real sync calls (CALLS 5, state still pending). In production this is one real sync call per 2 s poll, for as long as the failure lasts, e.g. when `write_state` raises after a successful sync. It is also not "never looping".
   - Fix: in `_sync`, record any exception as a "failed" attempt (try/except Exception around `_do_sync`, `_note_attempt`, re-raise), or have the poll back off.
2. `_last_attempt` name collision (session.py:109/197/205 vs :125/488/509).
   - Demonstrated: `KeyError: 0` from `serve_sync_request` and from `sync_flashcards` after check + grade.
   - Impact: a request during a review is never held (the poll raises every 2 s and logs), and the voice sync fails. The debounce is also wiped by `_reset_session`.
   - Fix: rename the sync memo (e.g. `_last_sync_attempt`), keep it out of `_reset_session`, and add a test with check + grade + sync request and voice sync.
3. Device crash: none found.
4. Notes (non-blocking): (a) `g_sync_text` is not cleared on page open, so a `FollowSync` that finishes after the page closed can leave one stale line on the next open until the first load reply. (b) The dispatch's `NOUS_GIRL_CHECKOUT` points one level too deep; use the repo root. (c) The websocket_server.py and piper diffs were ignored as out of scope.

**Verdict: FAIL** (Issues 1 and 2).
