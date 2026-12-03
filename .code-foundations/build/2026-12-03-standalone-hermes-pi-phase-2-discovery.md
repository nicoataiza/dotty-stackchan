# Discovery + Design: Phase 2 - Pi voice server + stock-robot hookup

## Files Found
Dotty `Dockerfile`, `docker-compose.yml.template`, `.config.yaml.template`, `custom-providers/{piper_local,openai_compat,asr,xiaozhi-patches}`, `scripts/patch-*.py`, `scripts/dotty_mcp_check.py` (log-frame parser), Phase 1 `scripts/pi-bench/`, `hermes-profile/`.

## Current State
Pi: pinned xiaozhi image + voice-bench image, models in ~/stack-test/models, Hermes gateway via nohup, linger already enabled. No `deploy/`.

## Gaps
- Pinned image's base TTS `_get_segment_text` has a comma-first rule but no 3-word minimum, no ASCII "." sentence end, and `piper_local` never reset `is_first_sentence` on a new turn.
- Patched `http_server` leaves admin routes OPEN when `DOTTY_ADMIN_TOKEN` is empty -> fail closed in compose (`:?`) and renderer.
- Stock firmware (m5stack/StackChan >= v1.6.0) never opens the SoftAP portal (only place `wifi.ota_url` is set); BLE app setup has no URL command. DW-2.2/2.3 likely unreachable without flashing -> owner decision.
- Device MCP frames are logged at INFO by xiaozhi ("收到mcp消息：{json}"): capture reads the log, not mcp-call (which cannot call tools/list).
- Pi OS has no memory cgroup: compose `mem_limit` is discarded.

## Code Standards
docs/code-standards.md not consulted beyond ruff (E,F) and existing test style (pytest, DW-ID test names).

## Test Infrastructure
pytest in tests/, modules loaded by path with sys.modules stubs; ruff.

## DW Verification

| DW-ID | Done-When Item | Status | Test Cases |
|-------|---------------|--------|------------|
| DW-2.1 | reboot -> health + /health 200 within 2 min | COVERED (structure tests) + owner reboot | test_DW_2_1_compose_restart_health_and_host_network, test_DW_2_1_gateway_unit_restarts_and_installs_for_default_target; on-device `verify.py` |
| DW-2.2 | stock robot exchange | OWNER-DEPENDENT (likely blocked) | fake_device turn through real server as stand-in |
| DW-2.3 | stock-firmware-tools.json captured | OWNER-DEPENDENT | test_DW_2_3_* (capture vs fake log) |
| DW-2.4 | first chunk at clause >= 3 words, sentence fallback | COVERED | test_piper_clause_chunker.py DW_2_4_*, test_piper_clause_provider.py |
| DW-2.5 | admin 401 without/wrong token | COVERED | test_DW_2_5_* (probe, compose fail-closed, render refusal) + live probe |
| DW-2.6 | RAM < 3 GB, swap 0, idle 10 min | COVERED (sampler tests); swap residual pending reboot | test_DW_2_6_meminfo_and_sampling_report_peaks |
| DW-2.7 | OpenAICompat -> stackchan benchmark in docs/pi-bench | COVERED | test_DW_2_7_provider_stream_*; run recorded |

## Design Decisions
- Chunker is a pure module (`clause_chunker.py`) mounted beside piper_local; ASCII `. , :` only count before whitespace; abbreviation guard; later chunks sentence-only.
- Config rendered by parsing the YAML template and substituting in the tree (no YAML injection); secrets file mode 600.
- Bench reuses voice_bench.run_turns with a stream callable that drives the real provider.

## Prerequisites
- [x] files, Docker, models. [ ] robot hookup (owner).

## Recommendation
BUILD (done); return UPDATE_PLAN for owner-dependent DW-2.1 reboot, 2.2, 2.3.

## Addendum: robot V1.6.2 NVS route (owner option (a))
Verified against m5stack/StackChan commit 0808a47 ("update to v1.6.2", `firmware/CMakeLists.txt:10` PROJECT_VER 1.6.2):
- `firmware/repos.json:20`: xiaozhi-esp32 branch v2.5.2.
- OTA URL read at boot: `78/xiaozhi-esp32@v2.5.2 main/ota.cc:56-62` (`Settings settings("wifi", false)`, `GetString("ota_url")`, empty -> `CONFIG_OTA_URL`; called at ota.cc:95 and :510); default `firmware/main/Kconfig.projbuild:16-18`; second reader `firmware/main/hal/utils/network_diagnostics/network_diagnostics.cpp:341-343`.
- Nothing overwrites it: no StackChan writer of `ota_url` (code search); esp-wifi-connect writes it only from the SoftAP portal save, which V1.6.2 never starts (`firmware/main/hal/board/stackchan.cc:695-699`; BLE protocol only `setWifi/getWifiStatus/handshake`, `firmware/main/hal/hal_ble.cpp:468-472`); `Settings::EraseAll` has no caller found.
- NVS partition `nvs, data, nvs, 0x9000, 0x4000` (`firmware/partitions.csv`); flash 16 MB (`sdkconfig.defaults`).
Result: V1.6.2 matches the plan; no UPDATE_PLAN needed for this route.
Design: `deploy/robot/nvs_image.py` (strict parser, rebuild via esp-idf-nvs-partition-gen, redaction, diff) + `set_ota_url.py` (esptool via `python -m esptool`, `--after no-reset` so the app cannot touch NVS between steps; one guarded write path).
