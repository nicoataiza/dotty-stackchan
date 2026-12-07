# Review: Anki voice review (hermes-mcp/anki, profile wiring, login script)

## Executed Results
- `ruff check .` -> All checks passed
- `pytest -q hermes-mcp/anki/tests --cov=...stackchan_anki --cov-report=term-missing` -> 133 passed, 0 skipped; every module 100% (761 stmts, 0 miss)
- `pytest -q tests/test_hermes_profile_install.py custom-providers/hermes_voice/tests/test_indicator.py` -> 127 passed
- `make check` -> 317 passed, combined coverage 90.12% (gate 56%); `hermes-mcp/*/tests` is picked up by the Makefile wildcard
- Own probes (scratch dir, loopback `anki.syncserver`, throwaway user, some run under `unshare -rn`): guard test, mid-download failure, regrade/skip/undo, card-text cleaning, login end to end through `deploy/pi/anki-login.sh` with a stub `uv`, bad-login output, 4 source mutations, Pi read-only gating check.

## 1. AnkiWeb collection can never be overwritten or damaged
PREMISE: No code path performs a full upload; full-sync request is download-only after local backup; unknown states refused; incremental sync carries reviews back.
EVIDENCE: syncer.py:41-45 (only `full_upload_or_download`, literal `upload=False`), :48-72 (`sync`), :20-21 state sets; session.py:_sync passes `backup_dir`.
TRACE: `sync_collection(auth, False)` (sync_media=False, so no media sync) -> `required` in {0,1}: done. {2,3}: backup (`create_backup force`), `close_for_full_sync`, download, `reopen`. Anything else (4, or an unknown int): `FullUploadRefused`, nothing sent. Grep over the package shows no use of `sync_media`, `sync_status`, `upgrade_to_v2_scheduler`, `set_v3_scheduler`, `_backend`, or any `upload=True`. The only other backend call is `RustBackend.sync_login` (login.py), which sends credentials and uploads nothing.
Executed: e2e `test_a_full_upload_request_is_refused_and_the_server_stays_empty` (Pi has cards, server empty: refused, a fresh probe collection reports NO_CHANGES) and the download-after-backup test both pass. Mutations all caught: `upload=False`->True (e2e fails), FULL_UPLOAD added to `_DONE` (e2e fails), backup removed (e2e fails). Enum values pinned to the installed lib (0..4 verified). Forced a failure after `close_for_full_sync`: the next call recovered and downloaded; no stuck-closed state.
VERDICT: PASS

## 2. Credentials
PREMISE: Password never stored/logged; only hkey (+endpoint) to profile .env atomically at 600; hkey never printed/logged/spoken/in tool results; errors sanitised; check shell wrapper.
EVIDENCE: login.py:33-95; deploy/pi/anki-login.sh; config.py (`hkey` `repr=False`).
TRACE: Ran the real wrapper (stub `uv` logging its argv) with piped credentials. argv = only `--env-file` and `--endpoint`; no username/password in argv. The password is read by `getpass` and never reaches env, disk or output (a grep of the scratch tree for it found nothing). A pre-existing 644 `.env` ended at 600; other lines kept; the stale hkey was replaced; `.env.tmp` was replaced atomically. Stdout and stderr contain no hkey. Wrong password gives "AnkiWeb rejected that username or password."; an unreachable server gives "Login failed (NetworkError)"; neither echoes backend text, and nothing is written to the .env. Log calls only emit the exception class name. No tool result contains the key. The wrapper has no `set -x`, no password variable, no temp file of its own.
VERDICT: PASS (see Notes 1, 2)

## 3. Voice review flow
PREMISE: Read front; check (aid only); grade with real scheduler; Jenny picks grade; regrade via undo with no double count; skip, stop summary, status; card text cleaned.
EVIDENCE: session.py start/check/grade/regrade_last/skip/status/stop; cardtext.py; compare.py; tools.py validation.
TRACE (executed on a real collection): start -> check -> grade again -> regrade easy -> regrade good leaves exactly one revlog row (ease 3), one `_results` entry; regrade after skip refused; grade before check refused; stop reports "Reviewed 1: 1 right, 0 missed. 3 left". Card text: cloze front "blank, hint country", back "The answers are France and Paris", style/script dropped, `[sound:]` removed, image/audio announced, image-only card gets a fallback sentence, type-in flagged and compared to the field, 900-char answer capped (about 400 plus "And so on.").
VERDICT: PASS

## 4. Concurrency
EVIDENCE: session.py `_serial` (threading.Lock, 30 s wait then `Busy`), store.py `CollectionLock` (non-blocking flock), tools.py `_make_lock`, server.py `to_thread`.
TRACE: second opener -> `CollectionBusy` -> spoken `Busy`; lock released on open failure and on close. Idle reaper takes the same mutex non-blocking.
VERDICT: PASS

## 5. Gating
TRACE: `stackchan_requires_env: [STACKCHAN_ANKI_HKEY]`; `OPTIONAL_SOUL` includes anki; tests cover off, on, idempotent rerun, removal, placeholders ("", "<...>", spaces, quotes). Read-only ssh to the Pi: no non-empty HKEY line in the profile .env, no "anki" in config.yaml, no "Anki review" in SOUL.md, no data dir. It is off.
VERDICT: PASS

## 6. Resources
TRACE: `anki` imported lazily; collection closed on stop, shutdown and 30 idle minutes (timer reaper plus check at call); flock released in `_close` finally. README memory figures are stated as measured; I did not re-measure.
VERDICT: PASS

## 7. Tests
- 100% line coverage of the new package: yes (one `# pragma: no cover` on the script-path sys.path line only). `make check` green. No skips ran: the `mcp` skipif tests and the anki importorskip were satisfied.
- Safety net: executed under `unshare -rn`. `sync_collection`, `full_upload_or_download` and `sync_login` against None, `https://sync.ankiweb.net/` and `http://127.0.0.1.evil.com/` all raise AssertionError. It would catch a call to ankiweb. (Notes 3.)
- e2e against a loopback `anki.syncserver`: 6 tests ran and passed. CI installs `anki` and adds the dir.
VERDICT: PASS

## 8. Docs
README "Known limits", standalone-pi.md and CHANGELOG state: no media sync, skip buries until tomorrow on every device, v1 scheduler not upgraded (must be upgraded in the Anki app), full download mid-session replaces the Pi copy with a backup kept, regrade only for the last answer. Public-repo hygiene grep (home paths, non-loopback IPs, MAC, owner name, hostnames, ankiweb.net) over the new files: clean.
VERDICT: PASS

## Dead code
None found.

## Loaded-skill criteria (cc-defensive-programming)
| Criterion | Status | Evidence |
|---|---|---|
| External input validated at entry | PASS | tools.py `_text`/`_ease`/dict check; ease whitelist; length caps; env values via `env_value`; hkey/endpoint charset check before writing .env |
| No empty catch / swallowed errors | PASS | every broad `except` converts to a spoken reason plus a class-name log; log-write failure is logged |
| Assertions for bugs only | PASS | no asserts in production code |
| Security-critical re-validation (credentials) | PASS | `_SAFE_VALUE` at write time, mode 600, tmp+replace |

## Notes (non-blocking)
1. If the owner reruns the login script while the Hermes server still holds the collection open (up to 30 idle minutes), the new key is already saved but the first sync reports "busy" and the script exits 1 before install and restart. Harmless and retryable.
2. `store_credentials` drops only `KEY=` lines; an `export STACKCHAN_ANKI_HKEY=...` line would survive. No fsync before `os.replace`.
3. The conftest guard wraps only sync_login, sync_collection and full_upload_or_download. `sync_status` and `sync_media` on RustBackend are not guarded (confirmed `sync_status` runs unblocked). Production never calls them, but a future call would not be caught. The loopback test is a prefix match, so `http://127.0.0.1:80@host/` would pass; test-only.
4. Local `decks.select` and bury modify synced config and card state on AnkiWeb (current deck, buried cards); documented for skip, not for current deck.
5. cardtext strips `a < b > c` to `a c` (generic tag regex); spoken length can reach about 411 chars with the suffix.
6. `new_endpoint` from the server is persisted to state.json and used for later syncs, as Anki's own clients do.

## Issues
None blocking.

**Verdict: PASS**
