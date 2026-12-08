# Review: Phase 4 - Pi WiFi helper

## Executed Results
- `bash -n deploy/pi/wifi-helper.sh deploy/pi/install.sh` -> ok
- Targeted: ruff clean, 165 passed (ci-tests.sh tests/test_pi_wifi_helper.py tests/test_deploy_pi.py)
- Full CI gate: 317 passed, coverage 89.2% (gate 56%)
- Pi (read-only ssh): sha256 of ~/stackchan-wifi-staging/wifi-helper.sh == repo deploy/pi/wifi-helper.sh (4cfd13dd...ae105); `nmcli con show` has no zz-dummy profile; `settings.modify.system:yes`.

## DW-4.1
EVIDENCE: tests/test_pi_wifi_helper.py (accept :126, update :148, refuse-current :190, ssid/password vectors :197/:205 from fixture, malformed :226, wrong types :233, nmcli failure :254, stale result :260, hygiene helper :114); helper wifi-helper.sh:116-145.
TRACE: request -> head -c 4097, rm request -> python parse (stdin) -> byte-length/charset checks (LC_ALL=C) -> active match => current_network / saved match => edit uuid / else edit type wifi, password only on stdin -> read-back verify -> atomic mv of result.json (umask 077, dir chmod 700). Tests assert dir 700, result 600, only result.json remains, password absent from stdout/stderr/argv.log.
VERDICT: PASS (no temp keyfile is used; stdin channel is explicitly allowed)

## DW-4.2
EVIDENCE: staged script hash identical to repo (above); no zz-dummy profile remains; polkit permission yes; operator-recorded run (ok:true, con show entry, quoted password round trip, 700/600, no password in log, deleted without sudo).
VERDICT: PASS (live run taken from operator record; the byte-identity of the script that ran is verified here)

## Edge cases
current_network, update saved inactive, invalid_request, SSID/password rules, stale result, 600/700, no password in ps, SSID-only logs, polkit rule (only user nic, only settings.modify.system): all covered by passing tests/inspection.

## Test coverage (100%)
Every helper routine (parse_request, write_result, find_profile, edit_profile, profile_script, verify_profile, add/update_network, handle_request) is exercised by tests; install.sh/compose wiring asserted by test_install_and_compose_wire_the_helper. Gaps: none.

## Dead code
None.

## Correctness dimensions
Concurrency PASS (atomic rename in, tmp+mv out, single-pass loop; symlinked request removed unread). Error handling PASS (nmcli exit not trusted, read-back; failure -> nmcli_failed). Resources PASS (no handles; .tmp cleaned at start). Boundaries PASS (bytes via LC_ALL=C, 0/1/32/33, 0/7/8/63/64, 4096-byte request cap). Security PASS (password never in argv; log uses %q for SSID).

## Loaded-Skill Criteria
cc-defensive-programming: external input validated at entry (PASS); no empty catch (the single `except Exception` emits invalid_request, not silent) (PASS). aposd-verifying-correctness RC/EH/SE items: PASS.

## Notes (non-blocking)
- SSIDs with leading/trailing blanks or CR/LF and passwords with leading/trailing blanks are refused beyond the shared vectors (documented in the helper; nmcli editor limitation).
- Poll interval 1 s, within the 5 s contract.
- The fake nmcli models nmcli behavior; real-nmcli behavior rests on the operator record.

**Verdict: PASS**
