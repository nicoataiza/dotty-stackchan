# stackchan-anki (Hermes MCP server)

Review your Anki flashcards by voice. A headless Anki client on the Pi syncs with AnkiWeb, and Jenny runs the review: she reads the front, listens, **judges your answer herself**, records the grade with Anki's real scheduler, and syncs the result back. AI-drafted (Claude Sonnet 5.5); human review pending.

## Tools

| Tool | What it does |
|---|---|
| `anki_decks()` | Decks with cards due, as a sentence |
| `anki_start(deck?)` | Starts (or resumes) a review. Syncs first when the last sync is over 5 minutes old. Returns the first front |
| `anki_check(user_answer)` | Reveals the back and returns a comparison aid (normalised texts, similarity, missing words, cloze answers, a hint). Jenny judges |
| `anki_grade(ease)` | `again`, `hard`, `good` or `easy`, recorded with the scheduler; returns the next front or "done". Refused before `anki_check` |
| `anki_regrade_last(ease)` | The owner disagrees: undoes the last answer with Anki's undo and records the new grade, so a review is never doubled |
| `anki_skip()` | Skips the card (Anki's own skip: buried until tomorrow) |
| `anki_sync()` | Syncs with AnkiWeb **now** ("sync my flashcards"): "Synced. 42 due in <study deck>." or why it did not work. Works mid-review. See "The Sync button" |
| `anki_status()` | Reviewed, right, missed and left |
| `anki_stop()` | Syncs and reports "Reviewed N: X right, Y missed. M left" |
| `anki_select_deck(name)` | Sets the **study deck**: the one `anki_start()` uses when no deck is named ("study my X deck from now on"). Fuzzy leaf-name matching; says what it picked or asks which one |

Each returns `{"ok", "say", ...}`; `say` is a plain sentence to speak. Bad arguments, a busy collection and crashes all come back as `ok: false` with a sentence, never an exception. The grading rules Jenny follows are in `hermes-profile/soul/anki.md` (wrong or no answer = again, partly right or needed a hint = hard, right = good, right and instant and exact = easy; default good).

## Choosing the study deck (phone, robot, voice)

`anki_start()` with no deck uses the **study deck** if one is set and still exists, otherwise the deck with the most cards due. The pick lives in `deploy/pi/data/state/anki-study.json` (`STACKCHAN_ANKI_STUDY_FILE`, written by `stackchan_apps.anki_study`: flock on a sibling `.lock`, atomic replace, same rules as the focus timer), together with a **snapshot** of the decks (names and due counts, `updated_at`) that lets the dashboard and the robot show a list without opening the collection.

* The server writes the snapshot whenever the collection is open: after a sync, at `anki_decks`, `anki_start` and `anki_stop`, and every ~30 minutes (first after 45 s) by a refresher thread. The refresher does an incremental sync plus snapshot only when no review is active, never waits for the lock (a busy collection just skips the round), and closes the collection afterwards. Never an upload.
* Three places set the pick: the dashboard (Apps > Flashcards), the robot (Settings > Flashcards, firmware `jenny-anki-run1`) and voice (`anki_select_deck`). `select` only accepts a name present in the snapshot, spelled exactly.
* Deck names are the owner's data: they appear only in that state file, the dashboard and the robot's screen, never in logs or the repo. At most 120 decks of 160 bytes each are carried.

## The Sync button (dashboard, robot, voice)

Three ways to say "sync now", one sync path (`Reviewer._sync` -> `syncer.sync`, so incremental only and download-only for a full sync, exactly as before):

* **Voice**: `anki_sync()` (a "Let me check." filler plays first, because it is a few seconds of network). It syncs in this process, which owns the collection, and says the result: "Synced. 42 due in Garden then Herbs." (the study deck's count, else the total over the top-level decks) or the reason. It also works in the middle of a review (the owner asked, and `grade` already syncs between cards); a full download then ends the review's place and the answer says "say start to carry on".
* **Dashboard** (Apps > Flashcards > Sync now) and **robot** (Settings > Flashcards > Sync with AnkiWeb, `POST /xiaozhi/apps/anki-sync`): neither can open the collection (this server holds it), so they leave a **request** in the shared state file (`sync_requested_at`, `sync_requested_by` = `phone` or `robot`). The server's refresher thread stats that file every 2 seconds (one syscall; the file is read only when it changed or a request is waiting), runs the sync through the same path and writes the **result**: `last_sync_at`, `last_sync_result` (`ok`, `network`, `auth`, `refused` = AnkiWeb wanted a full upload and was refused, `failed`, `busy` = the collection is open in another program) and `last_sync_by`. A request is pending until `sync_served_at` equals its `sync_requested_at`. Every sync, whatever started it (a review, the 30-minute refresh), writes the result block, so "Synced 4 min ago" is always true.
* **Debounce and coalescing**: no two real sync attempts within 30 seconds (`SYNC_MIN_GAP_S`), whoever asks and whatever the outcome (a failure is not retried at once either): a request inside the window is answered with the sync that just happened. A second press while one is pending is the same request (the state file ignores it), so two devices and a double tap make one sync.
* **During a review** a dashboard or robot request is not run: a stray press must not change a review under a child (a full download would end her place). The request is held (`sync_wait: "review"`, shown as "Waiting: a review is running") and answered by the review's own next sync (every 5 minutes or 10 graded cards, or its end) or, when no card was reviewed, by the next poll after `anki_stop`. A request nobody answers for 90 seconds (the server is down) shows as stalled.
* A request never waits on a busy tool call: the poll takes the same mutex without blocking and asks again 2 seconds later. A collection open in another program (the Anki app, the login script) is reported as `busy`, never waited for.

## Safety: what can reach AnkiWeb

* **Never a full upload.** `syncer.py` is the only place that talks to the sync server. A normal incremental sync is allowed (that is how reviews get back). When AnkiWeb asks for a full sync, the only direction ever used is **download** (AnkiWeb overwrites the Pi's copy, after a backup in `backups/`). `FULL_UPLOAD`, and any value the code does not know, is refused with a spoken explanation; nothing is sent. The package has exactly one `full_upload_or_download` call and it passes the literal `upload=False`; a test reads the source to enforce that, and an end-to-end test shows a refused upload leaves a local throwaway server empty.
* **Credentials.** The password is never stored. `deploy/pi/anki-login.sh` prompts (password hidden), the anki library returns a sync key (hkey), and only the key (plus an endpoint, only for a test server) is written to the Hermes profile `.env`, mode 600. The key is never printed or logged (`Config.__repr__` hides it; sync errors are reduced to a class name).
* **One collection, one opener.** Every tool call runs behind one process-wide lock, and an exclusive `flock` guards the collection while it is open, so a second process (the login script during a review) is refused instead of corrupting it.
* **Feature gate.** `hermes-profile/mcp/anki.yaml` lists `STACKCHAN_ANKI_HKEY` as required, so `install.sh` offers the server and its SOUL block only while the key is present.

## Where things live (on the Pi)

`~/.local/share/stackchan-anki/` (mode 700, outside the repo; `STACKCHAN_ANKI_DIR` overrides): `collection.anki2` (+ media folder, unused), `state.json` (last sync time, learned sync endpoint), `session-log.jsonl` (one line per grade: time, card id, grade, comparison hint and similarity; **no card text**), `backups/`, `collection.lock`.

## Syncing

Before first use, at `anki_start` when the last sync is over 5 minutes old, every 10 graded cards or 5 minutes in a session (done just before a grade is recorded, so it never costs a regrade), and at `anki_stop`. A failed sync (offline, bad key) is said once; the review carries on and retries after 2 minutes. On request: the Sync button, see above. Reviewing on a phone at the same time is Anki's normal incremental merge. The collection is closed (after a sync) after 30 idle minutes.

## Card text

HTML, styles and markers are stripped; a cloze on the front reads as "blank" (with its hint), on the back as "The answer is ..."; images and audio are announced ("This card has an image.") rather than read; spoken text is cut at 400 characters on a sentence or word; type-in-the-answer cards are flagged and compared with the field they ask for.

## Memory

The `anki` wheel is about 10 MB on aarch64 (abi3; the server is pinned to Python 3.13, and 3.12 and 3.14 also work). Measured on the Pi 5 (resident set of the Python process, the `uv run` wrapper adds about 41 MB for every MCP server): 63 MB idle (the `mcp` library alone, `anki` is imported only on the first tool call that opens the collection), 95 MB with the library loaded and a collection open, about 115 MB after a short review with a sync. The collection is closed after `anki_stop` or 30 idle minutes; the library stays loaded until Hermes restarts the server.

## Known limits

* A collection still on the old v1 scheduler must be upgraded once in the Anki app (a local upgrade would force a full upload, which this client refuses).
* `anki_skip` buries the card on every device until tomorrow, like Anki's own skip.
* A regrade is only possible for the last answer, and not after a sync, skip or stop (including a spoken "sync my flashcards" between the grade and the regrade).
* Full download mid-session (rare: only when AnkiWeb demands it) replaces the Pi's copy; reviews not yet synced are kept in `backups/`.
* Media (images, audio) is not synced.

## Tests

`pytest hermes-mcp/anki/tests` (needs the `anki` package). They build real local collections, run a throwaway `python -m anki.syncserver` on loopback with a made-up user, and never contact AnkiWeb.
