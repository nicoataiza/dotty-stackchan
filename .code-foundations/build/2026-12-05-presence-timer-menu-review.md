# Review: presence + authenticated robot timer menu (A, B, firmware patch, tests, Pi state)

## Executed Results (Step 0)
- `ruff check .` -> All checks passed.
- Target pytest list -> 310 passed, 1 skipped (skip = needs NOUS_GIRL_CHECKOUT; I ran the pristine-apply check by hand, below).
- `make check` run 1 -> 1 FAILED, 2318 passed: `custom-providers/hermes_voice/tests/test_indicator.py::test_DW_7_3_two_tool_calls_with_a_filler_stay_lit_until_the_reply` (timing-based wait_for/sleep test, file untouched by the diff). Alone x3: 41 passed each. `make check` run 2 (full): 2319 passed, 2 skipped; dotty-behaviour 317 passed; combined coverage 89% -> GREEN. Judged a load flake outside the change (Note 1).
- Coverage: robot_apps.py 100%, focus_timer.py 100%, pi_dashboard.py 100%; new lines in http_server.py/ota_handler.py are covered (uncovered lines listed are pre-existing); render_config.py 143/145 are not in the diff.
- C++ host tests, rebuilt by hand on the patched scratch tree with `-Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all`: test_hg_timer 227 checks, 0 failed; test_hg_timer_menu 78 checks, 0 failed.
- Patches: copied pristine v3.6.7-dj7 to scratch, applied jenny-wake-word, focus-timer-overlay, focus-timer-menu in build.sh order: all apply, no fuzz/offset/reject/.orig. Pristine checkout `git status` clean. Patch mtime (01:59) precedes run3 xiaozhi.bin (02:05).
- Images: `sha256sum -c SHA256SUMS` -> all 5 OK. SHA256SUMS sha = e2f26925ff94...fced0fd6 = pin in docs/nous-girl-firmware.md sec 11 (lines 361, 375, 377).
- Public-repo hygiene grep over all changed/new files (real IPs, MACs, /home paths, owner name, Pi hostname): none (only RFC 5737 / aa:bb:cc placeholders).

## A. Robot presence
PREMISE: three states, Talking / Idle online (seen < 60 s, "last seen Ns ago", controls disabled, "say Hey Jenny") / Offline (never or >= 60 s).
EVIDENCE: bridge/dashboard.py `robot_presence` + IDLE_ONLINE_WINDOW_S=60; templates/pi/robot.html (fieldset disabled, idle-note "Wake her (say Hey Jenny)..."); robot_apps.py SeenRegistry/presence; http_server.py:920 note() on GET; :355 admin devices.
TRACE: ws=[] , presence age 5 -> idle, last_seen 5 -> template shows "Idle . online: last seen 5s ago", fieldset disabled. age 60 -> offline. ws non-empty or any ws=true -> talking. Live Pi: `/xiaozhi/admin/devices` -> `{"devices": [], "presence":[{"last_seen_s":5,"ws":false}]}` = idle state. Memory only: SeenRegistry is a dict, no file write.
Admin gate: no-token GET of the admin route on the Pi -> 401; middleware prefix /xiaozhi/admin/ unchanged. Auth/CSRF/mobile: only the template body changed (fieldset display:contents); tests/test_dashboard_pi.py green.
VERDICT: PASS (I could not log into the dashboard to see the rendered tab; the idle state is proven by the live presence JSON plus the template tests).

## B. Authenticated writes
- Key derivation: `hmac.new(secret, b"stackchan-apps/focus-timer/v1|"+id.lower(), sha256).hexdigest()`; test recomputes independently. PASS.
- Secret: only in deploy/pi/.env (Pi: uid 1000, 600), only passed to the xiaozhi service (compose.yml:49, single occurrence); render_config does not emit it elsewhere; init_env uses write_private (600 from first byte) and appends to old .env. Pi xiaozhi logs contain no part of it (grep count 0). Logging: refusal logs device only; OTA logs a fixed string. PASS.
- OTA gates: `apps_section` requires secret, no Origin/Sec-Fetch-Site, well-formed Device-Id, allowlist, private/loopback/link-local (IPv4-mapped v6 checked on this Python: ::ffff:8.8.8.8 public, ::ffff:192.168.1.5 private). Issued only by handle_post. Live: POST to OTA with Origin -> no "apps".
  CORS question, traced: the key is only in the POST reply, and a POST needs the custom `Device-Id` header. Cross-origin => CORS preflight => the real request is sent in cors mode with `Origin` => no key. A no-cors request cannot carry Device-Id (and its reply is opaque). Redirects keep Origin (null) in cors mode. DNS rebinding turns it same-origin, but a same-origin POST still carries Origin, so it is refused. Simple GET without Origin hits handle_get, which returns plain text with no key. Form POST sends Origin and cannot set Device-Id. No browser path found. PASS.
- POST route: constant-time compare on bytes (non-ASCII safe); 503 without secret; browser headers 403; failures limiter per caller (host network, so real address) counted before compare, 10/min; per-device write limiter only after auth; strict schema (type(minutes) is int, 1..180, no extra keys, stop takes no minutes). Body: Content-Length > 256 -> 413; no-CL/chunked 1000 B -> 413 (ran against a live aiohttp server). PASS, with Notes 2 and 3.
- OTA can never break: field built in try/except Exception, additive; PASS.
- Ownership: `_locked` opens the lock `O_NOFOLLOW|O_CREAT` 0600, fchown/fchmod on the fd; temp file from mkstemp is fchown'd/fchmod'd on its fd before os.replace; temp unlinked on failure; no path-based chown. Live Pi: focus-timer.json and .lock both 1000:1000 mode 600. PASS.
- Honesty: doc sec 11 "Exposure, stated plainly" matches the code (MAC spoof on LAN gets the key; protection is against blind/browser/internet writes; 10/min bound). The statement "a browser always sends Origin on such a request" is accurate for the POST that issues the key. PASS.

## Firmware patch
- Tap callback only calls hg_timer::Request(cmd): stores under g_mu, xTaskNotifyGive, no socket/NVS. PASS.
- Single network user: only the overlay task calls Exchange() (plain lwIP); one Send() call site, run only when idle; no HttpClient. PASS.
- 30 s boot settle intact; g_ready set after it; Request before then only sets text. PASS.
- LVGL: page code runs in LVGL context (event/timer callbacks); the task's LVGL objects are unchanged (DisplayLockGuard); g_mu is never held while taking the display lock or doing I/O, so no inversion. PASS.
- Page timer deleted with page: `On(g_body, LV_EVENT_DELETE, ...)` deletes timer and frees tp; g_body is recreated per page (hg_settings.cc:716-722, 756), same pattern as the existing keyboard cleanup at :330. PASS.
- Key: stored by ota.cc only if string, strlen==64, all isxdigit; written only when different; log line fixed text; overlay never formats the key into logs; request string holds it and the copy is wiped. PASS.
- ota.cc: block is after the websocket parse and uses the existing root; null-safe (cJSON_IsString before use, strlen on non-null); no early return; compiled warning-free in run3 build. PASS.
- Buffers: Exchange buffer 512 on stack, replies bounded (kMaxBody+1024), SplitHttpResponse bounds header scan to 1024 and checks Content-Length equals body, rejects Transfer-Encoding; request capped at 600 B; ValidToken bounded at 65 chars. No overflow/UAF found; ASan/UBSan green.
- Stack 7168: +1 KB over 6144, high-water logged at boot and per press. Cannot be measured without touching the robot (Note 4).
- No crash/brick path found by reading; nothing flashed/verified on hardware (doc says so).
VERDICT: PASS

## Loaded skill: cc-defensive-programming
| Criterion | Status | Evidence |
|---|---|---|
| External input validated at entry | PASS | Device-Id regex, bearer, body size, strict schema, OTA token 64-hex check on the robot |
| No empty catch / swallowed errors | PASS | OTA catch logs type only; _hand_to_dir_owner failure -> storage 503 |
| No side effects in assertions | PASS | none used |
| Security-critical re-validation | PASS | key re-derived and compared per request; not trusted from the OTA gate |

## Issues / Notes, by severity (device-crash first)
Device-crash risk: none demonstrated.
1. (Process, Medium) `make check` is not deterministic: run 1 failed test_indicator DW_7_3 (timing test, untouched hermes_voice code); rerun full green, file alone green 3x. Not caused by this change, but the caller should know the gate flaked once.
2. (Low) `request.content.read(MAX_BODY+1)` returns whatever has arrived, not the whole body. Demonstrated: valid-key POST with Content-Length 32 split into two TCP writes -> 400 "body must be JSON". The robot sends header+body in one send(), so no practical effect; `readexactly`/loop would be correct.
3. (Low) Valid key + Content-Length but body stalls -> handler waits indefinitely (demonstrated, 3 s client timeout) and burns a write slot. Needs the key; no server-wide read timeout.
4. (Low) Stack 7168 B margin unverified on hardware; first flash must read the logged high-water mark as the doc says.
5. (Low) Presence is spoofable by anyone on the LAN (the GET is unauthenticated and `min(ages)` over all ids): a fake id makes the dashboard show Idle; >64 fake ids can evict the real robot's entry until its next 5 s poll. Informational only; consistent with the doc's LAN threat model.
6. (Info) Cosmetic race: a second press while a POST is in flight can have its "Sending..." overwritten by the first outcome.
7. (Info) Pi dashboard page not viewed in a browser (login needed); presence state proven via admin JSON.

**Verdict: PASS**
