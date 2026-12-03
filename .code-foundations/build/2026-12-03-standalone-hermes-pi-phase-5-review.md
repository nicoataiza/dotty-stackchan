# Review: Phase 5 - HermesVoiceLLM (post-gate, independent)

## Executed Results
- `ruff check .` -> All checks passed.
- `make check` -> lint OK; 1450 passed; then `FAIL Required test coverage of 56% not reached. Total coverage: 47.17%`, make exit 2 (dotty-behaviour is not in the Makefile run, so it counts as 0%).
- CI-style coverage, run with COVERAGE_FILE in the scratchpad:
  - (a) Makefile test dirs plus a second `pytest dotty-behaviour/tests --cov --cov-append --cov-fail-under=56` -> 1450 + 317 passed, TOTAL 84.95%, gate met. hermes_client.py 117/117 (100%), hermes_voice.py 254/254 (100%), hermes-mcp voice tools 99%.
  - (b) the literal `.github/workflows/ci.yml` commands (`tests/ custom-providers/pi_voice/tests/`, then dotty-behaviour appended) -> 1163 + 317 passed, TOTAL 76.03%, gate met, but hermes_client.py and hermes_voice.py show 0% because CI never collects their tests.
- `git diff --exit-code origin/main -- custom-providers/pi_voice/voice_intents.py` -> clean.
- Pi (read-only): container is running `HermesVoiceLLM`. Adelaide TZ, zoneinfo present, date shows ACDT. `voice.env` is `-rw------- 1000:1000`. Container env holds only API_SERVER_KEY and DEEPSEEK_API_KEY from the Hermes profile (names checked, values not printed). The memory mount is the only rw bind mount; pi_voice, hermes-mcp/voice and hermes_voice are rw=false. Memory files are 1000:1000 mode 600. No bearer/key strings in the docker logs.

## Requirement Fulfillment
### DW-5.1
PREMISE: every ROUTED case triggers exactly one direct tools.call (fake); non-routed and negated/question text streams from fake Hermes.
EVIDENCE: hermes_voice.py:_respond / _direct_tool; tests test_routed_cases_call_exactly_one_tool_and_never_hermes (parametrised over pi_voice's ROUTED), test_everything_else_streams_from_hermes_with_no_direct_tool (LEFT_TO_THE_MODEL).
TRACE: text -> split_room_view -> match_voice_intent -> tool in _TOOL_ROUTES -> one call with a single arg from intent.argument. Otherwise the Hermes stream. All passed. Router comes from the unchanged voice_intents.py.
VERDICT: PASS

### DW-5.2
PREMISE: the first delta starts with a face emoji on the normal, tool, fallback and empty-input paths.
EVIDENCE: guard_tts_stream wraps every path (response(), hermes_voice.py); tests test_face_first_* (normal, whitespace-first, forgotten emoji, tool, failed tool, each fallback kind, empty).
TRACE: every chunk goes through guard_tts_stream; the empty path yields EMPTY_TURN_LINE, which carries FALLBACK_EMOJI. Observed passing.
VERDICT: PASS

### DW-5.3
PREMISE: Hermes refused, timeout or HTTP 500 -> a spoken fallback within timeout_s; a failed tool -> an honest failure line.
EVIDENCE: hermes_client.py:_open and stream; hermes_voice.py:_ask_hermes and _run_tool; tests test_real_client_refused_port_*, test_real_client_timeout_and_500_*, test_failed_tool_is_never_claimed_as_success, test_tool_raising_*, test_tool_results_are_validated.
TRACE: refused -> HermesError("unreachable") -> a line with the fallback emoji. 500 -> "http". No first text by the deadline -> "timeout". Tool ok is not True -> FALLBACK_EMOJI plus the tool's say or "I couldn't do that." Real-client tests run over loopback with timing asserts.
VERDICT: PASS. See note N1: the bound can exceed timeout_s in one corner.

### DW-5.4
PREMISE: filter off by default; on blocks the configured words; unreadable state file -> on.
EVIDENCE: hermes_voice.py:_read_kid_mode (FileNotFound -> default; OSError, UnicodeError or garbled -> True); tests test_kid_mode_*, test_unreadable_state_file_fails_closed_on_a_directory, test_unreadable_or_garbled_state_file_fails_closed, test_state_file_values.
TRACE: a directory at the state path -> IsADirectoryError (an OSError) -> True -> guard blocks the BLOCKED string. Passing.
VERDICT: PASS

### DW-5.5
PREMISE: `make check` passes with coverage including custom-providers/hermes_voice and hermes-mcp. CI runs dotty-behaviour as a second appended pytest. Judge the gate the way CI computes it.
EVIDENCE: Makefile:89-96 (unchanged), pyproject coverage `source` (includes both dirs), .github/workflows/ci.yml (unchanged).
TRACE: `make check` as shipped exits 2 at 47.17%. CI-style combined with dotty-behaviour appended on the Makefile dirs gives 84.95% and passes, with the new modules at 100%. The literal ci.yml gives 76% and passes, but it never runs hermes_voice/tests or hermes-mcp tests, so the new provider's 254+117 statements are 0% in CI and its tests never run there.
VERDICT: FAIL (see Issue 1). The modules are measured and 100% covered in the combined local run, but `make check` itself does not exit 0 and CI does not execute the new suites.

### DW-5.6
PREMISE: `git diff --exit-code origin/main -- custom-providers/pi_voice/voice_intents.py` is clean.
EVIDENCE: command run after `git fetch`, exit 0; file not in the staged change list.
VERDICT: PASS

### DW-5.7
PREMISE: Pi benchmark with HermesVoiceLLM shows a median no more than 0.1 s worse than the DW-2.7 baseline; recorded in docs/pi-bench/.
EVIDENCE: docs/pi-bench/2026-12-04-hermes-voice.md; raw Pi logs checked (`~/stackchan-evidence/bench-hermes-voice-*`): first_audio_clause median 2.34 s and 2.46 s vs baseline 2.55 s; 0 cache hits; 40 turns.
TRACE: delta -0.21 s and -0.09 s, within the 0.1 s allowance. Fairness: same 40 prompts (I confirmed none of them route to a direct tool, so no prompt gets the fast direct path), same harness, VAD, chunker and Piper, real provider, fresh conversation per turn. Caveats: each run is a single sample on a throttled, fan-less Pi; the baseline's 8 DeepSeek retry stalls inflate its median, and the doc says so. Like-for-like LLM first-token medians are +0.08 s and +0.14 s (1.27 and 1.33 vs 1.19), offset by faster ASR and TTS. The Hermes run also carries the heavier Phase 3 MCP prompt (about 3.9k tokens vs 3.1k), which works against the new provider, so the comparison is not biased in its favour. It is a noisy result that the doc reports honestly as "level", not proof of improvement.
VERDICT: PASS

## Also required
- OTA timezone: ota_handler.py "auto" -> `round(time.localtime().tm_gmtoff/60)` per request; verified Australia/Adelaide -> 630 (integer), Asia/Kathmandu -> 345; the Pi container has zoneinfo and shows ACDT. render_config validates TZ as an IANA name. PASS.
- Memory: the direct path uses the Hermes `§`/flock tool library, STACKCHAN_MEMORY_CHAR_LIMIT=6000 is set in compose, and _restore_memory_ownership chowns to the directory owner (1000). Pi files are 1000:1000. PASS.
- Rollback: switch-llm.sh HermesVoiceLLM|OpenAICompat rewrites LLM_PROVIDER, re-renders, forces a container recreate (tests in test_deploy_pi.py pass); documented in deploy/pi/README.md. PASS.

## Test-DW Coverage
- [x] All DW items have tests that ran, except that CI itself does not run them (Issue 1).
- [x] 100% level for new modules: hermes_client.py and hermes_voice.py both 100% in the combined run. Bench main() is `pragma: no cover` (needs the Pi image); acceptable.

## Dead Code
None found.

## Correctness Dimensions
| Dimension | Status | Evidence |
|---|---|---|
| Concurrency | PASS | _Turns: per-session lock plus waiter count; a newer turn supersedes (queued skipped, running stops at next chunk). Traced the cleanup in the `finally` block; tests cover supersede, session independence and a direct tool superseded mid-call. |
| Error Handling | PASS | Every HermesError kind maps to a spoken line; a tool exception or malformed result is a failure line; hooks are swallowed. The logs carry the exception type only, never the request text or key. |
| Resources | PASS | `closing()` on the reply and the Hermes stream; `resp.close()` in `finally`; a test checks abort closes the stream. |
| Boundaries | PASS | say capped at 600 chars; session header sanitised to [A-Za-z0-9_.-] and capped at 128 chars; empty text, whitespace and a missing user turn handled. |
| Security | PASS | See below. |

Security detail:
- Prompt injection: tool names and the argument slot come only from the deterministic router's fixed allow-list (_TOOL_ROUTES), and the arguments are strings sanitised by tools._clean (`§` stripped). ASR text reaches Hermes only as the user message, never inside the system message. Hermes's own tool choice is bounded by Hermes. Spoken "ignore previous..." cannot select a tool or tool name.
- Secrets: render_config writes data/voice.env at mode 600 with only API_SERVER_KEY and DEEPSEEK_API_KEY, with a strict value regex against newline injection. voice.env is gitignored. The provider logs only the env var name. The rest of the Hermes .env never enters the container.
- Mounts: pi_voice, hermes-mcp/voice and the provider are `:ro`, verified on the Pi. The rw memory-dir mount is the minimum, because tools.py writes a tmp file and renames inside the directory, so a file-level mount would not work. Mounting the profile's memories/ dir, not the whole profile, is correctly narrow.
- chown: it applies only to direct children of the fixed STACKCHAN_MEMORY_DIR, uses lstat and `os.chown(follow_symlinks=False)` (so a symlink is never followed), is non-recursive, and the target uid is the directory's own owner, not caller-controlled. The only actor who can plant entries is the Pi user; protected_hardlinks covers hardlinks. No traversal vector found. Residual: a short window after the root write and before the chown when Hermes cannot read the file (see N3).
- No Hermes import: grep shows HTTP via `requests` only.

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|---|---|---|---|
| aposd-designing-deep-modules | Interface depth, information hiding | PASS | HermesClient exposes one `stream()` and hides SSE, auth, the timeout and the error frames. The provider exposes `response()` plus two hook attributes. |
| aposd-designing-deep-modules | Silent failure | PASS | Failures are spoken and logged, never silent. |
| cc-defensive-programming | External input validated at the boundary | PASS | Content shapes, tool results, SSE payload types and the env-file value are all checked before use. |
| cc-defensive-programming | No empty catch / assertions for bugs only | PASS | Every except logs or maps to a kind. `_load_by_path` uses `assert` for a load-time programmer error only. |
| cc-defensive-programming | Fail closed on security paths | PASS | Kid-mode state, an unparseable kid_mode_default, and the camera in Kid Mode. |
| cc-control-flow-quality | Nesting <= 3, guard clauses, McCabe | PASS | Guard-style early returns; the deepest routine is `response()`/`_ask_hermes` at depth 3-4 (with, for, if), under 10 decisions. |

## Notes (non-blocking)
- N1: HermesClient.stream() checks the deadline only when a frame arrives, and each socket read gets a full timeout_s. If a tool-progress frame arrives just before the deadline and Hermes then goes silent, the spoken fallback comes up to about 2x timeout_s. Not covered by the listed refused/timeout/500 cases (the quiet-server case is fine).
- N2: The Kid Mode state file default (/var/lib/dotty-bridge/state/kid-mode) is not mounted in deploy/pi/compose.yml, so the dashboard switch cannot reach the container on the Pi. Only kid_mode_default governs there. Dashboard changes are out of scope, but "switchable" will need that mount later.
- N3: The ownership repair runs after the tool call; between the root write and the chown, Hermes (uid 1000) cannot read the new file (mode 600). Very small window.
- N4: The room-view description (a VLM output) is put in the Hermes system message; a sign in the camera view could carry injected text. Hermes keeps its own tool gating. Low.
- N5: Direct tool calls cannot be aborted mid-call; a superseded turn's tool still finishes, though its speech is dropped (tested).
- N6: `make test` has never included dotty-behaviour (the Makefile is untouched), so `make check` already failed before this phase; this phase did not cause it.

## Issues (if FAIL)
1. (Medium) DW-5.5: `make check` exits 2 (47.17% < 56%), and `.github/workflows/ci.yml` does not run `custom-providers/hermes_voice/tests` or `hermes-mcp/*/tests`.
   - File: Makefile:89-96; .github/workflows/ci.yml, "Run bridge + pi_voice unit tests" step.
   - Demonstrated by: make check output; the CI-literal run shows hermes_voice at 0% with the gate still met at 76%.
   - Fix: add the two test dirs to the first CI pytest step. Make `make test` also run dotty-behaviour with `--cov-append` and the gate at the end, or move the gate to the combined run.

**Verdict: FAIL (single blocker: DW-5.5 gate/CI wiring). DW-5.1-5.4, 5.6, 5.7 and all "also required" and security items pass; the implementation code is sound. If the owner accepts the combined 84.95% CI-style run as the DW-5.5 evidence, this is PASS with Issue 1 as a follow-up.**
