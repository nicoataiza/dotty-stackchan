// Host test of hg_perf_logic.h (pulled out of perf-tune.patch). Build: g++ -std=c++17 -I <dir with the header> test_hg_perf.cc
#include "hg_perf_logic.h"

#include <cstdio>
#include <vector>

static int g_run = 0, g_fail = 0;
#define CHECK(c) do { ++g_run; if (!(c)) { ++g_fail; std::printf("FAIL line %d: %s\n", __LINE__, #c); } } while (0)

using hg_perf::GazeLoopDelayMs;
using hg_perf::kIdleAfterMs;
using hg_perf::kIdleLoopMs;

static void TestThrottle() {
    const int fast = 100;
    CHECK(GazeLoopDelayMs(fast, 0, 5000) == kIdleLoopMs);                       // nobody seen yet: slow
    CHECK(GazeLoopDelayMs(fast, 1000, 1000) == fast);                           // seen just now: fast
    CHECK(GazeLoopDelayMs(fast, 1000, 1000 + kIdleAfterMs - 1) == fast);        // still inside the window
    CHECK(GazeLoopDelayMs(fast, 1000, 1000 + kIdleAfterMs) == kIdleLoopMs);     // window over: slow again
    CHECK(GazeLoopDelayMs(fast, 1000, 1000 + 10 * kIdleAfterMs) == kIdleLoopMs);
    CHECK(GazeLoopDelayMs(fast, -5, 100) == kIdleLoopMs);                       // a bogus stamp is "nobody"
    CHECK(GazeLoopDelayMs(2000, 0, 5000) == 2000);                              // never faster-than-asked: a slower base wins
    CHECK(GazeLoopDelayMs(2000, 1000, 1500) == 2000);
}

static void TestRgb565() {
    // B, G, R, A; the background is black
    const uint8_t px[] = {0xFF, 0x00, 0x00, 0xFF,    // blue
                          0x00, 0xFF, 0x00, 0xFF,    // green
                          0x00, 0x00, 0xFF, 0xFF,    // red
                          0xFF, 0xFF, 0xFF, 0xFF,    // white
                          0x00, 0x00, 0x00, 0xFF};   // black
    uint16_t out[5];
    hg_perf::BgraToRgb565(px, 5, out, 0, 0, 0);
    CHECK(out[0] == 0x001F && out[1] == 0x07E0 && out[2] == 0xF800 && out[3] == 0xFFFF && out[4] == 0x0000);
    // the decoder clears its canvas to alpha 0: such a pixel shows the background, whatever colour bytes it carries
    const uint8_t clear[] = {0x12, 0x34, 0x56, 0x00,   // alpha 0
                             0xFF, 0xFF, 0xFF, 0x80};  // white at half alpha
    hg_perf::BgraToRgb565(clear, 2, out, 0, 0, 0);
    CHECK(out[0] == 0x0000);                          // over black
    CHECK(out[1] == 0x8410);                          // 0x80 per channel: (128 & F8, 128 & FC, 128 >> 3)
    hg_perf::BgraToRgb565(clear, 1, out, 0xFF, 0x00, 0x00);
    CHECK(out[0] == 0xF800);                          // over a red background it is red
    hg_perf::BgraToRgb565(clear, 0, out, 0, 0, 0);    // zero pixels: nothing written, no read
}

static void TestDiffBox() {
    const int w = 8, h = 6;
    std::vector<uint16_t> a(w * h, 0x1234), b = a;
    hg_perf::Box d = hg_perf::DiffBox(a.data(), b.data(), w, h);
    CHECK(d.x2 < d.x1);                                        // identical: empty
    b[2 * w + 3] = 1;
    d = hg_perf::DiffBox(a.data(), b.data(), w, h);
    CHECK(d.x1 == 3 && d.x2 == 3 && d.y1 == 2 && d.y2 == 2);   // one pixel
    b[4 * w + 6] = 2;
    b[3 * w + 1] = 3;
    d = hg_perf::DiffBox(a.data(), b.data(), w, h);
    CHECK(d.x1 == 1 && d.x2 == 6 && d.y1 == 2 && d.y2 == 4);   // the box around all three
    b[0] = 9;
    b[w * h - 1] = 9;
    d = hg_perf::DiffBox(a.data(), b.data(), w, h);
    CHECK(d.x1 == 0 && d.x2 == w - 1 && d.y1 == 0 && d.y2 == h - 1);   // corners: the whole frame
    CHECK(hg_perf::DiffBox(b.data(), a.data(), w, h).x1 == d.x1);       // symmetric
}

int main() {
    TestThrottle();
    TestRgb565();
    TestDiffBox();
    std::printf("%d checks, %d failed\n", g_run, g_fail);
    return g_fail == 0 ? 0 : 1;
}
