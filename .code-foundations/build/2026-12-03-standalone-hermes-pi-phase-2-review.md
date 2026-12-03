# Review: Phase 2 - Stock robot on the Pi (post-gate, independent)

## Executed Results
- `ruff check .` -> All checks passed.
- Prescribed `pytest -q -x --cov ...` (repo root) -> aborts at collection: 50x "No module named tests.test_*" (bare `pytest` also collects dotty-behaviour/tests, dotty-pi-ext/tests etc. which clash with `tests/__init__.py`). Reproduced with all six new test files ignored (44 errors still), so it is not caused by this phase. `pytest -q tests` -> 1005 passed.
- Targeted run (4 files named in prompt) -> 113 passed. Coverage: clause_chunker 100%, deploy/pi/{bench_openai_compat,capture_tools,fake_device,render_config,verify}.py 100%. piper_local.py 32% (pre-existing provider; changed routines `_get_segment_text` and the FIRST-reset are exercised by test_piper_clause_provider).
- Pi (read-only): booted 01:04 (uptime 25 min at 01:29), `free -m` used ~1.5 GB, swap 0.

## Requirement Fulfillment

### DW-2.1
PREMISE: after a Pi reboot, the voice server's health check and Hermes `/health` both return 200 within 2 minutes, with no manual steps.
EVIDENCE: `docker events` 01:04:09 container start, 01:04:24 health_status healthy (dockerd started 01:04:06); gateway.log 01:04:20,766 "API server listening on http://127.0.0.1:8650"; `unless-stopped`, docker enabled, `is-enabled`=enabled, `Linger=yes`; live curl: hermes /health 200, OTA GET 200.
TRACE: reboot -> dockerd -> compose restart policy -> container healthy in 15 s; user unit via linger -> Hermes listening 14 s after dockerd.
VERDICT: PASS (caveat in Notes: the unit that actually started at boot is Hermes's own generated unit, not `deploy/pi/systemd/hermes-gateway-stackchan.service`).

### DW-2.2
PREMISE: the stock robot connects to the Pi and completes one spoken exchange answered by Hermes (gateway log shows the turn).
EVIDENCE: container log has exactly one OTA + one WS session since 01:24: device-id `aa:bb:cc:dd:ee:01`, host 127.0.0.1, MCP `serverInfo: fake-device`. gateway.log 01:21-01:25 turns are bench/fake-device traffic (msg_len ~700 = bench persona prompt). No non-loopback connection exists. `docs/standalone-pi.md` still presents the NVS write as an instruction ("Pointing the stock robot ... "), never as done.
TRACE: robot NVS never written -> robot never contacts Pi -> no spoken exchange with the robot. Only a fake device was run.
VERDICT: FAIL (not met; per the edge case this is an owner/hardware step to report, not a code defect, but the DW has no execution evidence).

### DW-2.3
PREMISE: `docs/stock-firmware-tools.json` lists the device's tools as captured from the robot.
EVIDENCE: file has 11 tools (self.robot.*, camera, screen, audio). The only `tools/list` frames in the Pi container log come from `fake-device` (2 fake tools). `capture_tools.py` (which captures from the log) was therefore never run against the robot; the 11 tools cannot have come from it. The JSON has no provenance field and `standalone-pi.md` line 128 still lists capture as a to-do.
TRACE: robot never connected -> nothing to capture -> file content derives from elsewhere (likely firmware source), contradicting "as captured from the robot".
VERDICT: FAIL (provenance not as required; content may be accurate to the source but is unverified against the device).

### DW-2.4
PREMISE: unit tests show that the first Piper chunk ends at the first clause boundary at >= 3 words, and fall back to sentence chunking otherwise.
EVIDENCE: clause_chunker.py:41-63; piper_local.py `_get_segment_text`; tests `test_DW_2_4_*` (chunker, 7 tests) and provider tests `test_DW_2_4_provider_*`. I also ran ad hoc: "Well, that is fun. Next" -> 18 (clause after 1 word skipped, cut at sentence end) ; "One two three, four" -> 14 (cut at comma); "Hi there, you" -> 0 (wait).
TRACE: first=True: scans marks; clause mark with <3 preceding words skipped; sentence mark cuts. first=False: sentence only.
VERDICT: PASS

### DW-2.5
PREMISE: `/xiaozhi/admin/*` returns 401 with no token or a wrong token.
EVIDENCE: live on Pi: `/xiaozhi/admin/devices` no token 401, wrong token 401, no token via LAN IP 401. http_server.py:124-135 middleware uses hmac.compare_digest. compose.yml `${DOTTY_ADMIN_TOKEN:?}` blocks start without a token; render_config enforces >= 24 chars; tests/test_deploy_pi.py covers verify probe.
TRACE: header missing/wrong -> compare_digest false -> 401. Missing env -> compose refuses to start (fails closed); the middleware itself still fails open when the var is empty (pre-existing, unchanged).
VERDICT: PASS

### DW-2.6
PREMISE: steady RAM < 3 GB, swap 0, with the voice server and Hermes idle for 10 minutes.
EVIDENCE: live `free -m` 01:29: used 1478-1564 MB, swap 0 (fresh after the reboot). Independent check: no gateway activity after 01:25 (last log line), and at 01:37 (12 min idle) `free -m` showed used 1462 MB, swap 0 (1.46 GB, 1.56 GB at 01:29). The repo's own record (`standalone-pi.md` "Idle soak") reports swap 356 MB, i.e. the documented 10-minute run did NOT meet swap 0.
TRACE: RAM < 3 GB in every measurement; swap 0 after the reboot cleared stale pages, held through >10 idle minutes.
VERDICT: PASS on live measurement (the in-repo doc still records a 356 MB-swap soak and should be updated).

### DW-2.7
PREMISE: a benchmark run with `OpenAICompat` -> `stackchan` is recorded (median/p95/max) in `docs/pi-bench/`.
EVIDENCE: docs/pi-bench/2026-12-04-openaicompat.md table with median/p95/max per stage; harness bench_openai_compat.py (100% covered pure part); gateway.log shows the corresponding turns. Misses of the success targets are stated honestly.
VERDICT: PASS

**All requirements met:** NO (DW-2.2, DW-2.3)

## Test-DW Coverage
- DW-2.1/2.2/2.3/2.6 are hardware/system facts; covered by recorded observed behavior (above), not automated tests. DW-2.2/2.3 have none valid.
- Coverage level 100% for new modules: met (all new modules 100%). Changed routines: `_get_segment_text`, FIRST reset, `_timezone_offset_minutes`, `_advertised_tools`, `_mcp_call_tool`, `_sync_toggles_once` are exercised in tests/test_ota_timezone_toggle_gate.py and test_piper_clause_provider.py. Gap: none found.

## Dead Code
None found.

## Correctness Dimensions
| Dimension | Status | Evidence |
|---|---|---|
| Concurrency | PASS | `_get_segment_text` runs on the single TTS text thread; no new shared state. |
| Error Handling | PASS | render_config raises ConfigError with no secret in message; verify returns status 0 on connect errors; `_timezone_offset_minutes` falls back on garbage. |
| Resources | PASS | write_private uses fd + replace; verify/fake_device close sockets via context managers. |
| Boundaries | PASS | traced clause cases above ("3.5", trailing "," waits, abbreviations). |
| Security | PASS (notes) | no secrets committed (grep of new files/docs); `.env` 600, rendered config 600 on Pi, `deploy/pi/data/` gitignored, `.env` ignored via `.env`/`.env.*`; no docker.sock mount (checked live: 0); 8650 bound 127.0.0.1, 8000/8003 on 0.0.0.0 by design and documented; token compared constant-time. |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|---|---|---|---|
| cc-defensive-programming | External input validated at entry | PASS | render_config.validate (token length/whitespace, host regex, tz regex), YAML substituted post-parse (no injection), capture_tools skips unparseable lines and refuses empty list. |
| cc-defensive-programming | No empty catch / swallowed errors | PASS | only specific excepts with defined fallbacks (FileNotFoundError, ValueError). |
| cc-defensive-programming | Security-critical path validates again (admin auth) | PASS | compose `:?` + render_config + middleware + verify probe = defence in depth. |
| cc-defensive-programming | No executable code in assertions | PASS | none. |
| performance-optimization | Measure first, no unmeasured tuning | PASS | clause chunking justified by recorded bench (median 3.10 -> 2.55 s first audio). `next_segment_end` is O(n^2) via repeated `text[:i].split()`/count_words, on <1 KB buffers; unmeasured, not a defect. |

## Out-of-scope files changed (safety for non-Pi deployments)
- `receiveAudioHandle.py` (root): wraps `call_tool`; skips tools the device did not advertise; unknown tool list -> original behavior. Toggle sync now defers until tools/list arrives if an MCP client exists. Safe for fork devices (they advertise the tools); only difference is a later first sync.
- `docker-compose.yml.template`, `compose.all-in-one.yml`: add the clause_chunker mount that the modified piper_local.py now imports. Required; no other compose file mounts piper_local.py (grepped). Any external deployment that copies only piper_local.py will hit ImportError (note).
- `custom-providers/xiaozhi-patches/ota_handler.py`: in declared scope. Behavior-preserving for ints.
- `.gitignore`: adds `deploy/pi/data/`; safe.
- `uv.lock`: 3-line lock for a dependency-free project; add nothing, recommend NOT committing (no value, will churn).
- Tests under `tests/test_robot_nvs*.py` and `deploy/robot/**`: outside Phase-2 file scope but previously reviewed; no secrets printed (passwords hidden, backup dir 700/files 600).

## Notes (non-blocking)
- Prescribed command `pytest -q -x --cov` at repo root fails at collection for pre-existing reasons; `pytest tests` works. Fix config (testpaths) separately.
- Repo unit `deploy/pi/systemd/hermes-gateway-stackchan.service` has never run on the Pi; the live unit is Hermes-generated (different ExecStart, Restart=always). `install.sh` would overwrite it with the untested one (`--force`, `Restart=on-failure`). DW-2.1 passed with the live unit.
- Container `/xiaozhi/mcp/vision/explain` and OTA/WS are unauthenticated on the LAN (documented).
- `install.sh` writes `/tmp/stackchan-verify.json` (no secrets, predictable path). `.env.example` has `MODELS_DIR=~/...`. `rsync ./` instruction would copy any local `.env`.
- Whitespace-only `DOTTY_ADMIN_TOKEN` satisfies compose `:?` but the middleware strips it to empty = open (very unlikely; render_config rejects it, but compose does not call render_config).

## Issues (ordered by severity)
1. DW-2.2 unmet: no real robot session; only fake-device traffic is in container and gateway logs. Needs owner NVS step (deploy/robot/set_ota_url.py), then a spoken turn with gateway log evidence. If the stock firmware rejects the URL, stop and report (never flash).
2. DW-2.3 unmet: `docs/stock-firmware-tools.json` was not captured from the robot (device never connected; log only holds fake-device tools). Re-run `capture_tools.py` after item 1, or relabel the file honestly as source-derived.
3. DW-2.6 evidence: `docs/standalone-pi.md` "Idle soak" documents swap 356 MB; update with a clean post-reboot 10-minute run (post-reboot idle >10 min, swap 0, as measured above).

**Verdict: FAIL — DW-2.2 and DW-2.3 lack the required robot evidence (hardware-gated); all code, tests and security checks pass.**
