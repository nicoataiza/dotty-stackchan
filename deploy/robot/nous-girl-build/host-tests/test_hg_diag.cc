// Host-side test of hg_diag_logic.h (the measurement build: running statistics, CPU-share arithmetic, integer formatting):
// g++ -std=c++17 -I<dir with hg_diag_logic.h>. Run under -fsanitize=address,undefined.
// AI-drafted (Claude Sonnet 5.5); human review pending.
#include "hg_diag_logic.h"

#include <cstdio>
#include <string>

using namespace hg_diag;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static std::string Ms(uint32_t us) { char b[32]; std::snprintf(b, sizeof(b), HG_MSF, HG_MS(us)); return b; }
static std::string Pc(uint32_t p10) { char b[32]; std::snprintf(b, sizeof(b), HG_PCF, HG_PC(p10)); return b; }

static void TestStat() {
    Stat s;
    uint32_t n, avg, mx;
    s.Take(&n, &avg, &mx);
    CHECK(n == 0 && avg == 0 && mx == 0);          // empty: no division by zero
    s.Add(1000); s.Add(3000); s.Add(2000);
    s.Take(&n, &avg, &mx);
    CHECK(n == 3 && avg == 2000 && mx == 3000);
    s.Take(&n, &avg, &mx);
    CHECK(n == 0 && mx == 0);                      // Take resets the window
    s.Add(7);
    s.Take(&n, &avg, &mx);
    CHECK(n == 1 && avg == 7 && mx == 7);
}

static void TestPct() {
    CHECK(Pct10(0, 10000000) == 0);
    CHECK(Pct10(5000000, 10000000) == 500);        // 50.0%
    CHECK(Pct10(10000000, 10000000) == 1000);
    CHECK(Pct10(1234567, 10000000) == 123);        // 12.3%, truncated
    CHECK(Pct10(1, 0) == 0);                       // empty window
    CHECK(Pct10(20000000, 10000000) == 1000);      // capped: never above 100.0%
    // 32-bit counter wrap: the caller subtracts unsigned values, so the difference stays right across the wrap
    const uint32_t before = 0xFFFFFF00u, after = 0x00000100u;
    CHECK(static_cast<uint32_t>(after - before) == 0x200u);
    CHECK(Pct10(after - before, 0x400u) == 500);
    CHECK(Pct10(4000000000u, 4000000000u) == 1000);   // large values do not overflow 32 bits
}

static void TestBusy() {
    CHECK(BusyPct10(0) == 1000);
    CHECK(BusyPct10(250) == 750);
    CHECK(BusyPct10(1000) == 0);
    CHECK(BusyPct10(1500) == 0);                   // an idle share above 100% is clamped, not wrapped
}

static void TestFormat() {
    CHECK(Ms(0) == "0.00");
    CHECK(Ms(999) == "0.99");
    CHECK(Ms(1000) == "1.00");
    CHECK(Ms(12345) == "12.34");
    CHECK(Ms(250000) == "250.00");
    CHECK(Pc(0) == "0.0");
    CHECK(Pc(987) == "98.7");
    CHECK(Pc(1000) == "100.0");
}

static void TestProf() {
    ProfTable p;
    // outer 0..1000us holds inner 200..500us twice-called (300 + 100): outer self = 1000 - 400
    p.Enter("outer", 0);
    p.Enter("inner", 200);
    p.Leave("inner", 500);
    p.Enter("inner", 600);
    p.Leave("inner", 700);
    p.Leave("outer", 1000);
    CHECK(p.Depth() == 0);
    ProfTable::Row r[4];
    int n = p.Take(r, 4);
    CHECK(n == 2);
    CHECK(std::string(r[0].tag) == "outer" && r[0].self_us == 600 && r[0].incl_us == 1000 && r[0].calls == 1);
    CHECK(std::string(r[1].tag) == "inner" && r[1].self_us == 400 && r[1].calls == 2);
    CHECK(p.Take(r, 4) == 0);                       // Take clears the table
    // same text through different pointers is one function
    char a[] = "fn", b[] = "fn";
    p.Enter(a, 0);
    p.Leave(b, 50);
    n = p.Take(r, 4);
    CHECK(n == 1 && r[0].calls == 1 && r[0].self_us == 50);
    // a Leave for a tag that was never entered changes nothing; a Leave of an outer tag closes the frames above it
    p.Leave("ghost", 10);
    CHECK(p.Depth() == 0);
    p.Enter("a", 0);
    p.Enter("b", 10);
    p.Leave("a", 100);
    CHECK(p.Depth() == 0);
    n = p.Take(r, 4);
    CHECK(n == 2);
    // top-N keeps the largest self times
    for (int i = 0; i < 10; ++i) {
        static const char* names[10] = {"t0", "t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8", "t9"};
        p.Enter(names[i], 0);
        p.Leave(names[i], (i + 1) * 10);
    }
    n = p.Take(r, 3);
    CHECK(n == 3 && std::string(r[0].tag) == "t9" && std::string(r[1].tag) == "t8" && std::string(r[2].tag) == "t7");
    // overflow is counted, not crashed on
    for (int i = 0; i < ProfTable::kStack + 3; ++i) p.Enter("deep", i);
    CHECK(p.Lost() == 3);
}

int main() {
    TestStat();
    TestPct();
    TestBusy();
    TestFormat();
    TestProf();
    std::printf("%d checks, %d failed\n", g_run, g_fail);
    return g_fail == 0 ? 0 : 1;
}
