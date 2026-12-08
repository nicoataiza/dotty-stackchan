// Host-side test of i2c-no-abort.patch's i2c_retry_logic.h. g++ -std=c++17 -I<boards/common>.
// AI-drafted (Claude Opus 5.5); human review pending.
#include "i2c_retry_logic.h"

#include <cstdio>

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

int main() {
    int calls = 0, used = 0;
    CHECK(i2c_retry::WithRetry([&] { ++calls; return 0; }, &used) == 0 && calls == 1 && used == 1);   // fine: one try
    calls = 0;
    CHECK(i2c_retry::WithRetry([&] { return ++calls < 3 ? 263 : 0; }, &used) == 0 && calls == 3 && used == 3);  // 3rd ok
    calls = 0;
    CHECK(i2c_retry::WithRetry([&] { ++calls; return 263; }, &used) == 263 && calls == i2c_retry::kAttempts);   // gives up
    CHECK(i2c_retry::WithRetry([] { return 0; }) == 0);                                                        // no out-param
    CHECK(i2c_retry::kAttempts >= 2 && i2c_retry::kTimeoutMs >= 100 && i2c_retry::kTimeoutMs * i2c_retry::kAttempts <= 1000);
    CHECK(i2c_retry::ShouldLog(1) && i2c_retry::ShouldLog(5) && !i2c_retry::ShouldLog(6) && !i2c_retry::ShouldLog(99));
    CHECK(i2c_retry::ShouldLog(100) && i2c_retry::ShouldLog(200) && !i2c_retry::ShouldLog(201));
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
