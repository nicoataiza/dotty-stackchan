# Review: Phase 2 (re-review 2) - standalone Hermes Pi voice loop

## Executed Results (Step 0)
- `ruff check .` -> All checks passed.
- `pytest -q tests` -> 1014 passed, 1 warning, 135 subtests.
- Phase subset with coverage -> 131 passed. clause_chunker.py 100%, deploy/pi/{bench_openai_compat,capture_tools,fake_device,render_config,verify}.py 100%. piper_local.py 32% (unchanged Piper/ONNX synth paths need the xiaozhi image; the new `_get_segment_text` and the FIRST-reset lines are exercised by tests/test_piper_clause_provider.py).
- Typecheck: none configured.
- Pi (read-only): uptime 2:01, boot 01:03:55; container `healthy`; Hermes `/health` 200; OTA GET 200; `/xiaozhi/admin/status` 401 with no token and 401 with a wrong token; `verify.py` PASS (right token 200, RAM peak 1.42 GB, swap 0).
- Reproduced regression (see Issue 1) by exec'ing `_timezone_offset_minutes` from ota_handler.py.

## Requirement Fulfillment

### DW-2.1
PREMISE: after a Pi reboot, the voice server's health check and Hermes `/health` both return 200 within 2 minutes, with no manual steps.
EVIDENCE: deploy/pi/compose.yml (`restart: unless-stopped`, healthcheck start_period 120s); Pi: docker enabled, `Linger=yes`, `hermes-gateway-stackchan.service` enabled+active; gateway.log `API server listening on 127.0.0.1:8650` at 01:04:20, 25 s after boot 01:03:55 (journal: dockerd up 01:04:08).
TRACE: boot -> systemd user unit (linger) starts gateway -> /health 200 by 01:04:20; dockerd restores container under restart policy. I did not reboot. The voice-server half of the post-reboot check cannot be reproduced now: the container was recreated at 01:24 and 03:04, and its pre-reboot log is gone. That half rests on the written record in docs/standalone-pi.md plus the verified restart policy, healthcheck and boot enablement.
VERDICT: PASS (Hermes half observed; voice-server half is config-verified plus the written record)

### DW-2.2
PREMISE: the stock robot connects to the Pi and completes one spoken exchange answered by Hermes (gateway log shows the turn).
EVIDENCE: ~/stackchan-evidence/xiaozhi-20261204-030356.log lines 49-150: hello with `mcp`, `glyph_push:false`, 11 device tools, ASR text "Yes." -> TTS "Happy to hear a yes", "Hey <OWNER>, I'm here", "Good night, <OWNER>". Hermes gateway.log "inbound message"/"response ready" pairs at 01:41:37, 01:42:23, 01:42:31 and 01:46:51 ACDT. These match the saved log's container clock (UTC+10) after the 30 min offset (01:11:37 -> 01:41:37, 01:16:51 -> 01:46:51). The hookup doc's 01:21 turns also exist in agent.log.
TRACE: stock robot (11 tools, not the 2-tool fake device) -> WS -> ASR -> Hermes turn -> Piper audio sent.
VERDICT: PASS. The hookup doc is corroborated. Its quoted 00:50-00:51 container-clock lines map to 01:20-01:21 ACDT Hermes entries.

### DW-2.3
PREMISE: `docs/stock-firmware-tools.json` lists the device's tools as captured from the robot.
EVIDENCE: docs/stock-firmware-tools.json has 11 tools, names identical to the saved log's "supported tools: 11" and to the doc's list. The fake device lists 2.
TRACE: robot tools/list -> capture_tools.py -> JSON. tests/test_deploy_pi.py covers the capture script.
VERDICT: PASS

### DW-2.4
PREMISE: unit tests show that the first Piper chunk ends at the first clause boundary at >= 3 words, and fall back to sentence chunking otherwise.
EVIDENCE: custom-providers/piper_local/clause_chunker.py:44-62, piper_local.py `_get_segment_text`; tests/test_piper_clause_chunker.py, tests/test_piper_clause_provider.py (pass, 100% of the chunker).
TRACE: "Well, I think so. Yes" -> comma at 1 word skipped, "." cuts. "I think so, yes." -> cut at the comma (3 words). Decimals and abbreviations do not cut. Later chunks are sentence-only.
VERDICT: PASS

### DW-2.5
PREMISE: `/xiaozhi/admin/*` returns 401 with no token or a wrong token.
EVIDENCE: http_server.py `_dotty_admin_auth_middleware`; tests/test_admin_auth_middleware.py; live Pi: 401 no token, 401 wrong token, 200 right token (verify.py).
TRACE: token set -> header missing or wrong -> `compare_digest` false -> 401. Token empty or whitespace with `DOTTY_ADMIN_AUTH_REQUIRED=1` -> 503, fail closed.
VERDICT: PASS

### DW-2.6
PREMISE: steady RAM < 3 GB, swap 0, with the voice server and Hermes idle for 10 minutes.
EVIDENCE: docs/standalone-pi.md "Idle soak" (21 samples, peak 1,659 MB, swap 0). My live check: used 1,409 MB, swap 0/2047. verify.py: peak 1.42 GB, swap 0.
TRACE: the 10-minute soak is a recorded measurement and was not rerun. The container was recreated about 2 minutes before my check, so I could not re-observe a 10-minute idle window. Live figures are consistent and well under 3 GB, with swap 0.
VERDICT: PASS (recorded soak plus consistent live sample)

### DW-2.7
PREMISE: a benchmark run with `OpenAICompat` -> `stackchan` is recorded (median/p95/max) in `docs/pi-bench/`.
EVIDENCE: docs/pi-bench/2026-12-04-openaicompat.md has a median/p95/max table over 40 prompts. Hermes logs show the matching bench turns (00:07-00:08 ACDT, 1.0-2.4 s). The doc candidly records that the target is missed (median 2.55 s vs 2.5 s, p95 8.3 s vs 4 s). The requirement is that a run is recorded, not that the target is met.
VERDICT: PASS

**All requirements met:** YES, but Issue 1 below is a demonstrated regression.

## Test-DW Coverage
- [x] All DW items have automated tests (2.4, 2.5, deploy/pi) or recorded observed behaviour (2.1, 2.2, 2.3, 2.6, 2.7 are hardware items; I corroborated them on the Pi).
- [ ] Coverage level 100% for new modules: met for clause_chunker.py and deploy/pi/*.py. Gap: the new `_timezone_offset_minutes` has tests (tests/test_ota_timezone_toggle_gate.py), but none cover float offsets, which is how Issue 1 got through.

## Dead Code
None found. Minor notes below.

## Correctness Dimensions
| Dimension | Status | Evidence |
|---|---|---|
| Concurrency | N/A | The chunker is pure. The provider state is on the single TTS text thread. |
| Error Handling | FAIL | `_timezone_offset_minutes` swallows float input into the default 8 (Issue 1). |
| Resources | PASS | write_private is atomic with 0600 from the first byte. No leaks seen. |
| Boundaries | PASS | A "." / "," / ":" at the end of a streaming buffer waits for the next token. Fallback and flush paths traced. |
| Security | PASS | See the Loaded-Skill table. |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|---|---|---|---|
| cc-defensive-programming | External input validated at entry | PASS | render_config.validate checks token length >= 24 and no whitespace, PI_IP regex, TZ_OFFSET regex, and unfilled placeholders. The YAML is substituted on the parsed tree, so there is no injection. The admin header is compared on bytes. |
| cc-defensive-programming | Security-critical paths fail closed | PASS | Pi: compose `:?` plus server-side 503 for an empty or whitespace token with REQUIRED=1 (tests). Non-Pi with no or empty token: permissive, the documented legacy mode, unchanged. Non-Pi whitespace-only: now 503, which is safer than before (it used to open the routes). |
| cc-defensive-programming | No empty catch / no side-effecting asserts | PASS | None found. The timezone parse catches TypeError/ValueError but falls back silently to 8 (Issue 1). |
| cc-defensive-programming | Secrets and files | PASS | Pi: `.env` 600, `data/.config.yaml` 600, `~/.hermes/profiles/stackchan/.env` 600, evidence log 600. `deploy/pi/data/` is gitignored. `.env.example` has an empty token and placeholders. grep over the committed files found no keys or tokens. |
| cc-defensive-programming | Exposure and ports | PASS | LAN: 8000 (WS), 8003 (OTA plus admin, token-gated), 22. Loopback only: 8650 (Hermes, API_SERVER_HOST=127.0.0.1) and 42867. The container runs with host networking, no privileged mode, `no-new-privileges`, and no docker.sock mount (the "sock" match was websocket_server.py). |
| performance-optimization | Measure first | PASS | The chunker change is backed by the recorded bench (stage timings). The chunker is O(n) per call, and `count_words(text[:i])` per clause mark is O(n^2) worst case but only on a few hundred characters. Not a hot spot, no premature optimisation. |
| performance-optimization | Image and resource cost recorded | PASS | The fluidsynth layer cost (+167 MB, +460 MB total) is recorded in docs/standalone-pi.md, with a `WITH_FLUIDSYNTH` opt-out. |

## Out-of-scope files vs existing deploys
- .gitignore: adds `deploy/pi/data/`. Safe.
- compose.all-in-one.yml and docker-compose.yml.template: add only the chunker mount that piper_local.py now imports. Safe for those compose files. Note: a hand-written compose that mounts only piper_local.py (docs/quickstart.md:223 lists a file-mount table with only that file) will now hit an ImportError on `piper_clause_chunker`. The quickstart row was not updated.
- receiveAudioHandle.py (root, not in declared scope): `_mcp_call_tool` skips tools the device did not advertise. Dotty-fork devices advertise their tools, so they are unaffected. An unknown list means call as before. `_sync_toggles_once` defers while mcp_client exists but the list is unknown. Traced as safe. Test coverage is in tests/test_ota_timezone_toggle_gate.py.
- ota_handler.py (in scope, but affects existing deploys): REGRESSION, see Issue 1.

## Notes (non-blocking)
- docs/pi-bench/2026-12-04-robot-hookup.md embeds the robot's LAN IP `<ROBOT_IP>`, a partial MAC `<ROBOT_MAC>`, and the user's first name in spoken-turn examples. These are private-range or personal. Consider replacing them with placeholders if "personal values" covers them. I did not treat this as secrets.
- docs/pi-bench/2026-12-04-robot-hookup.md claims the orchestrator captured the 00:50 lines from the live container log. That log is gone, so those lines cannot be verified. The corroborating Hermes entries and the saved-log session (11 tools) do exist.
- deploy/pi/install.sh writes `/tmp/stackchan-verify.json` at a predictable path (symlink or race on a shared host). The file holds no secrets; use `mktemp`.
- `.env.example` defaults TZ=Australia/Brisbane, which is a personal-ish default, not a secret.
- piper_local.py `_process_remaining_text_stream` does `processed_chars += len(full_text)` (pre-existing, harmless at LAST).
- docs/standalone-pi.md DW-2.6 soak was not rerun by me.

## Issues (if FAIL)
1. Regression: fractional or float timezone offsets silently become UTC+8 on existing non-Pi deploys.
   - File: custom-providers/xiaozhi-patches/ota_handler.py `_timezone_offset_minutes` (about line 30-40)
   - Demonstrated by: exec'd function. `timezone_offset: 5.5` gives 480 (the old `5.5*60` gave 330). `9.5` gives 480 (old: 570). `3.0` gives 480 (old: 180). `int(str(5.5))` raises ValueError, which falls to the default 8. YAML parses `5.5` as a float, so India, Adelaide and similar zones now get the wrong OTA `server_time` with no log.
   - Fix: parse with `float(str(raw).strip())`, return `int(round(hours * 60))`, and fall back to the default only on a non-numeric or non-finite value (and log a warning). Add tests for 5.5, 9.5 and 3.0.
2. (Minor, same class) docs/quickstart.md:223 should list the new `piper_clause_chunker.py` mount. This is a doc gap that breaks hand-written compose files, so it is noted rather than counted as a blocker.

**Verdict: FAIL.** The one blocker is Issue 1, a demonstrated behaviour regression in `_timezone_offset_minutes` for existing deploys. All seven DW items are satisfied and the security focus items hold (admin routes fail closed, ports are scoped, secrets are 600 and absent from the repo, no docker socket).
