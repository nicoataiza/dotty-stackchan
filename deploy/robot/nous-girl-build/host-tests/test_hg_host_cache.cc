// Host-side test of hg_host_cache_logic.h (mdns-cache.patch): g++ -std=c++17 -I<core-s3 headers>.
// AI-drafted (Claude Sonnet 5.5); human review pending.
#include "hg_host_cache_logic.h"

#include <cstdio>
#include <string>

using namespace hg_hostcache;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static const char* kHost = "stackchan-pi.local";

static void TestIpv4Literal() {
    CHECK(IsIpv4Literal("192.168.1.104"));
    CHECK(IsIpv4Literal("0.0.0.0"));
    CHECK(IsIpv4Literal("255.255.255.255"));
    CHECK(!IsIpv4Literal("256.1.1.1"));
    CHECK(!IsIpv4Literal("1.2.3"));
    CHECK(!IsIpv4Literal("1.2.3.4.5"));
    CHECK(!IsIpv4Literal("1.2.3."));
    CHECK(!IsIpv4Literal(".1.2.3"));
    CHECK(!IsIpv4Literal("1..2.3"));
    CHECK(!IsIpv4Literal("01.2.3.4"));       // octal reading: refused
    CHECK(!IsIpv4Literal("1.2.3.4a"));
    CHECK(!IsIpv4Literal("1.2.3.1234"));
    CHECK(!IsIpv4Literal(""));
    CHECK(!IsIpv4Literal("stackchan-pi.local"));
}

static void TestMdnsName() {
    CHECK(IsMdnsName("stackchan-pi.local"));
    CHECK(IsMdnsName("STACKCHAN-PI.LOCAL"));
    CHECK(IsMdnsName("stackchan-pi.local."));
    CHECK(IsMdnsName("a.local"));
    CHECK(!IsMdnsName(".local"));
    CHECK(!IsMdnsName("local"));
    CHECK(!IsMdnsName("pi.localhost"));
    CHECK(!IsMdnsName("pi.example.com"));
    CHECK(!IsMdnsName("192.168.1.5"));
    CHECK(!IsMdnsName(""));
}

static void TestPassThrough() {   // IP literal and ordinary names are never cached or rewritten
    Cache c;
    for (const char* h : {"192.168.1.5", "pi.example.com", "localhost", ""}) {
        const Decision d = c.Lookup(h, 0);
        CHECK(d.action == Action::kPassThrough && d.ip.empty());
        bool changed = false;
        CHECK(!c.Store(h, "192.168.1.9", 0, &changed));   // and storing for them is refused
        CHECK(c.Lookup(h, 1).action == Action::kPassThrough);
    }
}

static void TestMissThenHit() {
    Cache c;
    CHECK(c.Lookup(kHost, 1000).action == Action::kResolve);   // empty: resolve
    bool changed = false;
    CHECK(c.Store(kHost, "192.168.1.50", 1000, &changed) && changed);
    const Decision d = c.Lookup(kHost, 1000 + 12000);           // a normal poll, 12 s later: cache hit
    CHECK(d.action == Action::kUseCached && d.ip == "192.168.1.50");
    CHECK(c.Lookup("STACKCHAN-PI.local", 2000).action == Action::kResolve);   // names compare exactly (host text as typed)
}

static void TestExpiry() {
    Cache c;
    bool changed = false;
    c.Store(kHost, "192.168.1.50", 5000, &changed);
    CHECK(c.Lookup(kHost, 5000 + kExpiryMs - 1).action == Action::kUseCached);   // last good millisecond
    CHECK(c.Lookup(kHost, 5000 + kExpiryMs).action == Action::kResolve);         // expired exactly at the limit
    CHECK(c.Lookup(kHost, 5000 + 10 * kExpiryMs).action == Action::kResolve);
    CHECK(c.Lookup(kHost, 4999).action == Action::kResolve);                     // clock went backwards: do not trust it
    // a re-resolve restarts the clock
    CHECK(c.Store(kHost, "192.168.1.50", 5000 + kExpiryMs, &changed) && !changed);
    CHECK(c.Lookup(kHost, 5000 + kExpiryMs + 1).action == Action::kUseCached);
}

static void TestInvalidate() {
    Cache c;
    bool changed = false;
    c.Store(kHost, "192.168.1.50", 0, &changed);
    c.Invalidate("other.local");                                  // another host: no effect
    CHECK(c.Lookup(kHost, 1).action == Action::kUseCached);
    c.Invalidate("192.168.1.50");                                 // a literal is not a key either
    CHECK(c.Lookup(kHost, 1).action == Action::kUseCached);
    c.Invalidate(kHost);                                          // connect failed
    CHECK(c.Lookup(kHost, 2).action == Action::kResolve);
    c.Invalidate(kHost);                                          // twice is harmless
    CHECK(c.Lookup(kHost, 3).action == Action::kResolve);
    CHECK(c.Store(kHost, "192.168.1.50", 3, &changed) && changed);   // same address again after an invalidate still logs once
    CHECK(c.Lookup(kHost, 4).action == Action::kUseCached);
}

static void TestChangedFlag() {   // drives the single INFO line: only when host -> ip really changes
    Cache c;
    bool changed = false;
    CHECK(c.Store(kHost, "192.168.1.50", 0, &changed) && changed);        // first
    CHECK(c.Store(kHost, "192.168.1.50", 100, &changed) && !changed);     // same
    CHECK(c.Store(kHost, "10.0.0.7", 200, &changed) && changed);          // the Pi moved
    CHECK(c.Lookup(kHost, 300).ip == "10.0.0.7");
    CHECK(c.Store("other.local", "10.0.0.8", 400, &changed) && changed);  // a different host replaces the slot
    CHECK(c.Lookup(kHost, 401).action == Action::kResolve);
    CHECK(c.Lookup("other.local", 401).ip == "10.0.0.8");
}

static void TestBadResolverResults() {   // never cache garbage; an earlier good entry survives
    Cache c;
    bool changed = false;
    c.Store(kHost, "192.168.1.50", 0, &changed);
    for (const char* bad : {"", "0.0.0.0", "999.1.1.1", "fe80::1", "stackchan-pi.local", "1.2.3"}) {
        CHECK(!c.Store(kHost, bad, 10, &changed));
    }
    CHECK(c.Lookup(kHost, 20).ip == "192.168.1.50");
    Cache e;
    CHECK(!e.Store(kHost, "0.0.0.0", 0, &changed));
    CHECK(e.Lookup(kHost, 0).action == Action::kResolve);
}

int main() {
    TestIpv4Literal();
    TestMdnsName();
    TestPassThrough();
    TestMissThenHit();
    TestExpiry();
    TestInvalidate();
    TestChangedFlag();
    TestBadResolverResults();
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
