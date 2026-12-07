# Discovery + Design: Phase 3b (DW-3.4) - resolve the `.local` server once, reuse the IPv4

## Files Found (users of the NVS `wifi.ota_url` host, configured tree work-wifi1, pristine dj7 + patches)
- `hg_timer_overlay.cc` `Exchange(host, port, request, ...)`: ONE `getaddrinfo(host)` per call. Every robot->Pi plain-HTTP exchange goes through it: `Poll` (focus timer + `cam_req` wake, every 5-12 s), `Send` (timer POST), `DeckSend` (Flashcards list/pick, `FollowSync`). This is the source of the ~12 s mDNS queries.
- `hg_cam_stream.cc` (camera-stream.patch) `Open()`: `esp_tls_conn_new_sync(ep.host ...)`, once per stream; host from `hg_stream::PickEndpoint` (`BaseFromOtaUrl` of `ota_url`), TLS pinned CA + `skip_common_name`, so an IP literal as the connect host is fine.
- `hg_stream_logic.h` / `hg_timer_logic.h`: pure URL parsing only (`BaseFromOtaUrl`, `SplitHttpUrl`, `PickEndpoint`); no resolution. `ReadBaseUrl` only reads NVS.
- `hg_settings.cc`: reads/writes `ota_url` text only. `skin_manager.cc`: stock-skin switching, text only. `hg_meme_overlay.cc` downloads a URL given by the tool call, not the ota host.
- Upstream, out of scope: `ota.cc` (boot OTA check via `CreateHttp`, once at boot) and `protocols/websocket_protocol.cc` (one `Connect(url)` per conversation, URL from the OTA reply `ws://stackchan-pi.local:8000/...`). Both go through the esp-network HTTP/WebSocket clients, which resolve inside the library; caching would need edits deep in upstream code. One multicast query per boot / per conversation is not the regression (voice works). Not cached.
- Host test style: `deploy/robot/nous-girl-build/host-tests/test_hg_*.cc` (CHECK macro, summary line `N/N checks passed`), Python patch test pulls the header out of the patch (`tests/test_wifi_add_patch.py`).

## Current State / Gaps
- No cache anywhere. lwIP (`CONFIG_LWIP_DNS_SUPPORT_MDNS_QUERIES=y`) does not cache mDNS answers.
- `camera-stream.patch` creates `hg_cam_stream.cc`; the cache hunk there needs it. Timer overlay hunk needs the overlay patch. So the new patch needs the full chain (like the mww patches do).
- Code standards (`docs/code-standards.md`): header banner "AI-drafted (Claude Sonnet 5.5); human review pending." on new files; patch must be public-safe (no IPs/paths/MACs).

## DW Verification
| DW-ID | Item | Status | Tests |
|---|---|---|---|
| DW-3.4 | resolve `.local` once, reuse IPv4, re-resolve only after connect failure or long expiry; host tests: hit, expiry, invalidate, IP-literal pass-through; image jenny-wifi-run2 | COVERED | host: `test_hg_host_cache.cc` (hit, expiry boundary, clock-backwards, invalidate, other-host replace, literal/non-.local pass-through, bad-ip rejection, changed flag); python: `tests/test_mdns_cache_patch.py` (files touched, call sites, build.sh switch/order, host test under sanitizers, applies to pristine dj7) ; image build |
**All items COVERED:** YES (1/1; DW-ID count equals the prompt's)

## Design
- `hg_host_cache_logic.h` (pure, no ESP headers): `IsIpv4Literal`, `IsMdnsName` (ends in `.local`, case-insensitive, trailing dot tolerated), class `Cache` (single slot: host, ip, resolved_at_ms). `Lookup(host, now)` -> `kPassThrough` (literal or not `.local`: caller uses the host as is) / `kUseCached` + ip / `kResolve`. `Store(host, ip, now)` -> rejects a non-IPv4-literal or 0.0.0.0 result, returns whether the address changed (drives the one INFO line). `Invalidate(host)` only clears the slot if it is that host. kExpiryMs = 10 min; `now < resolved_at` (clock went backwards) counts as expired.
- Thin wrapper `hg_host_cache.{h,cc}`: `bool Resolve(const std::string& host, std::string* target)`; pass-through gives target=host, true. Miss: `getaddrinfo(AF_INET)` OUTSIDE the mutex (can take seconds), then lock, Store, log INFO "server <host> -> <ip>" only when changed. Resolution failure -> false (caller treats as unreachable; no second blocking attempt). `Invalidate(host)` takes the mutex. `std::mutex` guards the 1 slot (~80 bytes static); no heap beyond two short std::strings.
- Caching only `.local` names: other names go through lwIP's normal DNS (which has its own cache); IP literals untouched. Decision: reversible.
- Call sites: (1) `Exchange`: `Resolve(host)` instead of `getaddrinfo(host)`; the getaddrinfo then runs on the literal (no network); a `connected` flag, `Invalidate(host)` if the connect never completed (connect error, select timeout, SO_ERROR). The Host header keeps the `.local` name (built by callers from `host`, untouched). (2) `hg_cam_stream.cc Open()`: `Resolve(ep.host)` -> connect to the literal; `Invalidate(ep.host)` when `esp_tls_conn_new_sync` fails. Log lines still show the name.
- Patch: NEW `mdns-cache.patch`, applied LAST in build.sh (after wifi-add.patch; --diag does not touch Exchange but last is safest), inside no existing block; requires the full chain (timer, menu, anki, sync, perf, mww, stream) else build.sh exits 2 unless `--no-mdns-cache-patch`. Existing wifi-add apply-matrix tests get `--no-mdns-cache-patch` where they drop patches. build.sh header stays 21 lines (switch added to the usage line, one comment line folded into an existing line).

## Prerequisites
- [x] pristine dj7 checkout, ESP-IDF v6.1 at ~/esp/esp-idf-v6.1 [x] new empty build dir work-wifi2

## Recommendation
BUILD.
