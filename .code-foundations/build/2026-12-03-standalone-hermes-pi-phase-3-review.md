# Review: Phase 3 - stackchan-voice MCP tools

## Executed Results (Step 0)
- ruff check . -> All checks passed
- pytest tests/ custom-providers/pi_voice/tests/ hermes-mcp/voice/tests -> 1095 passed (voice tests: 70 passed, 0 skipped, mcp installed locally)
- pytest dotty-behaviour/tests/ (cov-fail-under=56) -> 317 passed, total coverage 82.99%
- Coverage: tools.py 99% (miss 520-521: bad-JSON branch of take_photo vision parse), server.py 94% (22 script sys.path shim, 79-81 main() run path), selftest.py 98% (87, 126). Every routine has a test.
- Pi: `hermes -p stackchan mcp test voice` -> Connected, 7 tools discovered (remember, remember_person, recall_person, memory_lookup, think_hard, play_song, take_photo). (`mcp test stackchan-voice` reports "not found in config; available: voice", as the prompt predicted: config key is `voice`.)
- Pi: `python3 stackchan_voice/server.py --selftest` -> 9 steps ok, "selftest passed", rc=0 (repo copy on Pi byte-identical to local tools.py, md5 match). `uv` is not on the non-interactive ssh PATH; Hermes finds it via ~/.hermes/tools, so not a defect.
- Pi: `import stackchan_voice.tools` -> "mcp" not in sys.modules.

## Requirement Fulfillment
### DW-3.1
PREMISE: `hermes -p stackchan mcp test stackchan-voice` lists all 7 tools with the schemas (remember(fact), remember_person(name,fact), recall_person(name), memory_lookup(query), think_hard(question), play_song(name), take_photo(); return {"ok","say","data"}; `call(tool,args,timeout_s=8.0)`)
EVIDENCE: server.py:36-76 (7 @mcp.tool defs, names/params match dotty-pi-ext/src/tools/*.ts); tools.py:547 `call(tool, args, timeout_s=8.0)`; tools.py `_ok/_fail`
TRACE: Pi hermes mcp test voice -> 7 tools; tests/test_server.py:35 asserts names, property sets, required lists, string types; :46 asserts payload keys == {ok,say,data} for all 7.
VERDICT: PASS (the per-tool JSON schemas were verified by the local unit test against the identical code; the Pi command prints names only)

### DW-3.2
PREMISE: a fact stored with `remember` in one session is returned by `memory_lookup` in a new session (on the Pi)
EVIDENCE: tools.py:_MemoryFile.add/read, _memory_lookup; tests/test_tools.py:178
TRACE: On the Pi, two separate python processes sharing a temp STACKCHAN_MEMORY_DIR: process 1 remember("The cat is called Biscuit") -> stored; process 2 memory_lookup("cat name") -> ok, snippet returned. Default dir is the profile's memories/ (same as Hermes). I did not write to the Pi's real memory files.
VERDICT: PASS

### DW-3.3
PREMISE: unit tests cover every tool against fake admin/memory backends incl. not-found, timeout, 401, oversized-fact, question-fact, rate-limit
EVIDENCE: tests/test_tools.py:46-460 (e.g. :61 empty, :68 501 vs 500, :74 question, :143 unknown person, :231 think timeout, :238 provider 401, :282 unknown song, :300 admin 401, :314 admin timeout, :341 photo rate limit); FakeBackend in selftest.py
TRACE: all ran green in Step 0.
VERDICT: PASS

### DW-3.4
PREMISE: `--selftest` passes offline on the Pi
EVIDENCE: server.py:79-83, selftest.py:129-155; tests/test_server.py:79-88
TRACE: Pi run: 9 tool steps against loopback fake, rc=0.
VERDICT: PASS

### DW-3.5
PREMISE: tools imports with no `mcp` installed (test asserts it)
EVIDENCE: tools.py imports only stdlib + requests; tests/test_tools.py:471 (blocks mcp via meta_path finder, `python -I`, asserts not in sys.modules)
TRACE: test passes; Pi import confirms.
VERDICT: PASS

**All requirements met:** YES

## Edge cases
- Empty / 501-char / question fact: `_clean_fact` (tools.py:~150) -> empty_fact, too_long (500 accepted, 501 refused), question_fact; tested.
- Unknown person / song: friendly "I don't remember anything about X yet." / "I don't know a song called X. I have ..."; tested.
- think_hard timeout -> "I'm slow today" error=timeout; tested (:231).
- Admin unreachable / 401 / unconfigured -> friendly ToolError; tested (:300, :306).
- Photo rate limit 1/5s -> error=rate_limited with retry_after_s; tested (:341, :350).
All handled.

## Test-DW Coverage
- [x] All DW items have tests that ran in Step 0
- [x] 100% level: every routine in the listed implementation files has a unit test; gaps: none (only two uncovered lines in already-tested routines)

## Dead Code
None found.

## Correctness Dimensions
| Dimension | Status | Evidence |
|-----------|--------|----------|
| Concurrency | PASS | memory add uses flock on sibling .lock + re-read + atomic rename; test_concurrent_writers_lose_no_entries passes. Note below on photo rate-limit TOCTOU. |
| Error Handling | PASS | `call` never raises; OSError/ValueError on memory -> friendly fail; unreadable file never overwritten (tested); HTTP errors mapped. |
| Resources | PASS | lock fd closed in finally; temp file unlinked on failure (tested). |
| Boundaries | PASS | 500/501 fact boundary traced; names capped 60; snippets capped; empty/None args handled. |
| Security | PASS | Pi probe: fact "x\n§\nfake" stored as single entry "x - fake" (delimiter neutralised, controls stripped); name "a | b\n" -> id "a  b" (pipe stripped), cannot forge `person:` prefixes; injection regex refuses instruction smuggling; token sent only to DOTTY_ADMIN_URL via _admin_request (vision GET and DeepSeek carry none/other creds); song catalog entries with "/" or ".." dropped, base must be absolute; memory files/dirs 600/700; yaml 600, secrets via ${VAR} only, no secrets in files.|

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|-------|-----------|--------|----------|
| aposd-designing-deep-modules | Interface depth: 1 public `call()` + TOOLS spec hides files, locking, HTTP, caching | PASS | tools.py |
| aposd-designing-deep-modules | Information hiding / no leakage; MCP wrapper thin, schema once in TOOLS | PASS | server.py delegates; descriptions single-sourced (param descriptions in TOOLS["params"] are not surfaced by wrapper; minor, Note) |
| aposd-designing-deep-modules | Silent failure: failures surfaced as ok:false + error code, logged | PASS | `_fail`, log.warning/stderr in call |
| cc-defensive-programming | External input validated at entry (barricade) | PASS | `_clean`, `_clean_fact`, `_person_arg`, call() arg/tool checks |
| cc-defensive-programming | No empty catch blocks | PASS | every except returns a failure or re-raises; photo/think parse excepts map to empty -> error result |
| cc-defensive-programming | No executable code in assertions / assertions for bugs only | PASS | no asserts in implementation |
| cc-defensive-programming | Network/file/env inputs (provider JSON, catalog, env ints) treated as external | PASS | catalog filtered, provider JSON guarded, `_env_int` falls back |

## Notes (non-blocking)
- `requests` follows redirects by default; a redirect from the admin URL to another host would forward the custom X-Admin-Token header (requests only strips Authorization). Admin URL is trusted config; consider allow_redirects=False.
- take_photo rate-limit check-then-set (tools.py take_photo) is unlocked while the server dispatches via asyncio.to_thread; two truly concurrent calls could both pass. Window is tiny; not demonstrated.
- Question detection is trailing ASCII "?" only; fullwidth "？" or an interrogative without "?" is accepted.
- `mcp test stackchan-voice` as literally written in DW-3.1 fails by config key (`voice`); the prompt acknowledges this.
- `uv` not on non-interactive ssh PATH on the Pi (Hermes resolves it itself).

## Issues
None blocking.

**Verdict: PASS**
