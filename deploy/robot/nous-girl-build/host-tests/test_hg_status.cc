// Host-side test of hg_status_logic.h (robot-status.patch): g++ -std=c++17 -I<core-s3 headers>.
// AI-drafted (Claude Sonnet 5.5); human review pending.
#include "hg_status_logic.h"

#include <cstdio>
#include <string>

using namespace hg_status;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static std::string Enc(const Report& r, size_t cap = kMaxLine) {
    char buf[kMaxLine + 8];
    const size_t n = Encode(r, buf, cap);
    CHECK(n == std::strlen(buf));
    return buf;
}

static void TestFullReport() {
    Report r;
    r.internal_free = 61234; r.internal_min = 48012; r.psram_free = 6123456;
    r.battery = 87; r.charging = 1; r.rssi = -58; r.temp_c = 41; r.uptime_s = 3600;
    CHECK(Enc(r) == "X-HG-Status: v=1;if=61234;im=48012;pf=6123456;bat=87;chg=1;rssi=-58;t=41;up=3600");
}

static void TestAbsentFieldsAreLeftOut() {
    Report r;
    CHECK(Enc(r) == "X-HG-Status: v=1");
    r.internal_free = 100; r.uptime_s = 5;       // what she sends: no battery
    CHECK(Enc(r) == "X-HG-Status: v=1;if=100;up=5");
}

static void TestOutOfRangeFieldsAreLeftOut() {
    Report r;
    r.internal_free = -1; r.internal_min = kMaxBytes + 1; r.psram_free = INT64_MAX;
    r.battery = 101; r.charging = 2; r.rssi = 0; r.temp_c = 151; r.uptime_s = kMaxSeconds + 1;
    CHECK(Enc(r) == "X-HG-Status: v=1");
    r.rssi = -128; r.temp_c = -41; r.battery = -1;
    CHECK(Enc(r) == "X-HG-Status: v=1");
}

static void TestBoundsAreInclusive() {
    Report r;
    r.internal_free = 0; r.internal_min = kMaxBytes; r.battery = 100; r.charging = 0;
    r.rssi = -127; r.temp_c = -40; r.uptime_s = kMaxSeconds;
    CHECK(Enc(r) == "X-HG-Status: v=1;if=0;im=1073741824;bat=100;chg=0;rssi=-127;t=-40;up=2147483647");
    r.rssi = -1; r.temp_c = 150;
    CHECK(Enc(r).find(";rssi=-1;t=150;") != std::string::npos);
}

static void TestWorstCaseFitsTheBuffer() {
    Report r;
    r.internal_free = r.internal_min = r.psram_free = kMaxBytes;
    r.battery = 100; r.charging = 1; r.rssi = -127; r.temp_c = -40; r.uptime_s = kMaxSeconds;
    CHECK(Enc(r).size() < kMaxLine - 40);
}

static void TestTooSmallBufferGivesNothing() {
    Report r;
    r.internal_free = 61234; r.uptime_s = 3600;
    const std::string full = Enc(r);
    char buf[kMaxLine];
    for (size_t cap = 1; cap <= full.size(); ++cap) {       // every size short of the line and its NUL
        std::memset(buf, 'x', sizeof(buf));
        CHECK(Encode(r, buf, cap) == 0 && buf[0] == '\0');
    }
    CHECK(Encode(r, buf, full.size() + 1) == full.size());
    CHECK(Encode(r, nullptr, 10) == 0);
    CHECK(Encode(r, buf, 0) == 0);
}

static void TestAddHeader() {
    std::string req = "GET /x HTTP/1.0\r\nHost: h\r\nDevice-Id: aa\r\n\r\n";
    CHECK(AddHeader(&req, "X-HG-Status: v=1;up=5"));
    CHECK(req == "GET /x HTTP/1.0\r\nHost: h\r\nDevice-Id: aa\r\nX-HG-Status: v=1;up=5\r\n\r\n");
}

static void TestAddHeaderRefusals() {
    const std::string whole = "GET / HTTP/1.0\r\nHost: h\r\n\r\n";
    std::string r = whole;
    CHECK(!AddHeader(&r, "") && r == whole);
    CHECK(!AddHeader(&r, "A: b\r\nEvil: 1") && r == whole);   // header injection
    CHECK(!AddHeader(&r, "A: b\n") && r == whole);
    CHECK(!AddHeader(&r, nullptr) && r == whole);
    CHECK(!AddHeader(nullptr, "A: b"));
    std::string partial = "GET / HTTP/1.0\r\nHost: h\r\n";   // not finished: no blank line
    CHECK(!AddHeader(&partial, "A: b") && partial == "GET / HTTP/1.0\r\nHost: h\r\n");
    std::string tiny = "\r\n";
    CHECK(!AddHeader(&tiny, "A: b") && tiny == "\r\n");
    std::string empty;
    CHECK(!AddHeader(&empty, "A: b") && empty.empty());
}

int main() {
    TestFullReport();
    TestAbsentFieldsAreLeftOut();
    TestOutOfRangeFieldsAreLeftOut();
    TestBoundsAreInclusive();
    TestWorstCaseFitsTheBuffer();
    TestTooSmallBufferGivesNothing();
    TestAddHeader();
    TestAddHeaderRefusals();
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
