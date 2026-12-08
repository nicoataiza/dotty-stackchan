// Host-side test of voice-tls.patch's hg_mqtt_tls_logic.h: which transport her MQTT (voice control) link uses.
// g++ -std=c++17 -I<core-s3 headers>. AI-drafted (Claude Opus 5.5); human review pending.
#include "hg_mqtt_tls_logic.h"

#include <cstdio>

using namespace hg_mqtt_tls;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

int main() {
    CHECK(Choose(8883, true) == Transport::kPinned);       // the Pi asked for TLS and she holds its certificate
    CHECK(Choose(8883, false) == Transport::kPublicCa);    // upstream behaviour: never silently plain on 8883
    CHECK(Choose(1883, true) == Transport::kPlain);        // the Pi did not ask for TLS: unchanged
    CHECK(Choose(1883, false) == Transport::kPlain);
    CHECK(Choose(0, true) == Transport::kPlain && Choose(-1, true) == Transport::kPlain && Choose(65535, true) == Transport::kPlain);
    CHECK(kTlsPort == 8883);
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
