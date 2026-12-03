# Review: Phase 1 - stackchan Hermes profile + Pi latency gate

## Executed Results (Step 0)
- `ruff check .` -> All checks passed
- `pytest tests/ custom-providers/pi_voice/tests/ --cov` -> 933 passed, 197 subtests; `pytest dotty-behaviour/tests/ --cov-append --cov-fail-under=56` -> 317 passed, total 81.35% (gate 56% met)
- Per-file coverage: hermes-profile/apply_overlay.py 100%, scripts/pi-bench/ttft.py 100%, scripts/pi-bench/voice_bench.py 100% (but only because `main()` and the `__main__` guard carry `# pragma: no cover`, voice_bench.py:207 and :302)
- On Pi (read-only): `verify.sh` rc=0: provider deepseek, model deepseek-flash, reasoning `deepseek-flash: low`, api_server toolsets = `memory`, both `.env` files (~/.hermes/.env, profiles/stackchan/.env) mode 600; profile config.yaml mode 600; `hermes -p stackchan tools list --platform api_server` shows only `memory` enabled. Default ~/.hermes/config.yaml has no `multiplex` line (untouched). Pi repo copy md5-identical to local for apply_overlay.py, install.sh and config.overlay.yaml. API_SERVER_HOST=127.0.0.1 in profile .env.
- Bench outputs on Pi: 40 turns each, 0 CACHE-HIT lines, prompt tokens 3102-3106 per turn (probe 3094), run1 clause-level median 2.20 / p95 4.67 / max 5.27, run2 2.22 / 3.30 / 5.09, RSS peak 712/720 MB. These match the report.
- `git grep` for key-shaped values: nothing; no hosts/IPs in new files.

## Requirement Fulfillment

### DW-1.1
PREMISE: on the Pi, `stackchan` reports provider `deepseek`, model `deepseek-flash` and a `low` reasoning override.
EVIDENCE: hermes-profile/stackchan/config.overlay.yaml:5-11; hermes-profile/verify.sh:15-17
TRACE: overlay -> apply_config deep-merge -> profile config.yaml -> `hermes -p stackchan config get` returns the three values (observed `ok` x3 on the Pi).
VERDICT: PASS (test_DW_1_1_overlay_pins_provider_model_and_low_reasoning + live verify.sh)

### DW-1.2
PREMISE: enabled toolsets equal the allow-list (printed by install script) and per-turn prompt tokens are below the 11,107 baseline.
EVIDENCE: hermes-profile/install.sh:38-49; docs/pi-bench/2026-12-04-profile.md "Prompt size"; bench txt files
TRACE: overlay allow-list `memory` -> install.sh prints "allow-list/enabled" and exits 1 on mismatch -> Pi shows only memory enabled; usage.prompt_tokens 3,102-3,106 < 11,107.
VERDICT: PASS (test_DW_1_2_install_sh_fails_when_enabled_toolsets_differ, test_DW_1_6_..._prints_allow_list; Pi observation)

### DW-1.3
PREMISE: benchmark (40 unique prompts, short clips, cache hits excluded) records median, p95, max to first audio, plus peak RSS, in the dated report.
EVIDENCE: scripts/pi-bench/voice_bench.py:44-60,127-136,300-301; docs/pi-bench/2026-12-04-profile.md tables
TRACE: load_prompts enforces 40 unique -> aggregate drops cache_hit rows -> summarize median/p95/max -> report tables and "Peak RSS 712-720 MB".
VERDICT: PASS (test_DW_1_3_* tests; raw outputs agree with report)

### DW-1.4
PREMISE: report states go (median projected < 2.5 s with clause-level TTS) or no-go, with stage breakdown; on no-go build stops and asks the owner.
EVIDENCE: docs/pi-bench/2026-12-04-profile.md "Verdict: GO", stage tables
TRACE: median 2.20/2.22 < 2.5 -> GO; stage tables for both runs present. No-go branch not triggered.
VERDICT: PASS (documentation/observed; desk-checkable item, numbers cross-checked against raw outputs)

### DW-1.5
PREMISE: `git grep` finds no key values, and every `.env` under `~/.hermes` is mode 600.
EVIDENCE: hermes-profile/stackchan/.env.example (placeholders); apply_overlay.py:_write_private; install.sh:30-31
TRACE: git grep for key-shaped strings -> none; Pi `find ~/.hermes -name .env` -> 600, 600.
VERDICT: PASS (test_DW_1_5_*; live stat)

### DW-1.6
PREMISE: running `install.sh` twice leaves the profile config unchanged (diff empty).
EVIDENCE: apply_overlay.py:apply_config (semantic-equal short circuit), write_if_changed
TRACE: run 1 writes; run 2 merged == existing -> no write; bytes of config.yaml/SOUL.md/.env identical.
VERDICT: PASS (test_DW_1_6_install_sh_twice_diff_empty... runs real install.sh against a fake hermes; I did not rerun install.sh on the Pi because it mutates state)

**All requirements met:** YES

## Edge cases
- CLI flags discovered via --help: install.sh uses `--no-alias --no-skills --no-credentials`; report records `gateway run --force`. Handled.
- Idempotent rerun: tested. Handled.
- DeepSeek 401/429: stream_turn/probe_prompt_tokens raise BenchAbort on 401/403/429 (tested, no retry); other errors abort after 3 consecutive failures (voice_bench.py:MAX_CONSECUTIVE_FAILURES). Handled.
- Cache hits flagged/excluded: is_cache_hit + aggregate exclusion tested; wiring in main untested but raw runs show the flag path. Handled.
- Constraints: default config untouched (verified), loopback bind (verified), placeholders only, AI-drafted markers present (report, install.sh).

## Re-verification (round 2)
Changes since round 1: `run_turns` and `print_report` extracted from `main` in voice_bench.py with injectable callables; tests added (`test_run_turns_*`: first audio + cache-hit flag, ASR-empty fallback, empty-reply skip, 3-consecutive-failure abort naming the auth cause, counter reset, immediate abort on 401/403/429; `test_print_report_*`); verify.sh tests added (`test_DW_1_1_verify_sh_passes...`, `..._fails_on_loose_env_mode`, `..._fails_on_toolset_mismatch`, `..._fails_on_wrong_reasoning`). Re-run: ruff clean; 933 + 317 passed; total 81.51%; `apply_overlay.py`, `ttft.py`, `voice_bench.py` all 100%. Pi `verify.sh` re-run: all six checks ok, rc=0; default config has no multiplex line. All six DW items still PASS (evidence as above); edge cases handled (401/403/429 abort at once in run_turns, other failures bounded at 3 with a message naming the provider-key/quota cause; cache hits flagged and excluded).

## Test-DW Coverage
- [x] All DW items have tests or recorded observation
- [x] 100% level: gaps: none. Remaining pragma is `main()` only, which loads sherpa_onnx/piper models and wires already-tested `run_turns`/`print_report`; no decision logic left in it.

## Dead Code
None found. Minor: apply_overlay.py `os.chmod(...) if env_path.exists() else None` expression statement (style).

## Correctness Dimensions
| Dimension | Status | Evidence |
|-----------|--------|----------|
| Concurrency | N/A | single-process scripts |
| Error Handling | PASS | bad YAML, missing donor key, missing profile dir, 401/403/429, repeated 5xx traced to clean errors/aborts |
| Resources | PASS | urlopen context manager; atomic tmp+replace |
| Boundaries | PASS | percentile nearest-rank, TURNS<1, too few unique prompts |
| Security | PASS | 0600 via os.open, secrets never printed, loopback bind |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|-------|-----------|--------|----------|
| cc-defensive-programming | external input validated at entry | PASS | load_yaml_mapping, _NAME_RE, parse_sse_line, PROFILE regex |
| cc-defensive-programming | no empty catch | PASS | broad except in run_turns logs, counts, aborts after 3 |
| cc-defensive-programming | assertions vs error handling | PASS | none used for runtime conditions |
| performance-optimization | measure first | PASS | measurement tooling; two runs reported |

## Notes (non-blocking)
- p95 4.67 s in run 1 (3.30 s run 2) vs the report's <4 s criterion; disclosed in the report; DW-1.4 gates on median only.
- parse_env ignores quoted values/`export` prefixes.
- install.sh idempotency verified by test on a fake home, not rerun on the Pi.

## Issues
None blocking.

**Verdict: PASS**
