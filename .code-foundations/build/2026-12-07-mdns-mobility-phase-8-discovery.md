# Discovery + Design: Phase 8 - Robot health card

## Files Found
- Firmware (created by earlier patches, read on a prepared full-chain tree): hg_timer_overlay.cc (`Poll` -> `Exchange` -> `BuildRequest(..., SystemInfo::GetMacAddress())`), hg_timer_logic.h (`BuildRequest`), mdns-cache.patch hunks in `Exchange`.
- Server: custom-providers/xiaozhi-patches/robot_apps.py (`SeenRegistry`, `device_ok`), http_server.py (`_dotty_focus_timer` GET, admin middleware, `/xiaozhi/admin/devices`).
- Dashboard: bridge/pi_dashboard.py (`health_card`, `_admin()`), templates/pi/health.html, templates/dashboard_pi.html (`pi-health-card`, hx every 10s).
- Exemplars: mdns-cache.patch + tests/test_mdns_cache_patch.py; tests/test_robot_apps_presence.py; tests/test_dashboard_pi.py fixtures (FakeStack).

## Current State
Robot already polls GET /xiaozhi/apps/focus-timer every 5-12 s with Device-Id; server notes presence in `_dotty_seen` after `device_ok`.

## Gaps / findings
- `Board::GetBatteryLevel` (core-s3) -> Axp2101 `ReadReg` -> `ESP_ERROR_CHECK`: an I2C timeout on the shared bus ABORTS (reboots). Not safe from the timer task every 5 s. Decision: firmware omits `bat`/`chg` (encoder + server + card support them; a later patch can feed them from a non-aborting TryRead path).
- `Board::GetTemperature` is the base stub (false) on core-s3. Use ESP-IDF `temperature_sensor` (esp_driver_tsens is already in main's PRIV_REQUIRES), installed lazily once from the timer task only; failure -> `t` omitted.
- `WifiManager::GetRssi()` takes its own mutex, returns 0 when not connected -> `rssi` omitted when 0.
- heap_caps_* are thread safe.

## Code Standards
docs/code-standards.md section 7 (firmware patch conventions), AI-drafted header line, public-safe patch (no IPs/MACs).

## Test Infrastructure
g++ host tests under host-tests/, pytest patch tests extracting new files from the patch, aiohttp TestClient for server routes, FastAPI TestClient + FakeStack for the dashboard.

## DW Verification
| DW-ID | Done-When Item | Status | Test Cases |
|-------|---------------|--------|------------|
| DW-8.1 | firmware patch robot-status.patch ... host-tested pure encoder; image builds with app free >= 2% | COVERED | host-tests/test_hg_status.cc (via tests/test_robot_status_patch.py::test_DW_8_1_*), patch-applies test, build result |
| DW-8.2 | Pi parses strictly, keeps latest per device, admin read route | COVERED | tests/test_robot_status.py (parse vectors, bounded store, gate, route auth, no raw logging) |
| DW-8.3 | dashboard Robot health card, stale/offline, tests | COVERED | tests/test_dashboard_pi_robot_health.py |

**All items COVERED:** YES

## Design Decisions
1. Header: `X-HG-Status: v=1;if=;im=;pf=;bat=;chg=;rssi=;t=;up=` ints only, <= 160 chars, built in a 160-byte stack buffer. Fields out of range or unreadable are omitted by the encoder.
2. Firmware split: `hg_status_logic.h` (pure encoder + `AddHeader` splice into the request, host-tested), `hg_status.{h,cc}` (ESP-IDF sampling), one-line hook in `Poll` only (not `Send`/anki). `BuildRequest` untouched (existing host tests unaffected).
3. Server: pure `parse_status_header(value) -> dict | None` and `RobotStatusRegistry(clock, max_devices=8)` in robot_apps.py (new section). Whole header rejected on: > 200 chars, missing `v=1`, malformed token, duplicate key, non-integer or out-of-range value of a known key, no known field. Unknown well-formed keys ignored. Storage records only after `device_ok` passes (the existing Device-Id format + allowlist gate); never logs the header.
4. Admin route `GET /xiaozhi/admin/robot-status` (covered by the existing admin middleware, prefix /xiaozhi/admin/): `{"devices":[{"device_id","age_s","report":{...}}]}`.
5. Dashboard: `/ui/pi/robot-health` card in the System panel beside Pi health, same `hx-trigger="load, every 10s"`; offline when none or age > 60 s; values shown only when online.
6. Build slot: after mdns-cache.patch, requires the full chain; switch `--no-robot-status-patch`; note folded into an existing usage line.

## Prerequisites
- [x] files exist; [x] deps (IDF at ~/esp, checkout)

## Recommendation
BUILD
