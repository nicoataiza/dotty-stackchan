# Review: Phase 3b - mdns-cache.patch (DW-3.4)

## Executed Results
- With NOUS_GIRL_CHECKOUT: 3 files, 46 passed, 1 failed. The failure is test_perf_diag_patches.py::test_every_combination_applies_cleanly_to_pristine_dj7[flags2], the `--diag` flag set. The diag-measure.patch hunk on m5stack_core_s3.cc failed, which is the known pre-existing failure and not this item.
- Full gate without the checkout: 317 passed. The log had a coverage INTERNALERROR (.coverage sqlite race), which I read as an artifact of the coverage tooling.
- Host test (header extracted from the patch, g++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined): 68/68 checks passed.
- Built image jenny-wifi-run2: xiaozhi.bin sha256 matches SHA256SUMS (c0106e9e...). The build tree has the patched sources, and the binary contains the "server %s is at" string. The build log reports 5% free app partition (>= 2%).
- Typecheck/lint: none configured for this item (firmware not compiled by me; build log shows a successful ESP-IDF build).

## DW-3.4
PREMISE: robot resolves a .local server host once, reuses the IPv4 for Pi connections (poll, camera stream, any other BaseFromOtaUrl user), re-resolving only after connect failure or long expiry; host tests cover cache hit, expiry, invalidate-on-failure, IP-literal pass-through; image jenny-wifi-run2 includes it.
EVIDENCE: hg_host_cache_logic.h (Cache::Lookup/Store/Invalidate, kExpiryMs = 10 min); hg_host_cache.cc Resolve/Invalidate; hg_timer_overlay.cc:176,214; hg_cam_stream.cc:87-89 (built tree). Host tests TestMissThenHit, TestExpiry, TestInvalidate, TestPassThrough.
TRACE: "stackchan-pi.local" first poll → Lookup=kResolve → getaddrinfo(AF_INET) → Store → connect to IP. Next polls → kUseCached, no lookup. Connect fails → Invalidate → next call resolves. 10 min after the store, Lookup returns kResolve. "192.168.1.5" → kPassThrough, returned as is.
Other BaseFromOtaUrl users: the only consumers are the timer overlay (Exchange covers poll, timer POST and deck/anki calls: lines 223/247/270), the camera stream endpoint (hg_stream_logic.h:125 → Open), and the upstream OTA/WebSocket. The doc 17f states the OTA/WebSocket paths are not cached; mqtt_protocol's gethostbyname is a separate broker, not the Pi server.
VERDICT: PASS

## Edge cases
- Host header keeps the name: Exchange callers build the request from `host` (hg_timer_logic.h:102, hg_anki_logic.h:371, hg_timer_menu_logic.h:53), and the camera RequestHead uses ep.host (hg_cam_stream.cc:178). Only the connect target changes. PASS
- TLS pinning: cfg.cacert_buf and skip_common_name are untouched; only the connect string changes. CA pinning is still applied. PASS
- Thread safety: one std::mutex held only around Lookup, Store and Invalidate. getaddrinfo runs outside the lock (a test checks this). The two-resolvers race is benign. PASS
- Bad resolution: Store validates mDNS name, IPv4 literal and non-0.0.0.0 before touching state, and a failed lookup returns false without Invalidate. TestBadResolverResults shows the old good entry survives. A backwards clock (now < at_ms_) forces kResolve (TestExpiry). PASS
- Literals and non-.local names pass through unchanged (TestPassThrough). PASS
- Logging: one ESP_LOGI, only when `changed`. Footprint is two strings, an int64 and a mutex. App partition 5% free. PASS
- Apply order and switches: applied last, with a full-chain guard that exits 2, and `--no-mdns-cache-patch`. The usage header (`sed -n 2,21p`) includes the switch. The patch applied cleanly to pristine dj7 in the default chain (the mdns apply tests pass). The other tests got the `--no-mdns-cache-patch` flag where they omit patches. PASS

## Test-DW coverage
All DW parts are covered by tests that ran (names carry DW_3_4). Coverage level is not specified in the prompt; the per-DW rule is met. Gaps: none.

## Dead code
None found.

## Correctness dimensions
| Dimension | Status | Evidence |
|---|---|---|
| Concurrency | PASS | mutex-guarded one slot; lookup outside lock |
| Error handling | PASS | failed resolve returns false; failed connect invalidates |
| Resources | PASS | freeaddrinfo on all paths in the wrapper; tls freed by the Link destructor |
| Boundaries | PASS | IPv4 parser tested for 256, leading zero, empty, extra parts; expiry at the exact limit |
| Security | PASS | pinned CA unchanged; resolver output validated |

## Loaded-Skill Criteria
| Skill | Criterion | Status | Evidence |
|---|---|---|---|
| cc-defensive-programming | external input (resolver output) validated at entry | PASS | Store rejects non-IPv4 or 0.0.0.0 |
| cc-defensive-programming | no empty error handling | PASS | failure paths return false and invalidate |
| aposd-verifying-correctness | concurrency, errors, resources, boundaries, security | PASS | see table above |

## Notes (non-blocking)
- The cache is one slot. A second .local host evicts the first, which is fine for one server.
- The patch cannot be checked on hardware; I did not touch the robot.
- Invalidate also fires on a connect timeout when the Pi is simply down. The only effect is one extra lookup.
- The --diag apply-matrix failure is pre-existing.

**Verdict: PASS**
