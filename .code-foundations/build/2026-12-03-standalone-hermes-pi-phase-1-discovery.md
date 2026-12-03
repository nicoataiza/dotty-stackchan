# Discovery + Design: Phase 1 - StackChan Hermes profile + latency gate

## Files Found
- Makefile (`test` target), pyproject.toml (`[tool.coverage.run].source`), docs/code-standards.md, AI_TRANSPARENCY.md.
- Phase 0 bench copies in ~/projects/stackchan/.code-foundations/research/bench/.
- hermes-profile/, scripts/pi-bench/, docs/pi-bench/ did not exist.

## Current State
Pi: Hermes v0.23.6, default-profile gateway on 127.0.0.1:8650. `hermes profile create` supports --no-alias --no-skills --no-credentials; a fresh profile has no config.yaml (the overlay is the whole config) and a stub .env (mode 600). API server toolsets resolve from `platform_toolsets.api_server`; the reasoning override lives in `agent.reasoning_overrides`.

## Gaps
- Named profiles refuse `gateway run` without `--force` (multiplex design). Handled with `--force`; flagged for Phase 2.
- `profile create` writes `gateway.multiplex_profiles: true` into the default config; reverted to keep it untouched.
- Pi has PyYAML on the system python only: apply_overlay.py is stdlib + PyYAML.

## Code Standards
pytest tests, placeholders not hosts/keys, AI-drafted marker, new dirs added to Makefile and coverage source.

## Test Infrastructure
pytest in tests/; scripts are loaded by path via importlib; fake urlopen and a fake `hermes` CLI for install.sh.

## DW Verification

| DW-ID | Done-When Item | Status | Test Cases |
|-------|---------------|--------|------------|
| DW-1.1 | provider deepseek / deepseek-flash / low | COVERED | test_DW_1_1_overlay_pins_provider_model_and_low_reasoning; verify.sh on Pi |
| DW-1.2 | toolsets == allow-list, tokens < 11,107 | COVERED | test_DW_1_2_allow_list_is_explicit_and_small, test_DW_1_2_install_sh_fails_when_enabled_toolsets_differ, test_DW_1_2_probe_prompt_tokens_reads_usage |
| DW-1.3 | 40 unique prompts, short clips, cache hits excluded, stats + RSS in report | COVERED | test_DW_1_3_* ; two Pi runs |
| DW-1.4 | go/no-go with stage breakdown | COVERED | report; clause projection tested by test_first_sentence_and_clause |
| DW-1.5 | no key values; .env mode 600 | COVERED | test_DW_1_5_* ; verify.sh on Pi |
| DW-1.6 | install.sh twice = empty diff | COVERED | test_DW_1_6_* ; Pi diff |

**All items COVERED:** YES

## Design Decisions
- apply_overlay.py holds the logic (pure functions); install.sh is orchestration + verification. Config is written only when parsed content differs.
- Allow-list is exact (lists replace, never union); install.sh compares it with `hermes tools list --platform api_server`, exit 1 on mismatch.
- Secrets: key from `secrets.token_urlsafe`, DeepSeek key copied from default .env, nothing printed, files 600, missing donor key fails closed.
- Bench: pure helpers split from main() (lazy heavy imports); 401/403/429 abort, 3 consecutive other failures abort; clause-level projection added.

## Prerequisites
- [x] Pi, image, models available; no sudo needed.

## Recommendation
BUILD
