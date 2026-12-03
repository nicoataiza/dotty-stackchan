# Review 3: standalone-hermes-pi phase 2 (focused re-review)

## Executed
- `ruff check .` -> All checks passed. `pytest -q tests` -> 1030 passed, 135 subtests, 0 failed.
- Live OTA POST -> `server_time` = `{'timestamp': 1796316212606, 'timezone_offset': 630}` (Pi is ACDT, +10:30).
- Live admin: no token 401, wrong Bearer 401, wrong X-Admin-Token 401. Pi `verify.py | tail -3` -> PASS (admin_auth: no_token 401, wrong_token 401, right_token 200).

## R1 OTA timezone_offset minutes
PREMISE: integer minutes for 5.5->330, 9.5->570, 3.0->180, "+10.5"->630, -3.5->-210; non-numeric -> 480 + warning.
EVIDENCE: custom-providers/xiaozhi-patches/ota_handler.py:33-46 (`float(str(raw).strip())`, isfinite check, `int(round(hours*60))`), used at :265. Tests tests/test_ota_timezone_toggle_gate.py:84-111.
TRACE: 5.5 -> 330; "+10.5" -> 630; -3.5 -> -210; "abc"/None/[]/""/"+10+10"/nan/inf -> ValueError/TypeError -> warning logged, 8h -> 480. Live Pi returned 630 for rendered 10.5.
VERDICT: PASS

## R2 Pi renderer, half-hour zone
PREMISE: correct offset for Australia/Adelaide (+10:30 summer, +9:30 winter), explicit or unset; judge DST staleness.
EVIDENCE: deploy/pi/render_config.py:26-35 (`local_tz_offset_hours` = `time.localtime().tm_gmtoff/3600` formatted `:g`), :73-75 validation accepts fractions, :84-87 emits number (10.5), :142-143 unset -> host offset. Tests tests/test_deploy_pi.py:528-564 (Adelaide 10.5 summer, 9.5 winter, explicit wins).
TRACE: explicit TZ_OFFSET=10.5 -> YAML `10.5` -> OTA 630. Unset, host TZ=Adelaide -> 10.5 (I ran it) / 9.5 in winter (test). Live: rendered `.config.yaml` has `timezone_offset: 10.5`, OTA 630, matching host ACDT+1030.
Findings (not FAIL):
 1. Staleness: offset is computed once at render time (install.sh run) and baked into data/.config.yaml. A running server never re-renders, so after a DST change the OTA offset stays wrong by 30 or 60 minutes (Adelaide: 30 min off in the +10:30/+9:30 case, since it flips by 1h: stale by 60 min) until render_config.py is re-run AND the container is restarted (re-render alone does not reload). A device clock set from OTA would be off by 1 hour for that window. An explicit TZ_OFFSET never follows DST by design.
 2. Unset follows the HOST timezone, not the `TZ` value in deploy/pi/.env (which only feeds the container TZ). I confirmed: process with host TZ=UTC and .env TZ=Australia/Adelaide yields offset `0`. Documented as "host timezone" in .env.example/standalone-pi.md, so this matches the docs; live Pi host is Adelaide so it is correct there. Note the live .env has TZ=Australia/Brisbane while offset follows host Adelaide (container clock and OTA offset disagree).
VERDICT: PASS (with the two findings above)

## R3 Live admin auth and verify.py
PREMISE: admin routes 401 with no/wrong token on the live Pi; verify.py passes on the Pi.
EVIDENCE: curl to http://<PI_IP>:8003/xiaozhi/admin/devices; ssh verify.py output.
TRACE: none->401, wrong Bearer->401, wrong X-Admin-Token->401; verify.py final line PASS, right_token 200.
VERDICT: PASS

## R4 Docs and temp file
PREMISE: quickstart mount table lists the chunker next to piper_local.py; install.sh uses no fixed predictable temp path.
EVIDENCE: docs/quickstart.md:223-224 (piper_local.py then clause_chunker.py -> /opt/xiaozhi-esp32-server/core/providers/tts/clause_chunker.py). deploy/pi/install.sh:42 `vout="$(mktemp)"; trap 'rm -f "$vout"' EXIT`; no other /tmp in file.
TRACE: grep for `/tmp` in install.sh -> none; temp is random mktemp, cleaned on exit.
VERDICT: PASS

## R5 No regressions
EVIDENCE: ruff clean; 1030 passed.
VERDICT: PASS

## Notes
- Defensive-programming check: config value is parsed at the boundary with try/except that logs a warning (no empty catch); render validates TZ_OFFSET with regex and +/-14 bound. No violations.
- render_config.write_private uses a fixed `<name>.tmp` sibling (not in install.sh, outside R4 scope), mode 600, atomic.

**Verdict: PASS**
