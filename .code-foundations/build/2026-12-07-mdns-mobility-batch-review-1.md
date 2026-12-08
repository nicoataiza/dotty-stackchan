# Batch Review 1: mdns-mobility, Phases 1 and 2

## Executed Results (Step 0)
- `ci-tests.sh tests/test_deploy_pi.py` -> ruff "All checks passed", 109 passed
- `ci-tests.sh` (full gate) -> ruff clean, both pytest runs pass, exit 0 (last run: 317 passed, coverage 89% >= 56%)
- Typecheck: none configured. Lint: ruff clean.

# Phase 1: Pi name + server address

### DW-1.1 PASS
`avahi-resolve -4 -n stackchan-pi.local` -> `stackchan-pi.local <PI_LAN_IP>`; `ssh nic@stackchan-pi.local hostname` -> `stackchan-pi`. Observed (not testable by automated test).

### DW-1.2 PASS
OTA POST on the Pi -> `websocket.url` = `ws://stackchan-pi.local:8000/xiaozhi/v1/`. Live config `vision_explain: http://stackchan-pi.local:8003/mcp/vision/explain`. `grep -c 192.168 deploy/pi/data/.config.yaml` -> 0. Backups present: `.config.yaml.bak-20261207`, `dashboard.env.bak-20261207` (mode 600).

### DW-1.3 PASS
deploy/pi/render_config.py:162-165 `default_address()`, :167 `init_env(detect=default_address)`, :185 writes `PI_IP=`. Tests `test_DW_1_3_*` (tests/test_deploy_pi.py:108-123) pass: hostname -> `<short>.local`, init_env writes it and `validate` accepts it, IPv4 `<PI_LAN_IP>` still validates.

**All DW items met:** YES. Test coverage (Per-phase/Minimal): every DW has a test or observed evidence. Gaps: none against DW items.

## Edge case (listed in prompt): "a hostname that is not a valid DNS label must not produce a broken PI_IP" -> NOT HANDLED
- Backup-before-render half: satisfied (see above).
- DNS-label half: `default_address()` does no validation. Executed probe (PyYAML env, `socket.gethostname` patched):
  - `"my_pi"` -> `"my_pi.local"`, `HOST_RE` match False
  - `""` -> `".local"`, False
  - `"Pi Zero"` -> `"Pi Zero.local"`, False
  - `"-bad"` -> `"-bad.local"`, False
  - a 70-char label -> accepted by HOST_RE, but is not a valid DNS label (limit 63)
- TRACE: `init_env` (render_config.py:185) writes `PI_IP=my_pi.local` into the new `.env`. Later `render_config.py` (install.sh:17) fails in `validate` (:78) with the generic "PI_IP must be an IPv4 address or hostname". The failure is loud, not silent, but a broken PI_IP is written and persists (init_env never overwrites). No code or test covers this case.
- Fix: validate the short hostname as an RFC 1123 label (`^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$`). On mismatch, fall back to the old UDP-connect IPv4 detection or raise a clear ConfigError. Add a test for `my_pi` and `""`.

## Correctness dimensions (Phase 1)
| Dimension | Status | Evidence |
|---|---|---|
| Requirements | PASS | DW-1.1..1.3 above |
| Concurrency | N/A | single-shot CLI |
| Errors | FAIL | invalid-label hostname yields a broken PI_IP (above) |
| Resources | N/A | none acquired in changed code |
| Boundaries | FAIL | same case: empty and non-label hostnames |
| Security | N/A | hostname is local, not untrusted input |
Loaded skill (aposd-verifying-correctness) rows are the table above (RC, EH-1, BC-1/4 failing on the same defect); 5 dimensions assessed, 2 n/a.

## Dead code
Old `detect_ip` removed with its test; no other references (`git grep`). `import socket` still used. None found.

# Phase 2: Robot address over USB

### DW-2.1 PASS
Backup dir `~/stackchan-robot-backup/20261208-004715`: dir 700 (parent 700), files 600, `full-flash.bin` + `full-flash.bin.sha256` present. `sha256sum -c`: full-flash.bin OK, nvs.bin OK, partition-table.bin OK. The plan's execution log records `--plan` showing exactly one key diff (`wifi.ota_url` -> `http://stackchan-pi.local:8003/xiaozhi/ota/`, no IP). The --plan output itself was not re-run (it needs the robot, which I was told not to touch); this rests on the recorded evidence.

### DW-2.2 PASS (recorded evidence)
Container logs for the 00:48 connection are gone (restart ~01:00). Live logs still show the camera stream starting from the robot's MAC at 00:53:03, which is after the write and consistent with the plan's record. The plan records the 00:48:36 OTA request, the owner's voice PASS, and the camera stream starting (PASS), with the 7-14 s stall tracked as DW-3.4 (not failed here, per instructions). The owner's confirmation rests on the plan text alone; I could not verify it independently.

**All requirements met:** YES. Phase 2 is an ops phase, so there are no code files or unit tests; the observed and recorded evidence above is the coverage.

## Security checks
- `git log --all --stat | grep -iE "full-flash|nvs\.json|nvs\.bin"` -> only two commit-message prose lines ("a sha-verified full-flash backup, with --plan/--restore."); no files. Backup never entered the repo.
- WiFi password values: none in plan or commits (only the words "password" in descriptions of validation and no-echo behaviour). nvs.json contents were not printed.

## Dimensions (Phase 2)
Concurrency, Resources, Boundaries: N/A (ops). Errors: backup + byte-verify + `--restore` path recorded, PASS. Security: PASS.

# Cross-Phase Coherence
- Robot ota_url host (`stackchan-pi.local`, Phase 2) matches the name the server hands out (`ws://stackchan-pi.local:8000/...`, Phase 1). Coherent.
- `git grep -nE "192\.168\.1\.(128|104)"`: plan line 11 (problem statement, doc), plan line 272 (collision-scan note, doc), tests/test_deploy_pi.py:123 (IPv4-validates test). No real config hard-codes the LAN IP.

## Notes (non-blocking)
- The Phase 1 commit includes the Claude Opus attribution trailer; not a requirement.
- Camera stream stalls over mDNS are tracked as DW-3.4.

## Issues
1. Phase 1: `default_address()` returns an invalid PI_IP for a hostname that is not a valid DNS label (listed edge case unhandled)
   - File: deploy/pi/render_config.py:162-165 (written at :185)
   - Demonstrated by: probe `my_pi` -> `my_pi.local`, `""` -> `.local`, `HOST_RE` rejects both; no test
   - Fix: validate the label; fall back to IPv4 detection or raise a clear error; add tests.

**Verdict: FAIL (Phase 1 only). Phase 2: clean.**
