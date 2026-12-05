// Host test of hg_mww_logic.h (pulled out of mww-engine.patch). Build: g++ -std=c++17 -I <dir with the header> test_hg_mww.cc
// AI-drafted (Claude Opus 5.5); human review pending.
#include "hg_mww_logic.h"

#include <cstdio>
#include <limits>

using namespace hg_mww;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static Config Cfg(float cut = 0.97f, int win = 5, size_t arena = 26080, int step = 10) {
    Config c; c.probability_cutoff = cut; c.sliding_window_size = win; c.tensor_arena_size = arena; c.feature_step_size = step; return c;
}

static void TestValidConfig() {
    CHECK(ValidConfig(Cfg()));
    CHECK(ValidConfig(Cfg(0.5f, 1, kMinArena)) && ValidConfig(Cfg(0.99f, kMaxWindow, kMaxArena)));
    CHECK(!ValidConfig(Cfg(0.0f)) && !ValidConfig(Cfg(1.0f)) && !ValidConfig(Cfg(-0.1f)) && !ValidConfig(Cfg(1.5f)));
    CHECK(!ValidConfig(Cfg(std::numeric_limits<float>::quiet_NaN())) && !ValidConfig(Cfg(std::numeric_limits<float>::infinity())));
    CHECK(!ValidConfig(Cfg(0.9f, 0)) && !ValidConfig(Cfg(0.9f, -3)) && !ValidConfig(Cfg(0.9f, kMaxWindow + 1)));
    CHECK(!ValidConfig(Cfg(0.9f, 5, kMinArena - 1)) && !ValidConfig(Cfg(0.9f, 5, kMaxArena + 1)) && !ValidConfig(Cfg(0.9f, 5, 0)));
    CHECK(!ValidConfig(Cfg(0.9f, 5, 26080, 20)) && !ValidConfig(Cfg(0.9f, 5, 26080, 0)));
}

static void TestQuantize() {
    // A typical microWakeWord input tensor: scale 0.1019608, zero point -128.
    const float s = 0.1019608f; const int zp = -128;
    CHECK(QuantizeFeature(0, s, zp) == -128);
    CHECK(QuantizeFeature(666, s, zp) == static_cast<int8_t>(std::lround(666 * kFeatureScale / s) - 128));   // mid range
    CHECK(QuantizeFeature(65535, s, zp) == 127);                                                               // clamps high
    CHECK(QuantizeFeature(100, 0.0f, zp) == -128 && QuantizeFeature(100, -1.0f, zp) == -128);                  // bad scale
    CHECK(QuantizeFeature(100, std::numeric_limits<float>::quiet_NaN(), zp) == -128);
    CHECK(QuantizeFeature(0, 1.0f, 200) == 127 && QuantizeFeature(65535, 1.0f, -5000) == -128);               // clamps both ways
}

static void TestDetectorFiresOnSustainedHigh() {
    Detector d(Cfg(0.97f, 5), 0, 0);
    // threshold: mean > 0.97*255 = 247.35 -> sum > 247*5=1235 (lround(247.35)=247)
    for (int i = 0; i < 4; ++i) CHECK(!d.Push(255));   // window not full yet
    CHECK(d.Push(255));                                 // 5th completes the wake
}

static void TestDetectorBoundary() {
    Detector below(Cfg(0.97f, 5), 0, 0);
    for (int i = 0; i < 20; ++i) CHECK(!below.Push(247));   // mean exactly at the integer threshold: not above
    Detector above(Cfg(0.97f, 5), 0, 0);
    bool fired = false;
    for (int i = 0; i < 5; ++i) fired = above.Push(248) || fired;
    CHECK(fired);
}

static void TestDetectorSpikeIsSmoothed() {
    Detector d(Cfg(0.97f, 5), 0, 0);
    for (int i = 0; i < 10; ++i) CHECK(!d.Push(0));
    CHECK(!d.Push(255));                 // a single spike is not a wake
    for (int i = 0; i < 4; ++i) CHECK(!d.Push(0));
}

static void TestWarmupAndRefractory() {
    Detector d(Cfg(0.5f, 2), 3, 4);
    CHECK(!d.Push(255) && !d.Push(255) && !d.Push(255));   // warm-up ignores 3
    CHECK(!d.Push(255));
    CHECK(d.Push(255));                                      // wake
    for (int i = 0; i < 4; ++i) CHECK(!d.Push(255));         // refractory
    CHECK(!d.Push(255));                                     // window refilling
    CHECK(d.Push(255));                                      // second wake only after refractory + full window
    d.Reset();
    CHECK(!d.Push(255) && !d.Push(255) && !d.Push(255) && !d.Push(255));   // reset re-arms warm-up
    CHECK(d.Push(255));
}

static void TestDetectorClampsBadWindow() {
    Detector small(Cfg(0.5f, 0), 0, 0);       // invalid window clamps to 1
    CHECK(small.Push(200));
    Detector big(Cfg(0.5f, 1000), 0, 0);      // clamps to kMaxWindow
    bool fired = false;
    for (int i = 0; i < kMaxWindow - 1; ++i) fired = big.Push(255) || fired;
    CHECK(!fired && big.Push(255));
    Detector neg(Cfg(0.5f, 2), -5, -5);       // negative warm-up/refractory treated as 0
    CHECK(!neg.Push(255) && neg.Push(255));
}

static void TestMean() {
    Detector d(Cfg(0.99f, 4), 0, 0);
    CHECK(d.Mean() == 0);
    d.Push(100); d.Push(200);
    CHECK(d.Mean() == 150);
}

static void TestSensitivity() {
    CHECK(std::fabs(CutoffForSensitivity(0.90f, 1) - 0.90f) < 1e-6f);
    CHECK(std::fabs(CutoffForSensitivity(0.90f, 0) - 0.95f) < 1e-6f);    // low: stricter
    CHECK(std::fabs(CutoffForSensitivity(0.90f, 2) - 0.80f) < 1e-6f);    // high: easier
    CHECK(std::fabs(CutoffForSensitivity(0.55f, 2) - 0.50f) < 1e-6f);    // floor 0.50
    CHECK(std::fabs(CutoffForSensitivity(0.40f, 2) - 0.40f) < 1e-6f);    // never raised by "high"
    CHECK(std::fabs(CutoffForSensitivity(0.90f, 7) - 0.90f) < 1e-6f && std::fabs(CutoffForSensitivity(0.90f, -1) - 0.90f) < 1e-6f);
    Config c = Cfg(0.97f); c.probability_cutoff = CutoffForSensitivity(0.97f, 0);
    CHECK(ValidConfig(c));                                                 // stays below 1.0
}

int main() {
    TestSensitivity();
    TestValidConfig();
    TestQuantize();
    TestDetectorFiresOnSustainedHigh();
    TestDetectorBoundary();
    TestDetectorSpikeIsSmoothed();
    TestWarmupAndRefractory();
    TestDetectorClampsBadWindow();
    TestMean();
    std::printf("%d checks, %d failed\n", g_run, g_fail);
    return g_fail ? 1 : 0;
}
