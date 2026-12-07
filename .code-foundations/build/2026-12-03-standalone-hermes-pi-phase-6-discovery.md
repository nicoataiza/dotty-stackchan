# Discovery + Design: Phase 6 - Dotty dashboard on the Pi (with Hermes memory management)

## Files Found
- `bridge.py` (1148 lines, dashboard-only since #111), `bridge/dashboard.py` (2264), `bridge/csrf.py`, templates, assets, `bridge/Dockerfile` (non-Pi image).
- `deploy/pi/{compose.yml,install.sh,render_config.py,verify.py,.env.example,README.md}`, gitignored `deploy/pi/data/`.
- `custom-providers/xiaozhi-patches/http_server.py` (admin routes + stock `VisionHandler`), `hermes-mcp/robot` (`call("robot_lights"|"robot_look")`), `hermes-mcp/voice` (Hermes memory format).
- Pi: `~/.hermes/profiles/stackchan/{memories,logs/agent.log,state.db}`, `/sys` hwmon (cpu_thermal, pwmfan fan1_input, rpi_volt), `vcgencmd get_throttled` (host only, `/dev/vcio` root-only).

## Current State
- `bridge.py` import has no hard dotty-behaviour dependency: perception getters call `DOTTY_BEHAVIOUR_URL` (default `localhost:8090`) through `_dotty_behaviour_get`, which logs a WARNING per failed fetch and falls back to `{}`/`[]`. Startup: a one-shot toggle resync (`set-toggle` on the robot), `/admin/*` (localhost-only, `/admin/safety` rewrites bridge.py source), `/api/voice/*`.
- Auth is opt-in (`DOTTY_DASHBOARD_USER/PASS`); `compare_digest` on `str` raises TypeError on non-ASCII (500).
- The stock `VisionHandler.handle_post` needs a configured VLLM module and otherwise answers `success:false`; the Pi has none, so nothing keeps the robot's photo (decision #29).
- `HermesVoiceLLM` reads `DOTTY_KID_MODE_STATE` (default `/var/lib/dotty-bridge/state/kid-mode`), not mounted on the Pi (#35).
- Hermes `agent.log` has `conversation turn: session=stackchan-... msg='...'` lines (user text, not reply text). `state.db` is WAL: cannot be bind-mounted read-only safely.
- Hermes memory dir is mode 700 uid 1000 (`MEMORY.md` absent until first write; `USER.md` present); memory tool re-reads under `flock(<file>.lock)`, dedups entries, scans entries for injection at load.

## Gaps
1. The voice tool `take_photo` (Phase 3) expects the sink to answer JSON `{"description"}` on a single GET; the robot tool (Phase 4) and decision #29 expect 204-then-image-bytes. The sink follows #29. Voice `take_photo` (`hermes-mcp/voice`, out of this phase's scope) will say "I can't see anything fresh" until it reuses the robot tool's fetch+describe. Reported for Phase 7/8.
2. No backend for perception / smart mode / state / story / dance / mood on stock firmware: the Pi page does not include those cards.
3. `vcgencmd` is not usable from an unprivileged container: throttle flags need a tiny host helper (user unit writing a file).

## Code Standards
`docs/code-standards.md`: typed errors at boundaries, side effects best-effort with a log line, `from __future__ import annotations`, container-only imports guarded with a dev fallback, pytest/unittest, new code dirs in `[tool.coverage.run].source` (`bridge` already is), xiaozhi patches keep upstream structure (E402 allowed).

## Test Infrastructure
pytest running unittest/pytest-style tests; bridge tests load `bridge.py` by path with temp state files and TestClient (`tests/test_dashboard_*.py`); xiaozhi patches loaded with `MagicMock` core stubs (`tests/test_admin_auth_middleware.py`). Gate `make check` (ruff E,F + combined coverage >= 85 floor set by Phase 5).

## DW Verification

| DW-ID | Done-When Item | Status | Test Cases |
|-------|---------------|--------|------------|
| DW-6.1 | `/ui` 401 without/wrong creds, 200 right; container refuses to start without a password | COVERED | `test_DW_6_1_*` (TestClient 401/401/200, non-ASCII creds, lockout), `require_login` refusal table, `docker compose run` on the Pi |
| DW-6.2 | memory card shows entries and used/cap matching disk | COVERED | `test_DW_6_2_*` list() numbers vs file bytes, card render, live curl on the Pi |
| DW-6.3 | edit/delete round-trip, Hermes still loads, concurrent change refused | COVERED | `test_DW_6_3_*`: edit/delete, hash conflict, voice-tools `_MemoryFile` reads the result, flock held by a competing writer, live Hermes `memory` read-back |
| DW-6.4 | Compress backs up, reduces or keeps size, diff; Restore byte-equal | COVERED | `test_DW_6_4_*` with a fake Hermes HTTP server that edits the file; Hermes-down leaves file; grew -> reverted; restore byte-equal + safety backup; keep 20 |
| DW-6.5 | status, say, play song, take photo, head/LED against fake device and live server | COVERED | `test_DW_6_5_*` fake admin server; live: status/say/head via the Pi dashboard (robot connected) |
| DW-6.6 | Dotty-only cards hidden; no server errors in log | COVERED | `test_DW_6_6_*` page has no perception/state/smart/story/dance/mood markers, no ERROR/Traceback/WARNING in captured log while every partial is fetched; live container log |
| DW-6.7 | Pi health card: temp, throttle flags, fan, RAM, swap | COVERED | `test_DW_6_7_*` decode table, fan 0/absent -> n/a, stale helper; live card |
| DW-6.9 | Nous-Girl avatar when present else Dotty icon; `git ls-files` has no tribute art | COVERED | `test_DW_6_9_*` avatar route both ways + `git ls-files` scan; art copied only to gitignored `deploy/pi/data/avatar` |
| DW-6.8 | idle RAM < 3 GB total; dashboard < 200 MB | COVERED | live `free`/`docker stats` figures |

**All items COVERED:** YES (9/9)

## Design Decisions (design-it-twice)

**Memory manager** (`bridge/hermes_memory.py`): (A) functions over paths, (B) one `HermesMemory` class owning dir, backups, caps and the Hermes client, (C) reuse `stackchan_voice.tools._MemoryFile`. Chosen B: the interface is five verbs from the plan's Produces (`list`, `edit`, `delete`, `compress`, `restore`) plus `backups`; the format, locking, hash CAS, caps and backup retention stay inside. C rejected (private API, no replace/CAS, would drag `hermes-mcp` into the image); a cross-compat test pins the `§` format against `stackchan_voice.tools` so the two cannot drift. Expected hash = sha256 of the raw file bytes, checked under the `flock`.

**Photo sink**: (A) files in a shared data dir served by the dashboard, (B) in-memory latest photo inside xiaozhi, served on a loopback-only route. Chosen B (`xiaozhi-patches/vision_sink.py`): Hermes' `robot_what_do_you_see` then works without the dashboard running, nothing is written to disk (a room photo never persists; no chown/uid problems), and the dashboard fetches the same route over loopback so the store's layout has one owner. Route `/mcp/vision/latest` is outside `/xiaozhi/admin/` (the robot tool sends no token) and refuses any non-loopback peer. Trade-off: lost on xiaozhi restart (204 until the next photo).

**Dashboard shape**: (A) conditionals inside the 681-line `dashboard.html`, (B) a separate Pi page plus a Pi router. Chosen B: `DOTTY_DASHBOARD_PROFILE=pi` renders `dashboard_pi.html` (same head, CSRF, htmx, header, kid/say/songs partials) and mounts `bridge/pi_dashboard.py` (`/ui/pi/*`: robot actions, memory manager, health, voice turns, photo, avatar, tools, active-tool hook). Non-Pi pages and routes are unchanged. In the Pi profile `bridge.py` also skips the startup toggle resync, `/admin/*` and `/api/voice/*`, and never calls dotty-behaviour.

**Health**: container reads `/sys` + `/proc/meminfo` live; throttle flags come from a host helper (`deploy/pi/pi-health.sh`, user unit) writing `data/health/throttled`; stale/absent -> "n/a". No docker socket, no privileged, no device mapping.

**Voice turns**: `logs/` of the Hermes profile mounted read-only; the dashboard parses the tail of `agent.log` for `stackchan-*` sessions (what was heard + latency; replies are not logged by Hermes).

**Container hardening**: uid 1000 (so Hermes-owned files stay readable by Hermes), `read_only`, `cap_drop: ALL`, `no-new-privileges`, tmpfs `/tmp`, compose profile `dashboard` so `docker compose up -d` never starts it without credentials.

## Prerequisites
- [x] Required files exist (or will be created)
- [x] Dependencies available (docker 29, compose 5.8, Pi arm64)
- [x] Hermes API reachable at 127.0.0.1:8650 for Compress

## Recommendation
BUILD.

## Out-of-scope edits (extended scope granted by the dispatch)
`custom-providers/xiaozhi-patches/**` (vision sink + http_server.py), `hermes-profile/**` (`DOTTY_VISION_LATEST_URL` in the profile env), `tests/test_vision_sink*.py`. Also touched with reason: `pyproject.toml`/`.gitignore` only if needed (listed in the report).
