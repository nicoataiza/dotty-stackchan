# Review 2: Phase 5 focused re-review (R1-R4)

## R1 (DW-5.5) coverage gate and CI
PREMISE: `make check` passes with coverage including hermes_voice and hermes-mcp; the 56% gate applies to the same combined total CI computes; CI runs the three test dirs.
EVIDENCE: Makefile `test` target (two pytest runs, second has `--cov-append --cov-fail-under=56`); EXTRA_TEST_DIRS wildcard = hermes-mcp/robot/tests, hermes-mcp/voice/tests, custom-providers/hermes_voice/tests. ci.yml "Run bridge + provider + hermes-mcp unit tests" lists all three dirs, then the dotty-behaviour step with the same `--cov-append --cov-fail-under=56`.
TRACE: `make check` -> ruff clean -> run 1 (1451 passed) -> run 2 (317 passed) -> "Required test coverage of 56% reached. Total coverage: 85.00%". I also ran the two CI commands exactly as written in ci.yml after `rm .coverage`: same result, TOTAL 6393 stmts, 959 missed, 85%.
Per-module: custom-providers/hermes_voice/hermes_client.py 139 stmts, 0 miss, 100%; custom-providers/hermes_voice/hermes_voice.py 254 stmts, 0 miss, 100%. hermes-mcp: robot selftest 100, server 100, tools 100; voice selftest 98, server 94, tools 99.
VERDICT: PASS

## R2 stream client timeout and thread hygiene
PREMISE: fallback within timeout_s (+slack) even if a tool-progress frame arrives just before the deadline then silence; no thread/connection leaks; superseded turn stops promptly.
EVIDENCE: hermes_client.py stream() lines ~84-107 (reader thread `_pump` feeds a queue; before first Text the wait is `deadline - clock()`, so tool frames do not extend it; finally-block closes resp in a daemon closer thread, join 0.1s). Test `test_a_tool_frame_just_before_the_deadline_then_silence_still_times_out_on_time` (timeout 1.0, tool frame at 0.6s, server silent 5s) asserts kind timeout and elapsed < 1.4; passes.
TRACE (own harness, chunked-SSE local server, scratchpad leak5.py): tool frame at 0.5s then silence, timeout 1.0 -> HermesError timeout at 1.1s (x16). Silent server x15 -> timeout 1.0s. 50 normal turns -> 0 live reader/closer threads afterwards. 30 aborts (consumer close() mid-stream while server keeps streaming) -> each close takes ~0.1s, live reader/closer threads stay at 2 (not cumulative), 0 after 3s, because closing the response from the closer thread breaks the blocked read. Reader thread and connection are therefore released on timeout, abort and normal end; no growth under repeated turns. hermes_voice._ask_hermes wraps the stream in `closing(...)`, so abort/return propagates to close().
VERDICT: PASS
Notes (non-blocking): (1) abort/close costs up to 0.1s (closer join). (2) Supersession in hermes_voice is checked per received event, so a superseded turn that is already speaking and then goes silent is only noticed on the next frame or the per-read timeout_s; the first-text phase is bounded by deadline. Not part of the stated requirement. (3) The queue is unbounded; a stream abandoned before close would buffer, but close always runs via finally. (4) Early attempt with a non-chunked HTTP/1.0 test server blocked iter_lines(chunk_size=None); that is a harness artifact (real Hermes streams chunked), not a client defect.

## R3 no regressions
PREMISE: `ruff check .` clean; `pytest -q tests hermes-mcp custom-providers/hermes_voice` passes.
EVIDENCE/TRACE: `ruff check .` -> "All checks passed!". `pytest -q tests hermes-mcp custom-providers/hermes_voice` -> 1349 passed, 1 warning, 135 subtests passed.
VERDICT: PASS

## R4 Pi container health
PREMISE: Pi container healthy on HermesVoiceLLM.
EVIDENCE: ssh `docker ps` -> `xiaozhi-esp32-server Up 10 minutes (healthy)`; `verify.py | tail -3` ends `PASS`; container log: "HermesVoiceLLM ready (kid_mode_default=False)" and "llm成功 HermesVoiceLLM"; 0 tracebacks in last 200 log lines. Read-only; nothing restarted.
VERDICT: PASS

## Defensive-programming check
External input from Hermes (SSE frames) is type-checked in `_items`/`_json_object`; garbage frames skipped; HermesError messages carry no key/request text (tested). No empty catch blocks; `except BaseException` in `_pump` forwards to consumer. No findings.

**Verdict: PASS**
