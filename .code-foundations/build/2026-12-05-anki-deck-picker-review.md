# Review: Anki deck picker (dashboard card, robot Settings page, voice, shared state)

Reviewer stance: independent, execution-grounded. Skill loaded: code-foundations:cc-defensive-programming.

## Executed Results
- `ruff check .` -> All checks passed.
- Named pytest set -> 567 passed, 1 skipped (the skip is NOUS_GIRL_CHECKOUT-gated; I ran the 4-patch apply myself, below).
- `make check` -> exit 0, 317 passed, total coverage 90.5% (gate 56%). Per-file coverage lines from that run, all 100%: `bridge/pi_apps.py`, `anki_study.py`, `deckmatch.py`, `studylink.py`, `session.py`, `tools.py`, `config.py`, `server.py`. `custom-providers/xiaozhi-patches/robot_apps.py` is outside the coverage source, so I measured it separately: 244 stmts, 0 missed, 100%.
- C++ host tests, g++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined: test_hg_anki 3619 checks 0 failed; test_hg_timer 227/0; test_hg_timer_menu 78/0.
- My own mutation fuzz of `ParseDeckList` / `DecodeName` / `ShortOf` / `BuildCommandRequest` (400k iterations, ASan+UBSan, scratch file only): clean, 87,646 mutated replies parsed OK, title/hint bounds never exceeded. `kFold` table is exactly 64 chars.
- Patch application: scratch copy of pristine v3.6.7-dj7, patches in build.sh order (wake-word, overlay, menu, anki-deck-menu): all four apply with no rejects.
- Built images: `sha256sum SHA256SUMS` = 849253bc...3165b2 (matches); `sha256sum -c` all 5 files OK. The tree produced by my 4-patch apply is byte-identical (`cmp`) to `~/stackchan-fw-build/work-anki1/fw` for hg_anki_logic.h, hg_settings.cc, hg_timer_overlay.cc/.h, hg_timer_logic.h, hg_timer_menu_logic.h; patch mtime (05:07) precedes xiaozhi.bin (05:12). The patch in the repo is the one built.

## Requirement Fulfillment

### R1 Shared state
PREMISE: `anki-study.json` holds selected deck + who/when + snapshot (names, due, updated_at); flock + atomic replace; uid 1000 mode 0600 when written by root; lock opened with no symlink-following.
EVIDENCE: hermes-mcp/apps/stackchan_apps/anki_study.py `_coerce` (fields), `_locked` (O_NOFOLLOW|O_CREAT lock open, bounded LOCK_NB flock loop), `_save` (mkstemp in same dir, fchown/fchmod via `_hand_to_dir_owner` before replace, fsync, os.replace), `peek` (O_NOFOLLOW, regular-file check, 64 KB cap).
TRACE: root xiaozhi `select()` -> `_locked` -> peek -> change -> `_save` -> tmp fchown to dir owner, 0600 -> replace. Live Pi: `anki-study.json` and `.lock` are 1000:1000 mode 600; file has rev 4, 45 decks, updated_at set.
VERDICT: PASS (test_anki_study.py 27 tests, 100% coverage).

### R2 Anki MCP
PREMISE: snapshot refreshed after sync/start/stop/periodically; periodic refresh respects collection lock, never during active review, closes collection, never uploads; full-sync guard and conftest no-network guard intact; `anki_start()` uses selected deck when it exists; `anki_select_deck` fuzzy leaf match; SOUL block updated.
EVIDENCE: session.py `sync_now`/`start`/`stop`/`decks`/`select_deck` call `_publish`; `refresh_snapshot` (non-blocking mutex, `if self.active: return False`, `except Busy`, `finally: _close(); _touch()`); tools.py `start_refresher` (45 s then 30 min, daemon thread, exceptions logged); deckmatch.py `find_deck` (6 tiers); soul/anki.md paragraph. `git diff` shows syncer.py and hermes-mcp/anki/tests/conftest.py unchanged; `full_upload_or_download(... upload=False)` still the only call.
TRACE: refresh with active review -> returns False, collection untouched. Collection locked by another program -> `_open` raises Busy -> caught, nothing written, `_close` is a no-op. Normal path -> optional `_try_sync` (syncer.sync, which refuses FULL_UPLOAD) -> `_publish` -> `_close`.
VERDICT: PASS. Note: `_try_sync` in the refresh can send pending incremental review results (normal sync); that is existing behaviour and is not a collection upload.

### R3 Dashboard Flashcards card
PREMISE: shows selected deck, due count, snapshot age; searchable/collapsible tree with due counts; tap to select, Clear; auth + CSRF on writes; mobile friendly; deck names escaped, no XSS.
EVIDENCE: bridge/pi_apps.py `deck_tree`, routes; bridge/templates/pi/flashcards.html; dashboard_pi.html script/CSS.
TRACE (XSS): I rendered the card with hostile names (`<script>`, `"><img onerror`, quote/apostrophe mixes, an attribute-breaking name, backslashes, emoji/CJK, `{{7*7}}`, `&lt;b&gt;`, `<svg/onload>::<u>z`) selected and unselected: no unescaped payload in the HTML, `hx-vals` always parses as JSON, no template evaluation. Names only pass through autoescape and `|tojson`. Auth 401 and CSRF refusal are covered by tests (test_the_card_and_its_actions_need_the_login, test_every_action_needs_the_csrf_token...). Live Pi: unauthenticated GET of the card -> 401.
TRACE (age): see Issue 1. The age shown on an open page is wrong after a no-change refresh.
VERDICT: PARTIAL (age display defect only; everything else PASS).

### R4 Robot routes
PREMISE: GET /xiaozhi/apps/anki-decks and POST /xiaozhi/apps/anki-deck: per-device Bearer key (constant time) on both, browser headers rejected, rate limits, bounded body/reply, selection must exist in snapshot, ownership handover, no key in logs/responses; focus-timer routes still work.
EVIDENCE: robot_apps.py `authenticate` (shared; `hmac.compare_digest`, Origin/Sec-Fetch-Site -> 403, failure limiter -> 429), `AnkiDeckApi._gate` (503 if disabled, auth first, then per-device read/write limiter), `handle_select` (content_length and `read(513)` caps, strict `{"deck": str|null}`), `_write` (`adopt_dir_owner=True`, StudyError -> 400/409), `select()` requires snapshot membership; http_server.py routes registered.
TRACE: bad key -> 401 and logs only `device=` (no key); Origin header -> 403; 600 B body -> 413; unknown deck -> 409; focus-timer tests (test_robot_apps_write, test_focus_timer_endpoint) all pass after the `authenticate` refactor. Live Pi: GET and POST without a key -> 401 each; focus-timer poll -> 200; deployed robot_apps.py hash equals the repo's.
VERDICT: PASS.

### R5 Firmware patch
PREMISE: crash-safe C++ on a 7168 B task; list fetched only while page open via lwIP `Exchange()`; bounded buffer/parser; callbacks only enqueue/read; LVGL timer/objects cleaned; late fetch after close handled; 30 s settle kept; non-Latin names safe; 4 patches apply; images match.
EVIDENCE and TRACE:
- Network path: DeckSend runs only in the overlay `Task` through `Exchange(max_reply)`; no HttpClient; settings callbacks call only `RequestDecks` / `DeckSnapshot` (test_the_tap_callbacks_never_touch_the_network passes). Boot settle loop (`kBootSettleMs`, BootSettled) untouched; `RequestDecks` also refuses until `g_ready`.
- Parser: `ScanString` caps at kMaxRawName, `JsonBodyOk` validates escapes (the `e=='\0'` strchr case is guarded), no recursion, nested values refused, kMaxDecks 120, body <= kMaxReply 24576. ASan/UBSan host tests and my fuzz are clean. `DecodeName` reads `p[1]` only after `JsonBodyOk` proved a following byte; lone surrogates become U+FFFD; `AsciiOnly` never reads past the end on truncated multibyte input; `MakeShortName` loop terminates and substr is in range.
- Page lifetime: ShowPage/CloseAsync call `lv_obj_delete(g_body)` first (fires the DELETE handler: `lv_timer_delete`, `SetDeckPageOpen(false)`, `delete dp`) and `g_cbs.clear()` after, so the Trampoline never sees a freed closure. The click handler walks up from the tap target; a tap on the container itself walks to a null parent and returns (no deref). Row index lives in user_data and indexes the same `dp->list` snapshot that built the rows (rebuilt together on the LVGL thread).
- Fetch finishing after the page closed: `g_decks` assignment and `g_deck_open` check are both under `g_mu`, same as the reset in `SetDeckPageOpen(false)`, so a late reply is dropped; no LVGL object is touched from the task.
- LVGL calls: `BuildDeckRows` and the page timer run in the LVGL timer (display lock held by the timer handler); the overlay task makes no LVGL calls for this feature.
- Images/patch identity and 4-patch apply: verified above.
VERDICT: PASS for crash safety by static trace plus sanitizer-clean host tests. No device-crash defect demonstrated. Residual unverifiable items are listed under Notes (stack high water, realloc).

### R6 Tests and checks
PREMISE: new Python 100% coverage; C++ host tests green under ASan/UBSan; `make check` green.
EVIDENCE: results above; all new Python modules and robot_apps.py are 100%.
VERDICT: PASS.

### R7 Pi state (read-only)
- Dashboard container `stackchan-dashboard` Up, healthy; `xiaozhi-esp32-server` Up, healthy.
- State file and lock: 1000:1000, 600 (also focus-timer files).
- Hermes gateway: the unit is `hermes-gateway-stackchan.service` (a system service, not a user unit); it is loaded active running, and the anki, apps, robot and voice MCP servers are running under it. (`systemctl is-active hermes-gateway` says inactive only because that is the wrong unit name.)
- install.sh trailing FAIL: install.sh ends by looping `python3 verify.py` for 150 s and printing its output; verify.py prints FAIL when `ok` is false. I ran `verify.py` on the Pi (read-only GETs; the token is not printed): hermes_health 200, voice_ota_get 200, container_health healthy, admin_auth 401/401/200 all pass. The one failing check is `mem["peak_swap_mb"] == 0`: swap in use is 25 MB (of 2 GB) while RAM used is 1.78 GB of 4 GB. So the FAIL is the strict "no swap used at all" rule in verify.py (a DW-2.6 memory check), not a service failure. It predates this change (verify.py and install.sh are unmodified in the diff) and is not caused by the picker. Real but benign: a few MB of swap residue. Side facts: thermal shows temp 73.6C and `throttled=0xe0000` (historic throttle/cap events since boot, nothing active). Not a defect of this work; the owner may want to relax the swap rule or run `swapoff -a && swapon -a`.
VERDICT: PASS.

## Public-repo hygiene
- Real deck names: compared inside a script against the snapshot on the Pi (45 decks). Whole deck-name matches in changed/new files and tests: 0. Leaf-word coincidences: 6 distinct leaf words match as whole words, but they are generic C++/programming vocabulary (for example keywords and common nouns in code and prose), not deck-specific text. One of them is the word in the "C plus plus ... deck" example phrase used in deckmatch.py, soul/anki.md, anki_study.py, test_anki_picker.py and tools.py (the same example phrase that is in this task's requirements); the full invented paths in the tests do not equal any real deck. I judge this not a leak, but the owner should confirm that example phrase is acceptable.
- No `/home/<user>` paths, real IPs, MACs, or emails: the patch test checks this and I saw only 192.0.2.x and aa:bb:cc:dd:ee:ff placeholders. `hermes-profile/mcp/anki.yaml` uses `${userHome}`.

## Test-DW Coverage
- [x] every requirement is covered by tests that ran (see counts above); R7 by observed behaviour.
- [x] Coverage level (100% new Python, host-tested C++): no gap found.

## Dead Code
None found in the changed Python. No unreachable code after returns.

## Correctness Dimensions (defensive programming)
| Dimension | Status | Evidence |
|-----------|--------|----------|
| Concurrency | PASS | flock + atomic replace; refresh uses non-blocking mutex; C++ shared state under `g_mu`, LVGL only on LVGL thread |
| Error Handling | PASS | StudyError mapped to 400/409/503; publish is best-effort; refresh swallows and logs class only; Exchange partial replies unused |
| Resources | PASS | collection closed after refresh; lock handles closed; LVGL timer deleted on page delete; temp file unlinked on failure |
| Boundaries | PASS | names 160 B, 120 decks, due 0..1e6, 64 KB file, 512 B POST, 24 KB reply, parser fuzzed |
| Security | PASS | external input (shared file, HTTP bodies, device reply) re-validated at each entry; constant-time key compare; XSS probe clean |

## Loaded-Skill Criteria (cc-defensive-programming)
| Criterion | Status | Evidence |
|-----------|--------|----------|
| No executable code in assertions | PASS | no asserts added |
| No empty catch | PASS | every `except` logs or converts to StudyError; `_publish` logs the exception class |
| External input validated at entry | PASS | state file read via `_coerce`; robot POST strict-parsed; firmware validates the Pi reply and the outgoing raw name |
| Barricade/defence in depth on security paths | PASS | `select` re-checks name validity and snapshot membership even after the route did |
| Assertions only for bugs | N/A | none used |

## Notes (non-blocking)
1. Firmware reply bound: `robot_view` docstring says the reply stays under about 24 KB. That holds for ordinary names (120 x ~181 B = ~22 KB) but not in the worst case: names made of quotes or backslashes escape to 2 bytes each, so 120 maximal names are about 41 KB. The firmware (kMaxReply 24576) then refuses the whole list with "Odd reply from the Pi". It fails closed, no crash. Low confidence this ever happens.
2. Firmware: `raw.reserve(kMaxReply+1024)` then `Exchange` appends in 512 B chunks while `size() <= max_reply`, so an oversize reply can make the string grow once past its reserve (bounded, about 2x, then discarded). The "never grown" comment is slightly inaccurate. `SPIRAM_MALLOC_ALWAYSINTERNAL=1024` makes the 25 KB block PSRAM as claimed.
3. Firmware stack: the new path adds locals (`dc`, `list`, `again`, DeckSend strings) to a 7168 B task. By inspection it is comparable to the timer's Send path, and the high-water mark is logged, but no number could be measured here (robot not touched). Check `flashcards load: ... stack high water` after flashing, as the doc says.
4. Firmware: `g_deck_result` is not cleared by `SetDeckPageOpen(true)`; a late "Done"/error from a closed page can show briefly until the open's own load clears it. Cosmetic. Each page open also adds one small closure to `g_cbs` until the next ShowPage (same existing pattern).
5. Dashboard: if a hand-edited state file has decks but `decks_updated_at` = 0, `ago(None)` raises in the template (500). Not reachable through the writers. Unlisted edge.
6. `handle_select` uses `request.content.read(513)` (copied from the focus-timer route); a body split across TCP segments could read short and answer 400. The robot sends headers and body in one `send()`.

## Issues (FAIL)
1. Dashboard snapshot age goes wrong on an open page (severity low-medium, no crash or data exposure).
   - File: bridge/pi_apps.py `flashcards_panel` (204 when `rev` unchanged); bridge/templates/pi/flashcards.html (`data-age-s`); dashboard_pi.html (age ticker).
   - Demonstrated by: temporary test (deleted after the run): `update_decks(DECKS)`, clock +3 h, `update_decks(DECKS)` again (the 30-minute refresh finding the same decks) -> `rev` unchanged, `view.age_s` = 0, `GET /ui/pi/apps/flashcards?rev=<rev>` -> 204. An open card is never re-rendered, so its client ticker keeps counting up from the old render ("3 h ago", and any server-rendered "That is old" note stays) while the real snapshot is fresh. Requirement 3 says the card shows the snapshot age.
   - Fix: let the poll re-render when the age bucket changes (for example include `decks_updated_at` in the poll token, or return a small fragment/OOB swap for the age line), or have the ticker re-sync from a polled value.

No device-crash risk and no personal-data leakage were found. Issues are ordered by severity; the only blocker is Issue 1.

**Verdict: FAIL** (one demonstrated defect, Issue 1: snapshot age misreported on a long-open Flashcards card). All other requirements PASS; the firmware patch has no demonstrated crash defect.
