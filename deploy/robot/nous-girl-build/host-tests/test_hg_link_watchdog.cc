// Host-side test of hg_link_watchdog_logic.h (link-resilience.patch): g++ -std=c++17 -I<core-s3 headers>.
// AI-drafted (Claude Opus 5.5); human review pending.
#include "hg_link_watchdog_logic.h"

#include <cstdio>

using namespace hg_link;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static int WindowsUntilReconnect(Watch& w) {
    for (int i = 1; i <= 100; ++i) {
        if (w.Step(true, 0) == Action::kReconnect) return i;
    }
    return -1;
}

static void TestDeadLinkAfterProvenGatewayReconnectsAfterOneMinute() {
    Watch w;
    CHECK(w.Step(true, 3) == Action::kNone && w.proven());
    CHECK(WindowsUntilReconnect(w) == kDeadWindows);
    CHECK(kDeadWindows * kCheckEveryMs == 60000);
}

static void TestGatewayThatNeverAnsweredNeverTriggers() {
    Watch w;                                   // a venue router that ignores pings
    CHECK(WindowsUntilReconnect(w) == -1);
}

static void TestOneReplyResetsTheCount() {
    Watch w;
    w.Step(true, 1);
    for (int i = 0; i < kDeadWindows - 1; ++i) CHECK(w.Step(true, 0) == Action::kNone);
    CHECK(w.Step(true, 1) == Action::kNone && w.dead_windows() == 0);    // a burst, not a dead link
    CHECK(WindowsUntilReconnect(w) == kDeadWindows);
}

static void TestAtMostOneForcedReconnectUntilTheGatewayAnswersAgain() {
    Watch w;
    w.Step(true, 1);
    CHECK(WindowsUntilReconnect(w) == kDeadWindows);
    CHECK(!w.proven());
    CHECK(WindowsUntilReconnect(w) == -1);     // still dead after reconnecting: leave the driver to it
    w.Step(true, 2);
    CHECK(WindowsUntilReconnect(w) == kDeadWindows);
}

static void TestDisconnectedResetsEverything() {
    Watch w;
    w.Step(true, 1);
    for (int i = 0; i < kDeadWindows - 1; ++i) w.Step(true, 0);
    CHECK(w.Step(false, 0) == Action::kNone && !w.proven() && w.dead_windows() == 0);
    CHECK(WindowsUntilReconnect(w) == -1);     // the new connection has not proven its gateway yet
}

int main() {
    TestDeadLinkAfterProvenGatewayReconnectsAfterOneMinute();
    TestGatewayThatNeverAnsweredNeverTriggers();
    TestOneReplyResetsTheCount();
    TestAtMostOneForcedReconnectUntilTheGatewayAnswersAgain();
    TestDisconnectedResetsEverything();
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
