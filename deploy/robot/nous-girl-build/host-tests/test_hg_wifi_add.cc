// Host-side test of hg_wifi_add_logic.h (wifi-add.patch): g++ -std=c++17 -I<core-s3 headers>.
// AI-drafted (Claude Sonnet 5.5); human review pending.
#include "hg_wifi_add_logic.h"

#include <cstdio>
#include <string>
#include <vector>

using namespace hg_wifi_add;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

// ---- BOUNDARY VECTORS (keep in step with tests/fixtures/wifi_credential_cases.json, Phase 4; Phase 5 compares) ----
// SSID lengths in bytes: 0, 1, 32, 33.  Password lengths in chars: 0, 7, 8, 63, 64, plus a non-printable one.
struct SsidCase { size_t len; bool valid; };
static const SsidCase kSsidCases[] = {{0, false}, {1, true}, {32, true}, {33, false}};
struct PasswordCase { std::string pw; bool valid; };
static std::vector<PasswordCase> PasswordCases() {
    return {{std::string(0, 'p'), true},    // open network
            {std::string(7, 'p'), false},
            {std::string(8, 'p'), true},
            {std::string(63, 'p'), true},
            {std::string(64, 'p'), false},
            {std::string("pass\x01word"), false}};   // 8 chars, one non-printable
}
// ---- END BOUNDARY VECTORS ----

static void TestBoundaryVectors() {
    for (const auto& c : kSsidCases) {
        CHECK(ValidSsid(std::string(c.len, 's')) == c.valid);
        const Plan plan = Decide(std::string(c.len, 's'), "password1", {}, "");
        CHECK((plan.error == Error::kNone) == c.valid);
        if (!c.valid) CHECK(plan.error == Error::kInvalidSsid);
    }
    for (const auto& c : PasswordCases()) {
        CHECK(ValidPassword(c.pw) == c.valid);
        const Plan plan = Decide("venue", c.pw, {}, "");
        CHECK((plan.error == Error::kNone) == c.valid);
        if (!c.valid) CHECK(plan.error == Error::kInvalidPassword);
    }
}

static void TestCharacterRules() {
    CHECK(!ValidSsid(std::string("a\0b", 3)));                  // NUL cannot live in a C string
    CHECK(ValidSsid("caf\xC3\xA9 wifi"));                        // UTF-8 SSID, counted in bytes
    CHECK(ValidSsid(std::string(32, '\xFF')));
    CHECK(ValidPassword("with space and ~!"));                  // 0x20 and 0x7E are printable
    CHECK(!ValidPassword(std::string("pass\x7F" "word")));      // DEL
    CHECK(!ValidPassword("pass\nword"));
    CHECK(!ValidPassword("p\xC3\xA9ssword1"));                  // not ASCII
    CHECK(!ValidPassword(std::string("pass\0word", 9)));
}

static std::vector<std::string> Saved(size_t n) {
    std::vector<std::string> v;
    for (size_t i = 0; i < n; ++i) v.push_back("net" + std::to_string(i));
    return v;
}

static void TestAcceptUpdateRefuse() {
    // accept a new network
    Plan p = Decide("hotspot", "hunter22!", Saved(3), "net0");
    CHECK(p.error == Error::kNone && !p.update_existing && p.saved_after == 4);
    // open network, empty list, not connected
    p = Decide("cafe", "", {}, "");
    CHECK(p.error == Error::kNone && !p.update_existing && p.saved_after == 1);
    // saved but not current: the password is updated, the count does not change (even when the list is full)
    p = Decide("net2", "newpass99", Saved(3), "net0");
    CHECK(p.error == Error::kNone && p.update_existing && p.saved_after == 3);
    p = Decide("net9", "newpass99", Saved(10), "net0");
    CHECK(p.error == Error::kNone && p.update_existing && p.saved_after == 10);
    // the current network is refused, saved or not, even with a typo-prone new password
    p = Decide("net0", "wrongpass", Saved(3), "net0");
    CHECK(p.error == Error::kCurrentNetwork && !p.update_existing && p.saved_after == 3);
    p = Decide("elsewhere", "wrongpass", {}, "elsewhere");
    CHECK(p.error == Error::kCurrentNetwork && p.saved_after == 0);
    CHECK(Decide("Net0", "password1", Saved(3), "net0").error == Error::kNone);   // SSIDs are case sensitive
    CHECK(Decide("net0", "password1", Saved(3), "").error == Error::kNone);       // not connected: nothing is current
    // full list: refuse a new network instead of letting AddSsid pop the oldest
    p = Decide("eleventh", "password1", Saved(10), "net0");
    CHECK(p.error == Error::kListFull && !p.update_existing && p.saved_after == 10);
    CHECK(Decide("ninth", "password1", Saved(9), "").saved_after == 10);          // the 10th still fits
    CHECK(Decide("ninth", "password1", Saved(9), "").error == Error::kNone);
}

static void TestCheckOrder() {
    // invalid input wins over everything else; SSID before password; current before list_full
    CHECK(Decide("", "short", Saved(10), "").error == Error::kInvalidSsid);
    CHECK(Decide("net0", "short", Saved(10), "net0").error == Error::kInvalidPassword);
    CHECK(Decide("net0", "password1", Saved(10), "net0").error == Error::kCurrentNetwork);
}

static void TestReply() {
    CHECK(Reply(Decide("hotspot", "hunter22!", Saved(3), "")) == "{\"ok\":true,\"saved\":4}");
    CHECK(Reply(Decide("net1", "newpass99", Saved(3), "")) == "{\"ok\":true,\"saved\":3}");
    CHECK(Reply(Decide("net0", "wrongpass", Saved(3), "net0")) == "{\"ok\":false,\"saved\":3,\"error\":\"current_network\"}");
    CHECK(Reply(Decide("x", "password1", Saved(10), "")) == "{\"ok\":false,\"saved\":10,\"error\":\"list_full\"}");
    CHECK(Reply(Decide("", "password1", Saved(2), "")) == "{\"ok\":false,\"saved\":2,\"error\":\"invalid_ssid\"}");
    CHECK(Reply(Decide("x", "short", Saved(2), "")) == "{\"ok\":false,\"saved\":2,\"error\":\"invalid_password\"}");
    // the password never reaches a reply, whatever it holds
    const std::string secret = "SeCrEt-pw-123";
    for (const auto& saved : {Saved(0), Saved(10)})
        for (const char* cur : {"", "x"})
            CHECK(Reply(Decide("x", secret, saved, cur)).find("SeCrEt") == std::string::npos);
    CHECK(ErrorName(Error::kNone) == nullptr);
    CHECK(kMaxSaved == 10);
}

int main() {
    TestBoundaryVectors();
    TestCharacterRules();
    TestAcceptUpdateRefuse();
    TestCheckOrder();
    TestReply();
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
