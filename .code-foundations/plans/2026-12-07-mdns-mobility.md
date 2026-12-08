# Plan: Travel-proof Pi + robot (mDNS name, one-entry WiFi)
**Created:** 2026-12-07
**Status:** in-progress
**Started:** 2026-12-07 20:05
**Current Phase:** 3 (DW-3.4 fix)
**Complexity:** complex
**Review cadence:** 2
**Check-ins:** checkpoints
---
## Context
**Problem:** The Pi's LAN IP (<PI_LAN_IP>) is fixed in three places: the robot's NVS `wifi.ota_url`, and `server.websocket` + `server.vision_explain` in the Pi's rendered `deploy/pi/data/.config.yaml`. A new WiFi means a new IP, so the robot loses the server. Joining a new venue's WiFi is also a separate manual step on each device.

**Success criteria:**
- At home, the robot connects through `stackchan-pi.local`, and voice and camera stream work. No IP appears in the robot's `ota_url` or the server config.
- With home WiFi off and the phone hotspot on, the Pi and robot both connect and work with no input.
- One entry in the dashboard "Add WiFi" form adds a network to both devices. After moving to that WiFi, both rejoin it.
- A wrong password entered in the form never takes either device off its current network: the current network's entry is refused, and a new network's entry is only saved (add-only, no switch). A bad saved password only means that network fails to join later, and the device falls back to its other saved networks (hotspot anchor).

## Constraints
- The robot cannot run Tailscale, so robot↔Pi is plain LAN, found by mDNS (`.local`).
- The robot is flashed only on the owner's explicit go in that session, after a full backup (`flash_firmware.py --backup-now`).
- `sudo` on the Pi needs the owner's password: the hostname rename and polkit rule install are commands the owner runs (`! ssh -t …`).
- WiFi passwords are never logged, never committed, never echoed in replies, and never left in files after pickup.
- The repo keeps placeholders, so no real IPs, SSIDs or passwords get committed.
- The owner's shared checkout has uncommitted edits (`bridge/pi_dashboard.py`, `bridge/templates/pi/*`, `http_server.py`, `vision_sink.py`). Work happens in worktree branch `feat/mdns-mobility` from `pi` 5663a69, and those files are expected to conflict at merge time.

## Chosen Approach
**Hostname over mDNS + add-only WiFi push (spool-file host helper)**. The Pi advertises `stackchan-pi.local`, and the robot and server config use only that name. A phone hotspot saved on both devices is the travel anchor. The dashboard form adds venue WiFi to the Pi through a root-free host helper (a user systemd unit plus a narrow polkit rule) and to the robot through a new add-only firmware MCP tool. Owner chose this over D-Bus-in-container for a smaller privilege surface. **Fallback:** if mDNS fails on the robot, a per-venue DHCP reservation for the Pi plus `set_ota_url.py` with an IP. If polkit does not apply to the helper, a sudoers entry for that one helper script.

## Rejected Approaches
- **D-Bus socket into the dashboard container:** gives the network-facing container broad NetworkManager control (delete networks, disable WiFi).
- **Keep `raspberrypi.local`:** collides with any stock Pi on the network, and avahi then silently renames ours to `raspberrypi-2.local`. This LAN already shows `-2` renames.
- **Robot WiFi only via her setup portal:** works with no flash, but needs a separate entry per device. The owner asked to try the push.

---
## Implementation Phases

### Phase 1: Pi name + server address
**Skills:** none -- config and ops (hostname, `.env`, re-render); the one code change is a default value in an existing tested function
**Model:** sonnet
**Gate:** Minimal
**Depends on:** none | **Unlocks:** Phase 2, Phase 6
**File scope:** `deploy/pi/render_config.py, deploy/pi/.env.example, tests/test_deploy_pi.py`

**Goal:** The Pi advertises `stackchan-pi.local`, and the server hands the robot only that name, with no IP. New installs default to the hostname.

**Scope:**
- IN: owner runs `sudo hostnamectl set-hostname stackchan-pi` plus an `/etc/hosts` `127.0.1.1` fix; `PI_IP=stackchan-pi.local` in the Pi's `deploy/pi/.env`; re-render with `render_config.py`, restart `xiaozhi-esp32-server`; `init_env` defaults `PI_IP` to `<hostname>.local`; `.env.example` comment; this workstation's references (memory notes, ssh target `nic@stackchan-pi.local`).
- OUT: renaming the variable `PI_IP` (it already accepts hostnames; a rename is churn); Tailscale name (already `stackchan-pi`).

**Edge cases:** the old `raspberrypi.local` stops resolving after the rename, so the SSH target must change in the same step. Back up the live `.config.yaml` before re-rendering. The robot keeps working until its next boot, because the OTA URL there is still an IP.
**Rollback:** `sudo hostnamectl set-hostname raspberrypi`, restore `.env` and `.config.yaml` from their `.bak-20261207` copies, restart the container.
**Produces:** `getent hosts stackchan-pi.local` resolves on the LAN. `POST http://stackchan-pi.local:8003/xiaozhi/ota/` returns `websocket.url == "ws://stackchan-pi.local:8000/xiaozhi/v1/"`. Live config `vision_explain == "http://stackchan-pi.local:8003/mcp/vision/explain"`.

**Approach notes:** the owner chose the name `stackchan-pi` to match the tailnet name.

**Done when:**
- [ ] DW-1.1: from this workstation, `avahi-resolve -4 -n stackchan-pi.local` returns the Pi's LAN IPv4, and `ssh nic@stackchan-pi.local hostname` prints `stackchan-pi`
- [ ] DW-1.2: the OTA POST reply's `websocket.url` and the live config's `vision_explain` use `stackchan-pi.local`; `grep -c 192.168 deploy/pi/data/.config.yaml` on the Pi prints 0
- [ ] DW-1.3: `init_env` with no `PI_IP` writes `PI_IP=<hostname>.local`; the existing IP path still validates (tests pass under `make check`)

**Difficulty:** LOW
**Uncertainty:** whether any other Pi-side file (dashboard env, Hermes) holds the IP; grep it during the phase.

### Phase 2: Robot address over USB
**Skills:** none -- runs the existing, tested `deploy/robot/set_ota_url.py`; no code is written
**Model:** sonnet
**Gate:** Minimal
**Depends on:** Phase 1 | **Unlocks:** Phase 6
**File scope:** none (ops only; no repo files)
**Security-sensitive:** yes -- the robot backup (`full-flash.bin`, parsed NVS JSON) contains her saved WiFi passwords; it stays in `~/stackchan-robot-backup/` (dir 700, files 600), never in the repo or any upload

**Goal:** The robot's stored `wifi.ota_url` becomes `http://stackchan-pi.local:8003/xiaozhi/ota/`, which proves the `.local` path on real hardware.

**Scope:**
- IN: `set_ota_url.py` inspect plus full backup to `~/stackchan-robot-backup/<ts>/`, then `--plan`, then `--write … --confirm-backup`; owner's home test (wake word, a spoken answer, Camera app opens and streams).
- OUT: any firmware flash; WiFi list changes (Phase 6 does those through the form).

**Edge cases:** since ba72186 the camera stream goes to the *host of `ota_url`* on :8443, pinned by NVS `hg/stream_ca` with `skip_common_name`, so the `.local` change moves the stream too and needs no new cert. `set_ota_url.py` rewrites the whole NVS partition, so `--plan` must show `hg/stream_ca` (and every other key) unchanged. Opening `/dev/ttyACM0` resets the robot. If the robot can't resolve `.local` (no connection within about 60 s, or OTA/connect errors in the serial log), restore immediately.
**Rollback:** `set_ota_url.py --restore ~/stackchan-robot-backup/<ts>`, which puts the old NVS back.
**Produces:** the robot connects to the server through the hostname, with evidence (serial log lines or server log `连接` entries with the robot's IP after boot).

**Done when:**
- [ ] DW-2.1: the backup directory exists with `full-flash.bin` and `.sha256` (dir 700); `--plan` shows the only key diff is `wifi.ota_url`, and its new value is exactly `http://stackchan-pi.local:8003/xiaozhi/ota/` (no IP)
- [ ] DW-2.2: after the write, the robot boots and the server log shows her connection; the owner confirms a voice reply and the Camera app stream

**Difficulty:** LOW
**Uncertainty:** whether lwIP mDNS resolution works on this board (`CONFIG_LWIP_DNS_SUPPORT_MDNS_QUERIES=y` is set but unproven on hardware).

### Phase 3: Firmware tool `self.wifi.add_network`
**Skills:** code-foundations:cc-defensive-programming, code-foundations:aposd-verifying-correctness
**Model:** sonnet
**Gate:** Standard
**Depends on:** none | **Unlocks:** Phase 5, Phase 6
**File scope:** `deploy/robot/nous-girl-build/wifi-add.patch, deploy/robot/nous-girl-build/build.sh, deploy/robot/nous-girl-build/host-tests/test_hg_wifi*.cc, tests/test_wifi_add_patch.py, docs/nous-girl-firmware-tools.json`
**Security-sensitive:** yes

**Goal:** A new add-only MCP tool that saves a WiFi network to the robot's `SsidManager` list without disturbing her current connection, plus a new firmware image built with it. No flash in this phase.

**Scope:**
- IN: `wifi-add.patch` (core-s3 board), its pure validation logic in a host-testable header, `--no-wifi-add-patch` switch and apply order in `build.sh`, Python patch checks, schema in `nous-girl-firmware-tools.json`, a build into a new `work-*` dir collected to `~/stackchan-fw-build/out/jenny-wifi-run1/`.
- OUT: switching networks, removing networks, scanning; the flash (Phase 6).

**Edge cases:**
- The SSID is the network she is connected to now: refuse, because `AddSsid` would overwrite its password and a typo would strand her.
- The SSID is already saved but not current: update its password (that is how a venue's changed password is fixed).
- The list is full (10): refuse with a "list full" error, because `AddSsid` would silently drop the oldest entry, possibly the hotspot anchor.
- Validation: SSID 1-32 bytes; password empty (open network) or 8-63 printable ASCII.
- The password never appears in `ESP_LOG*` output or the tool reply.

**Produces:** MCP tool `self.wifi.add_network`, input `{ssid: string, password: string}`, reply JSON `{"ok": bool, "saved": int, "error"?: "current_network" | "list_full" | "invalid_ssid" | "invalid_password"}`; image `jenny-wifi-run1` with `SHA256SUMS`.

**File hints:** `camera-stream.patch` (latest tool patch + MCP registration), `focus-timer-overlay.patch` + `host-tests/test_hg_timer.cc` (pure-header testing), `78__esp-wifi-connect/ssid_manager.cc` (`AddSsid` semantics).

**Done when:**
- [ ] DW-3.1: host tests cover each refusal and the accept and update paths, and pass under `g++ -Wall -Wextra -Werror -fsanitize=address,undefined`
- [ ] DW-3.2: Python patch tests pin the files the patch touches and that no log line formats the password; the "applies cleanly to pristine dj7" test runs when `NOUS_GIRL_CHECKOUT` is set and is skipped with a reason otherwise (the build in DW-3.3 applies it for real either way)
- [x] DW-3.4 (added 2026-12-08 after Phase 2): the robot resolves a `.local` server host once and reuses the IPv4 address for her Pi connections (focus-timer/apps poll, camera stream endpoint, any other `BaseFromOtaUrl` user), re-resolving only after a connect failure or a long expiry. Measured before the fix: a fresh mDNS query every ~12 s and camera streams breaking off after 7-14 s at 3.3-3.9 fps (vs steady 4.6-4.9 fps with an IP). Host tests cover cache hit, expiry, invalidate-on-failure and IP-literal pass-through; the image `jenny-wifi-run2` includes it
- [ ] DW-3.3: `build.sh` builds the image with every existing patch plus `wifi-add.patch`; `jenny-wifi-run1` is collected with `SHA256SUMS`, and app partition free space is ≥ 2% (was 4.96%)

**Difficulty:** MEDIUM
**Uncertainty:** app partition headroom (4.96% free); the tool is small, but check before collecting.

### Phase 4: Pi WiFi host helper
**Skills:** code-foundations:cc-defensive-programming, code-foundations:aposd-verifying-correctness
**Model:** sonnet
**Gate:** Standard
**Depends on:** none | **Unlocks:** Phase 5
**File scope:** `deploy/pi/wifi-helper.sh, deploy/pi/wifi-polkit.rules, deploy/pi/install.sh, deploy/pi/compose.yml, tests/test_pi_wifi_helper.py, tests/fixtures/wifi_credential_cases.json`
**Rollback:** owner removes the polkit rule file (`sudo rm /etc/polkit-1/rules.d/50-stackchan-wifi.rules`); `systemctl --user disable --now stackchan-pi-wifi`; revert the `compose.yml` mount and recreate the dashboard container; `nmcli con delete` any test profile.
**Security-sensitive:** yes

**Goal:** A user systemd unit on the Pi picks up WiFi requests from a mounted folder and adds them with `nmcli`, with polkit allowing user `nic` only to add or modify system connection profiles.

**Scope:**
- IN: `wifi-helper.sh` (watch `data/wifi/`, read `request.json`, delete it immediately, validate, `nmcli connection add` as a WPA-PSK or open profile with autoconnect, write `result.json`); the polkit rule file and owner-run install command; the `stackchan-pi-wifi` user unit in `install.sh`; the `./data/wifi:/data/wifi` mount on the dashboard in `compose.yml`; the hotspot anchor saved at a lower autoconnect priority (−10) than venue networks (0).
- OUT: removing or activating networks; the dashboard UI (Phase 5).

**Edge cases:** the SSID matches the active connection → refuse (`current_network`). The SSID matches a saved inactive profile → update its PSK. Bad JSON or wrong types → `invalid_request`. SSID/password rules as in Phase 3, tested against the shared vectors in `tests/fixtures/wifi_credential_cases.json` (this phase creates it; the C++ host tests mirror the same values). The rules exist in three languages on purpose (robot C++, Pi shell, dashboard Python), and the shared vectors keep them identical. NetworkManager has no list cap, so there is no list-full case here. A stale `result.json` from an earlier request is overwritten. Files are mode 600 and the folder 700. The password is passed to `nmcli` without appearing in `ps` arguments (use `nmcli --ask` or a 600 temp keyfile in the folder, deleted after). The helper logs only the SSID and the outcome.
**Produces:** file contract: dashboard writes `data/wifi/request.json` = `{"id": str, "ssid": str, "password": str}` (atomic rename); helper deletes it and writes `data/wifi/result.json` = `{"id": str, "ok": bool, "error"?: "current_network" | "invalid_ssid" | "invalid_password" | "invalid_request" | "nmcli_failed"}` within 5 s.

**Done when:**
- [ ] DW-4.1: tests (fake `nmcli` on PATH) cover accept, update-existing (saved inactive profile), refuse-current, every shared credential vector (SSID 0/1/32/33 bytes, password 0/7/8/63/64), malformed JSON, wrong types, nmcli failure and a stale `result.json` being overwritten; they assert the request file and any temp keyfile are gone afterwards, the folder is 700 and files 600, and the password is absent from captured logs and argv
- [ ] DW-4.2: on the Pi, a manual request for a dummy SSID produces `ok: true` and an `nmcli -t con show` entry without sudo; the dummy is then deleted by the owner or via SSH

**Difficulty:** MEDIUM
**Uncertainty:** whether polkit `org.freedesktop.NetworkManager.settings.modify.system` is enough for a non-interactive user unit on trixie; the fallback is a sudoers entry for this one script.

### Phase 5: Dashboard "Add WiFi" form
**Skills:** code-foundations:cc-defensive-programming, code-foundations:aposd-verifying-correctness
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 3, Phase 4 | **Unlocks:** Phase 6
**File scope:** `bridge/pi_dashboard.py, bridge/templates/pi/**, custom-providers/xiaozhi-patches/device_command.py, custom-providers/xiaozhi-patches/http_server.py, tests/test_dashboard_pi*.py, tests/test_device_command*.py, tests/test_http_server*.py`
**Security-sensitive:** yes

**Goal:** One form on the Pi dashboard (login and CSRF as the other forms) that adds a WiFi network to the Pi through the Phase 4 spool and to the robot through `self.wifi.add_network`, and reports each device's result separately.

**Scope:**
- IN: `self.wifi.add_network` in `MCP_CALL_TOOLS` with `_MCP_CALL_REQUIRED` (`ssid`, `password`); form plus POST route; writes the request, polls `result.json` for up to 5 s; sends the robot tool via `/xiaozhi/admin/mcp-call`; if the robot is not connected, wakes her by the Camera app's wake path and retries once; results table (Pi: saved / refused reason; Robot: saved / not connected / not supported (409) / refused reason).
- OUT: listing or deleting networks.

**Edge cases:** the admin route's sends are fire-and-forget today. For this call it waits for the robot's reply by reusing upstream's reply futures (`device_mcp/mcp_handler.py`: `register_call_result_future`, as `call_mcp_tool` does), with a 5 s timeout. Verify this first in the phase, before the UI. The password must not reach xiaozhi logs at the deployed INFO level (upstream logs the full outgoing MCP message only at DEBUG: `成功发送MCP消息`; check the mcp-call handler and the received-reply log line too), dashboard logs, or HTML responses. Server-side validation uses the shared vectors (`tests/fixtures/wifi_credential_cases.json`) before anything is sent. A double submit is idempotent (both devices treat a repeat as an update or the same refusal).
**Produces:**
- Admin route `POST /xiaozhi/admin/mcp-call` gains optional `"wait": true` (only for allow-listed tools that set it). It returns `200 {"ok": true, "result": <robot reply JSON>}`, or `504 {"ok": false, "error": "timeout"}` after 5 s, `404` when no robot is connected (wait path only; non-wait calls keep their existing 503), `409` when the robot doesn't advertise the tool or has no MCP client, `502` on an MCP error reply, `400` for a non-bool `wait` or `wait` on a tool not in `MCP_CALL_WAIT_TOOLS`.
- Dashboard routes `GET`/`POST /ui/pi/wifi` (form fields `ssid`, `password`, optional `anchor`; CSRF via the `X-CSRF-Token` header the dashboard middleware enforces on every POST). It returns `200` HTML whose result table has one row per device (`pi`, `robot`) with status `saved | refused:<error code> | not_connected | not_supported | timeout` (plus `sent`, used only if the reply-future fallback in Assumptions applies); `400` with the form for validation errors; `403` without CSRF; redirect to login without auth.

**Done when:**
- [ ] DW-5.0: a test asserts the boundary values hard-coded in Phase 3's C++ host test equal those in `tests/fixtures/wifi_credential_cases.json` (Phase 3 copies them by hand; this catches drift)
- [ ] DW-5.1: tests cover auth and CSRF required, every shared credential vector, Pi ok + robot ok, robot refused (`current_network`, `list_full`), robot offline (404, with wake-and-retry), robot 409, robot timeout (504), helper timeout, and a double submit; they assert the password is absent from all captured log output and the rendered page
- [ ] DW-5.2: `validate_mcp_call("self.wifi.add_network", …)` accepts valid input and rejects a missing password key and non-string types
- [ ] DW-5.3: an admin-route test shows `"wait": true` returns the stubbed robot reply via the reply future, and 504 when none arrives

**Difficulty:** MEDIUM
**Uncertainty:** reply correlation (see edge cases); merge conflict with the owner's uncommitted `pi_dashboard.py` edits.

### Phase 6: Deploy, flash, end-to-end
**Skills:** engineering:deploy-checklist
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 2, Phase 3, Phase 5 | **Unlocks:** Phase 7
**File scope:** none (deploy and verification only; fixes go back to their phase)
**Security-sensitive:** yes -- polkit install, flash, and the hotspot password typed into the form (the owner types it; it never passes through the agent)

**Goal:** The Pi side is deployed, the robot runs `jenny-wifi-run2` (run1 + DW-3.4 cache), the hotspot is saved on both via the form, and the travel scenario works.

**Scope:**
- IN: rsync the Pi side and restart the containers; `install.sh` creates and enables the `stackchan-pi-wifi` user unit; a full Pi reboot test (DW-6.6); owner installs the polkit rule and the helper unit is started; `flash_firmware.py --plan`, then on the owner's go `--update --backup-now`; owner adds the phone hotspot through the form; hotspot test; wrong-password test.
- OUT: code changes (bugs found go back to their phase).

**Rollback:** firmware: `flash_firmware.py` restore from the new backup (previous image `jenny-stream-run4`). Pi: `git checkout` of the previous deploy plus container restart. Point of no return: none.
**Produces:** verified system plus evidence (image hash, backup path, log lines) for the docs.

**Done when:**
- [x] DW-6.1: the robot boots `jenny-wifi-run2` (hash matches `SHA256SUMS`), the server log shows `self.wifi.add_network` in her tools list, and voice + camera still work
- [x] DW-6.2: one form submit of the hotspot shows saved for both the Pi and the robot
- [ ] DW-6.3: home WiFi off and hotspot on → both connect with no input, a voice turn works, and the dashboard opens from the phone over the tailnet
- [x] DW-6.4: a form submit for the current network (any password) is refused for both with `current_network`; a submit for a new SSID with a wrong password is saved on both, and both stay connected to their current network
- [x] DW-6.6: boot persistence (owner asked 2026-12-08): after the owner runs `sudo reboot` on the Pi, with nobody logged in, all of these come back by themselves within 3 min: system units docker, tailscaled, avahi-daemon (`stackchan-pi.local` resolves), NetworkManager; containers `xiaozhi-esp32-server` + `stackchan-dashboard` healthy; user units `hermes-gateway-stackchan`, `stackchan-pi-health`, `stackchan-pi-wifi` active (linger on); `tailscale serve` still proxies the dashboard; the OTA reply still says `stackchan-pi.local`; the robot reconnects on her own (server log shows her connection)
- [ ] DW-6.5: after a reboot with only a pushed network available (the hotspot), both devices rejoin it with no input. Also: the Pi's live config, the robot's `ota_url` (`set_ota_url.py` inspect) and the branch diff contain no `192.168.` address and no real SSID

**Difficulty:** MEDIUM
**Uncertainty:** the owner's availability for the physical tests; the hotspot test needs the home WiFi off briefly.

### Phase 7: Docs
**Skills:** engineering:documentation
**Model:** sonnet
**Gate:** Minimal
**Depends on:** Phase 6
**File scope:** `docs/**, deploy/pi/README.md`

**Goal:** A reader can set up and travel with the Pi and robot without help.

**Scope:**
- IN: new `docs/travelling.md` (one-time setup, venue routine, four ways to change the Pi's WiFi, recovery when nothing connects, multicast-blocked networks, name collisions); `standalone-pi.md` and `nous-girl-firmware.md` updated (`<PI_IP>` → `stackchan-pi.local`, new firmware section for `wifi-add.patch` with image hash, flash and rollback); AI-drafted mark per `AI_TRANSPARENCY.md`.
- OUT: README rewrite (the separate docs pass).

**Produces:** `docs/travelling.md`, linked from `docs/README.md` and `standalone-pi.md`.

**Done when:**
- [ ] DW-7.1: `docs/travelling.md` exists and covers the six topics above, and is linked from `docs/README.md` and `standalone-pi.md`
- [ ] DW-7.2: the DW-6.5 branch-diff sweep (`192.168.` plus the owner-supplied real SSIDs) is re-run after the docs land and finds nothing; the firmware doc's section quotes the Phase 6 hash and backup paths

**Difficulty:** LOW
**Uncertainty:** None

---
## Test Coverage
**Level:** 100%

## Test Plan
- [ ] Unit (P1): `init_env` defaults `PI_IP` to `<hostname>.local`; hostname and IP pass `validate`; `bad host!` still fails (dirty)
- [ ] Unit (P3, host): accept new SSID; update a saved non-current SSID; refuse the current SSID; refuse when the list holds 10; SSID 0 / 1 / 32 / 33 bytes; password 0 / 7 / 8 / 63 / 64 chars; non-printable password (dirty)
- [ ] Unit (P3, patch): touched-file list; no log format argument containing the password; applies to pristine dj7
- [ ] Unit (P4): accept; update-existing; refuse-active; shared credential vectors (boundaries); malformed JSON; wrong types; nmcli exit≠0; stale result overwritten; request + keyfile deleted; folder 700 / files 600; password not in logs/argv (dirty ×6)
- [ ] Unit (P5): unauthenticated → login; missing CSRF → 403; shared credential vectors refused before sending; Pi ok + robot ok; robot refused (`current_network`, `list_full`); robot offline 404; robot 409; robot timeout 504; helper timeout; double submit; password absent from logs and HTML (dirty ×8)
- [ ] Unit (P5): admin route `wait: true` resolves via the reply future; 504 with no reply (dirty)
- [ ] Unit (P5): `validate_mcp_call` for `self.wifi.add_network` valid / missing key / int password (dirty)
- [ ] Integration (P4, Pi): real `nmcli` via the unit with a dummy SSID, then cleanup
- [ ] Integration (P6): form → Pi helper + robot tool end to end on the real devices
- [ ] Manual (P2): home test after the USB write (voice + camera)
- [ ] Manual (P6): hotspot-only test (DW-6.3); current-network and new-network wrong-password tests (DW-6.4); reboot onto a pushed network + no-IP/no-SSID sweep (DW-6.5)
- [ ] Manual (P7): follow `docs/travelling.md` cold from the venue routine

## Assumptions
| Assumption | Confidence | Verify Before Phase | Fallback If Wrong |
|---|---|---|---|
| lwIP resolves `.local` on the robot | Medium-high | Phase 2 | `--restore`; DHCP-reservation fallback per venue |
| No other Pi-side file pins the IP | Medium | Phase 1 (grep) | update that file in Phase 1 |
| Polkit can authorize a non-interactive user unit for NM system profiles | Medium | Phase 4 | sudoers entry for the one helper script |
| App partition has room for the tool | High | Phase 3 | drop a debug string / check diag patch size |
| Upstream reply futures (`register_call_result_future`) can serve the admin route's `wait` | Medium-high (seen in the running container) | Phase 5, first step | report `sent` instead of `saved` for the robot and confirm via her Settings > Wi-Fi |

## Decision Log
| Decision | Alternatives Considered | Rationale | Phase |
|---|---|---|---|
| Name `stackchan-pi.local` | keep `raspberrypi.local` | avoids avahi auto-rename collisions; matches tailnet | 1 |
| Keep `PI_IP` variable name | rename to `PI_HOST` | already accepts hostnames; rename is churn | 1 |
| USB NVS write for `ota_url` | Settings screen, voice | owner's choice; tool exists with backup/restore | 2 |
| Add-only tool, refuse current SSID and full list | plain `AddSsid` | `AddSsid` overwrites passwords and drops the oldest entry | 3 |
| Spool file + user unit + polkit | D-Bus in container | smaller privilege surface; owner chose it | 4 |
| Phone hotspot as anchor at priority −10 | travel router; none | zero entry anywhere; known venues still win | 4, 6 |

---
## Notes
- Follow-ups from Phase 5 review (non-blocking): a 503 from admin-auth misconfig also triggers a wake attempt; a non-OSError in the Pi worker thread would 500 the POST; add a xiaozhi-side log-capture test for the no-password-in-logs rule.
- Follow-up from Phase 3: 4 pre-existing failures (anki-menu/anki-sync with `--no-sync-patch`, perf-diag `--diag` on top of the stream patch) appear only with `NOUS_GIRL_CHECKOUT` set; they fail the same on ba72186.
- Rebased onto ba72186 (camera TLS, committed by the other session) on 2026-12-07; no conflicts. Facts it changed: the dashboard listens on loopback only and is reached via `tailscale serve` at the tailnet HTTPS name, so the "Add WiFi" form is phone-over-tailnet only and docs must not point users to `:8081` on the LAN. `compose.yml` and `install.sh` now carry the stream-TLS mount and `stream-tls.sh` step, so Phase 4 adds alongside them. If `deploy/pi/data/stream-tls/` is ever regenerated, the robot needs `provision_stream_tls.py` again (mention in `docs/travelling.md` recovery).
- `xiaozhi` logs device→server MCP messages at INFO (seen in `docker logs`). The robot reply must not echo the password, and the server→device send path must be checked for logging.
- Uncertainty order: Phases 3 and 4 have no dependencies, so build runs them first, alongside Phase 1. Phase 4 probes polkit on the real Pi early (DW-4.2). Phase 2 proves robot mDNS right after Phase 1. Phase 5 verifies the reply futures before building the UI.
- Phases 1, 2 and 6 wait on the owner (sudo, USB test at the robot, flash go, hotspot password typed into the form).
- The 2026-12-07 collision scan showed `raspberrypi.local` → <PI_LAN_IP> only, with no Docker or tailnet address leaking.
---
## Decided During Build
_Filled by /code-foundations:build — one row per decision an agent made or question it raised:_
| # | Phase | Decision or question | Source | Status |
|---|---|---|---|---|
| 1 | 3 | Check order: invalid_ssid → invalid_password → current_network → saved (update) → list_full | plan edge cases | assumed |
| 2 | 3 | "Current network" = connected AND `WifiManager::GetSsid()` equals the SSID; not connected → nothing is current | default | assumed |
| 3 | 3 | SSID containing NUL is rejected (`invalid_ssid`) | default | assumed |
| 4 | 3 | Tool's own log line has outcome + count only (no SSID, no password); upstream `AddSsid` "compare" line still logs the SSID | plan | assumed |
| 5 | 3 | Accepted risk: `SsidManager` has no lock; a tool call racing a connect-time channel update is not guarded | default | assumed |
| 6 | 3 | Reply `saved` = list size after the call (unchanged size on refusal) | plan contract | assumed |
| 7 | 3 | `MCP_CALL_TOOLS` entry for `self.wifi.add_network` lands in Phase 5 (server side), not Phase 3 | plan scope | assumed |
| 9 | 1 | Live render on the Pi writes only `.config.yaml` (`--out`); `dashboard.env`/`voice.env` untouched so `DOTTY_CSRF_SECRET` is not rotated | discovery | assumed |
| 10 | 1 | `init_env` default `PI_IP` = `socket.gethostname()` short name + `.local`; `detect` hook kept for injected IPs | plan | assumed |
| 11 | 4 | Hotspot anchor: request field `"anchor": true` → autoconnect priority -10 (else 0); non-bool → invalid_request | design (plan allowed) | assumed |
| 12 | 4 | nmcli via `connection edit` stdin script ending `save`/`yes`/`quit`; success decided by read-back (autoconnect, priority, PSK via `-s`), not exit code — `--ask` add fails on trixie (live probe) | live probe | assumed |
| 13 | 4 | Extra refusals (nmcli editor strips/splits): SSID with leading/trailing blanks or CR/LF → invalid_ssid; password with leading/trailing blanks → invalid_password. Phase 5 should mirror them server-side | discovery on Pi | assumed |
| 14 | 4 | Request cap 4 KiB, `id` ≤128 chars; symlinked request.json deleted, not followed; connection name = SSID; JSON parsed with `python3 -I` (no jq on Pi) | default | assumed |
| 15 | 4 | Polkit grants only `settings.modify.system` (it also permits delete; polkit can't split it — helper only adds/updates) | pkaction | assumed |
| 16 | 5 | Dashboard routes `GET`/`POST /ui/pi/wifi`; CSRF via `X-CSRF-Token` header; card in the Robot panel outside the idle-disabled fieldset | plan + codebase | assumed |
| 17 | 5 | Robot offline (404/503) → POST sink `/wake {"seconds":10}`, wait ≤12 s for her connection, retry once, always `/stop`; Kid Mode wake 403 → `not_connected` + "say Hey Jenny" hint. Whether a camera wake opens her WebSocket is unverified on hardware (Phase 6) | design | assumed |
| 18 | 5 | Extra row statuses: `unreachable` (voice server down), `refused:spool_unavailable`, unknown codes → `refused:nmcli_failed` / `refused:device_error` | design | assumed |
| 19 | 5 | Wait-path request ids come from upstream `mcp_client.get_next_id()` so futures can't collide; `wait` only for `MCP_CALL_WAIT_TOOLS` (just `self.wifi.add_network`) | design | assumed |
| 20 | 5 | Dashboard log line is `wifi add: pi=<status> robot=<status>` only (no SSID, no password); compose gains `STACKCHAN_WIFI_DIR=/data/wifi` | design | assumed |
| 21 | 3b | `mdns-cache.patch` caches only `.local` names (others pass to lwIP DNS), one slot, 10-min expiry, invalidate when connect/TLS setup never completes; applied last, full chain required, `--no-mdns-cache-patch` | design | assumed |
| 22 | 3b | Boot OTA check and per-conversation WebSocket stay uncached (upstream esp-network; one lookup each) | design | assumed |
| 8 | 3 | `wifi-add.patch` applies last (after `--diag`); build.sh header kept at 21 lines (pinned by a test) | discovery | assumed |
---
## Execution Log
_To be filled during /code-foundations:build_

### Phase 3: Firmware tool `self.wifi.add_network` (Gate: Standard, security-sensitive)
- [x] BUILD: Discovery + design + implementation (stub → implement → validate) complete
- [x] REVIEW: Verification passed
- [x] Committed
Commit: 2d00dc7
Summary: `wifi-add.patch` adds the add-only MCP tool `self.wifi.add_network {ssid,password}` → `{"ok","saved","error"?}` (refuses current_network/list_full/invalid_*; never logs the password); image `~/stackchan-fw-build/out/jenny-wifi-run1` built (SHA256SUMS sha 6f62ae06…, app partition 4.83% free), not flashed; `MCP_CALL_TOOLS` entry still to come in Phase 5.

### Phase 1: Pi name + server address (Gate: Minimal)
- [x] BUILD: implementation (stub → implement → validate) complete
- [x] REVIEW: DEFERRED — batch pending (tests green at commit)
- [x] Committed
Commit: (this commit)
Summary: Pi renamed to `stackchan-pi` (owner) and the live server now hands out only `stackchan-pi.local` (`websocket` + `vision_explain`; backups `*.bak-20261207` on the Pi); `init_env` defaults `PI_IP` to `<hostname>.local`. Note for Phase 6: render only `--out` live, or pass the existing `dashboard.env`, so the CSRF secret is not rotated.

### Phase 4: Pi WiFi host helper (Gate: Standard, security-sensitive)
- [x] BUILD: Discovery + design + implementation complete (1 fix round: real nmcli rejected `--ask`; switched to `connection edit` stdin script + read-back)
- [x] REVIEW: Verification passed
- [x] Committed
Commit: (this commit)
Summary: `deploy/pi/wifi-helper.sh` (user unit `stackchan-pi-wifi`, created by install.sh) turns `data/wifi/request.json {id,ssid,password,anchor?}` into a saved NM profile (anchor → priority -10) and writes `result.json {id,ok,error?}`; polkit rule installed on the Pi by the owner; live-probed add/update OK without sudo; dashboard mounts `./data/wifi:/data/wifi`. Helper staged on the Pi but not yet installed as a unit (Phase 6 deploys).

### Phase 5: Dashboard "Add WiFi" form (Gate: Standard, security-sensitive)
- [x] BUILD: Discovery + design + implementation complete
- [x] REVIEW: Verification passed
- [x] Committed
Commit: (this commit)
Summary: `/ui/pi/wifi` card validates once (shared vectors + helper's extra rules), writes the 0600 spool request for the Pi helper and calls `self.wifi.add_network` on the robot through `/xiaozhi/admin/mcp-call` with new `wait: true` (upstream reply futures, 5 s), waking an idle robot via the camera wake path once; shows one result row per device; nothing deployed to the Pi yet (Phase 6).

### Phase 2: Robot address over USB (Gate: Minimal, security-sensitive)
- [x] BUILD: ops run by the orchestrator with the existing `deploy/robot/set_ota_url.py` (owner's go 2026-12-08)
- [x] REVIEW: see review file (blocking)
- [x] Committed
Commit: (this commit)
Evidence: backup `~/stackchan-robot-backup/20261208-004715` (dir 700, files 600; holds WiFi passwords, stays local). `--plan` diff: exactly one key changed (`wifi.ota_url` 'http://<old IP>:8003/xiaozhi/ota/' → 'http://stackchan-pi.local:8003/xiaozhi/ota/'), `hg.stream_ca` and every other key unchanged. `--write`: "NVS written and verified byte-for-byte" (00:47:43). Server log 00:48:36: OTA request from her device id, WebSocket config + apps key issued → she resolved `stackchan-pi.local` herself. Owner home test: voice PASS; Camera app starts and streams PASS, but streams broke off after 7-14 s (3.3-3.9 fps) vs 4.6-4.9 fps steady with the IP; LAN capture: she re-queries mDNS every ~12 s → fix tracked as DW-3.4 (Phase 3 follow-up, image jenny-wifi-run2). Undo: `set_ota_url.py --restore ~/stackchan-robot-backup/20261208-004715`.
Summary: robot `ota_url` is `http://stackchan-pi.local:8003/xiaozhi/ota/` and she connects by name (voice verified); camera stream stability depends on DW-3.4's resolver cache.

### Phase 3b: robot `.local` address cache (DW-3.4, Gate: Standard, blocking review)
- [x] BUILD  - [x] REVIEW: pass  - [x] Committed
Commit: (this commit)
Summary: `mdns-cache.patch` makes her timer/apps polls and camera stream resolve `stackchan-pi.local` once (10 min, re-resolve on connect failure) instead of an mDNS query every ~12 s; image `jenny-wifi-run2` (SHA256SUMS 5ec7c200…, 4.80% app free). Note: decision #8's "after --diag" does not hold on the full chain (`--diag` already fails there on the base commit; follow-up).
- Batch review 1 (phases 1-2, 2026-12-08): Phase 2 PASS; Phase 1 FAIL on the invalid-hostname edge case, fix forward in progress.
- Flash 2026-12-08 01:25 (owner's go): `flash_firmware.py --update --backup-now` with jenny-wifi-run2 (SUMS 5ec7c200…), app written + verified, NVS/otadata/phy_init byte-identical; backup `~/stackchan-robot-backup/20261208-012502` (sha256 fd393a1c…). She reached the Pi by name 9 s later. mDNS capture: 1 query in 60 s (was 5 per 60 s).
- Phase 1 fix-forward (batch review 1 issue): `default_address()` validates the short hostname as an RFC 1123 label; invalid → detected IPv4; neither → clear `ConfigError`, `--init-env` exits 2 without writing `.env`.
- Batch review 2 (2026-12-08; P1 fix 00e13eb + P7 docs 6c11b45): P1 PASS, docs accuracy PASS, DW-7.2 FAIL (real SSID + LAN IPs in build notes/tests) → fixed forward (placeholders, RFC 5737 test addresses). Covered by batch review (phases 1, 2, 7). Follow-ups: `wifi-polkit.rules` hard-codes the Pi user; Kid Mode wake block undocumented.
- Phase 6 run 2026-12-08 01:38-01:39 (owner): hotspot submit 1 → pi=saved robot=not_connected (the camera wake did not open her WebSocket; decision #17 resolved: say "Hey Jenny" first). Submit 2, 3 s after she connected → robot=not_supported: her tools/list arrives in pages and is_advertised judged the partial list. Fix: advertised_tools returns None until mcp_client.ready; deployed to the Pi 2026-12-08.
- Sibling fix (review-2 finding): receiveAudioHandle._advertised_tools had the same partial-list flaw (dropped calls; toggle sync could give up for the session); same ready guard, test added, full gate green (2877 + 317 passed), deployed 2026-12-08. Phase 5 review-2: PASS.
- DW-6.1 evidence (2026-12-08): flash verified app sha c0106e9e… = SHA256SUMS (5ec7c200…); server log 01:39:16 tools/list continues at `self.wifi.add_network` (advertised); owner voice turn 01:39:15; camera 01:36:22-01:37:10 220 frames 4.5 fps "stopped from the Pi" (pre-fix runs broke off at 7-14 s). DW-6.5 non-physical half: robot ota_url = stackchan-pi.local (set_ota_url write, byte-verified); Pi live config 0 × 192.168 (batch review 1); branch files free of real IPs/SSIDs (5174b55). Remaining for the owner (deferred to 2026-12-09 at their request): DW-6.2, 6.3, 6.4, 6.6 and the reboot half of 6.5.

### Phase 8 (added 2026-12-08, owner request): Robot health card
**Gate:** Standard | **Security-sensitive:** yes (untrusted LAN header parsed by the server) | **Model:** sonnet | **Depends on:** Phase 3b
**Goal:** the dashboard shows the robot's RAM, battery, WiFi signal, chip temperature, uptime and last-seen beside the Pi health card, fed by her existing ~5-12 s focus-timer check-in (no new connection, no new mDNS lookup).
**Done when:**
- [x] DW-8.1: firmware patch `robot-status.patch` adds one compact status header to the focus-timer GET (internal SRAM free + min-ever, PSRAM free, battery %/charging, RSSI dBm, chip °C, uptime s); host-tested pure encoder; image `jenny-status-run1` builds with app free ≥ 2%
- [x] DW-8.2: the Pi parses the header strictly (length cap, known keys, integer ranges; anything else ignored, never raises, never logged raw) and keeps the latest report per device in memory with its receive time; an admin-authenticated read route returns it
- [x] DW-8.3: dashboard "Robot health" card next to the Pi health card (same refresh style) shows the values, "last seen N s ago", and "offline" when older than 60 s / none yet; tests cover parse vectors, staleness and the card render

- Phase 8 BUILD + blocking REVIEW PASS (2026-12-08). Image jenny-status-run1 SUMS 981d9af9…, xiaozhi.bin bf2a31fe…, 4.74% app free. Battery omitted (Axp2101 ReadReg uses ESP_ERROR_CHECK: an I2C timeout would reboot her from the timer task; owner decision). Temperature from esp tsens. Review notes: with no Device-Id allowlist, 8+ invented ids can evict her report; spoofing matches the poll's existing trust level.
- Phase 8 deployed 2026-12-08 02:49 (Pi backup ~/stackchan-deploy-backup/20261208-024935; admin route 200 with token, 401 without). Flash 02:58 (owner go): jenny-status-run1 app bf2a31fe… verified, settings byte-identical, backup ~/stackchan-robot-backup/20261208-025749. First report 30 s after boot: internal 73635 B free (min 39812), PSRAM 4694068, RSSI -72, 61 °C, up 30 s. DW-8.1-8.3 done.
- DW-6.6 PASS 2026-12-08: owner power-cycled the Pi (shutdown, unplug/replug); new boot_id 415b03ea…, online 15:17. Boot check 15:20 (3 min, nobody logged in): docker/tailscaled/avahi/NetworkManager active; hermes-gateway-stackchan, stackchan-pi-health, stackchan-pi-wifi active+enabled, linger yes; both containers healthy; tailscale serve up; OTA hands out ws://stackchan-pi.local:8000/xiaozhi/v1/; mDNS resolves; robot reconnected unaided (robot-status report age 2 s, internal 64539 B free). Note: no RTC sync at power-on, clock stepped ~50 min forward during boot (container "Up" times read long).
- DW-6.2/6.4 run 2026-12-08 15:27-15:28 (owner): hotspot already on the Pi since 01:39 (priority -10). Home 2.4 GHz SSID submitted twice: robot refused:current_network (robot half of DW-6.4 PASS); Pi saved it as a new profile because the Pi is on the home 5 GHz SSID (different name) — not a defect, the DW-6.4 "both refuse" expectation assumes a shared SSID. Robot still lacks the hotspot (first submit she was idle → not_connected).
- DW-6.2 PASS 2026-12-08 15:57: hotspot (owner renamed it to an ASCII name after two submits stored a straight apostrophe while the phone broadcast a curly U+2019 one) saved on both: pi=saved robot=saved; Pi profile SSID bytes match the on-air SSID (workstation scan), priority -10. Stale straight-apostrophe Pi profile deleted. Doc follow-up: warn that the network name must match exactly (iPhone names use a curly apostrophe; easiest is an apostrophe-free phone name).
- DW-6.4 PASS 2026-12-08: robot refused her own network live (15:28, refused:current_network); Pi helper refused its own active network (5 GHz SSID) with a dummy password via the spool, profiles unchanged, request file removed. Saving non-current networks left both connected (Pi stayed on 5 GHz through 4 saves; robot status reports continued). Note: the two devices can be on different SSIDs of one dual-band router, so "refused on both" holds per device, not per submit. travelling.md gains the exact-name / curly-apostrophe warning.
