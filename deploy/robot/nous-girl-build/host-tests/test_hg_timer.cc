// Host-side test of hg_timer_logic.h (the focus-timer overlay's pure logic): g++ -std=c++17 -I<dir with the header>.
// AI-drafted (Claude Sonnet 5.5); human review pending.
#include "hg_timer_logic.h"

#include <cstdio>

using namespace hg_timer;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static bool Parse(const std::string& s, Snapshot* out) { return ParseSnapshot(s.data(), s.size(), out); }

static Snapshot Run(uint32_t id, int left, int total = 1500, uint32_t rev = 1) {
    Snapshot s; s.state = State::kRunning; s.remaining_s = left; s.duration_s = total; s.id = id; s.rev = rev; return s;
}
static Snapshot Fin(uint32_t id, int ago, uint32_t rev = 2) {
    Snapshot s; s.state = State::kFinished; s.duration_s = 1500; s.id = id; s.rev = rev; s.finished_ago_s = ago; return s;
}

static void TestBaseFromOtaUrl() {
    std::string b;
    CHECK(BaseFromOtaUrl("http://192.0.2.10:8003/xiaozhi/ota/", &b) && b == "http://192.0.2.10:8003");
    CHECK(BaseFromOtaUrl("http://pi.local/xiaozhi/ota/", &b) && b == "http://pi.local");
    CHECK(BaseFromOtaUrl("http://pi.local:8003", &b) && b == "http://pi.local:8003");
    CHECK(BaseFromOtaUrl("http://pi.local:8003?x=1", &b) && b == "http://pi.local:8003");
    CHECK(FocusUrl("http://pi.local:8003") == "http://pi.local:8003/xiaozhi/apps/focus-timer");
    const char* bad[] = {"", "http://", "https://api.example.invalid/xiaozhi/ota/", "ftp://pi/", "HTTP://pi/",
                         "http://user@pi/", "http://pi:/x", "http://pi:0/", "http://pi:65536/", "http://pi:80a/",
                         "http://:8003/", "http://.pi/", "http://-pi/", "http://pi pi/", "http://pi\n/", "http://[::1]/",
                         "http://pi:123456/", "http:/pi/"};
    for (const char* u : bad) { std::string x = "keep"; CHECK(!BaseFromOtaUrl(u, &x)); CHECK(x == "keep"); }
    CHECK(!BaseFromOtaUrl("http://" + std::string(101, 'a') + "/", &b));
    CHECK(!BaseFromOtaUrl("http://a/" + std::string(300, 'b'), &b));
}

static void TestParse() {
    Snapshot s;
    CHECK(Parse("{\"state\":\"running\",\"remaining_s\":1477,\"duration_s\":1500,\"rev\":7,\"id\":1796000000,"
                "\"label\":\"report\",\"finished_ago_s\":0}", &s));
    CHECK(s.state == State::kRunning && s.remaining_s == 1477 && s.duration_s == 1500 && s.rev == 7 &&
          s.id == 1796000000u && s.label == "report" && s.finished_ago_s == 0);
    CHECK(Parse(" { \"state\" : \"idle\" } ", &s) && s.state == State::kIdle && s.id == 0);
    CHECK(Parse("{\"state\":\"stopped\",\"remaining_s\":540.0}", &s) && s.state == State::kStopped && s.remaining_s == 540);
    CHECK(Parse("{\"state\":\"finished\",\"finished_ago_s\":5,\"extra\":true,\"more\":null,\"x\":1e2}", &s) &&
          s.state == State::kFinished && s.finished_ago_s == 5);
    // clamping
    CHECK(Parse("{\"state\":\"running\",\"remaining_s\":99999999,\"duration_s\":-5,\"rev\":1e30,\"id\":-1}", &s));
    CHECK(s.remaining_s == kMaxSeconds && s.duration_s == 0 && s.rev == 2147483647u && s.id == 0);
    // labels: ASCII only, capped, escapes handled, no way to smuggle a key through a string
    CHECK(Parse("{\"state\":\"idle\",\"label\":\"a\\\"b\\\\c\\n\\u00e9\\u0007x\"}", &s) && s.label == "a\"b\\c ?\?x");
    CHECK(Parse("{\"label\":\"" + std::string(100, 'z') + "\",\"state\":\"idle\"}", &s) && s.label.size() == (size_t)kMaxLabel);
    CHECK(Parse("{\"state\":\"idle\",\"label\":\"x\\\",\\\"state\\\":\\\"running\"}", &s) && s.state == State::kIdle);
    CHECK(Parse("{\"state\":\"idle\",\"label\":\"caf\xc3\xa9\"}", &s) && s.label == "caf??");
    // refusals
    const char* bad[] = {"", "{", "}", "[]", "null", "{\"state\":\"running\"", "{\"state\":\"running\",}", "{\"state\":\"nope\"}",
                         "{\"state\":3}", "{}", "{\"remaining_s\":5}", "{\"state\":\"idle\"} x", "{\"state\":\"idle\"}{",
                         "{\"state\":\"idle\",\"o\":{\"a\":1}}", "{\"state\":\"idle\",\"a\":[1]}", "{\"state\":\"idle\" \"a\":1}",
                         "{\"state\":\"idle\",\"n\":nul}", "{\"state\":\"idle\",\"n\":--1}", "{\"state\":\"idle\",\"n\":1e999}",
                         "{\"state\":\"idle\",\"n\":}", "{\"state\":\"idle\",\"s\":\"abc}", "{\"state\":\"idle\",\"s\":\"\\q\"}",
                         "{\"state\":\"idle\",\"s\":\"\\u12\"}", "{state:\"idle\"}", "{\"state\":\"idle\",\"s\":\"a\nb\"}",
                         "{\"state\":\"idle\",\"n\":" "12345678901234567890123456789012345678901234567890" "}"};
    for (const char* b : bad) { Snapshot keep; keep.rev = 99; CHECK(!Parse(b, &keep)); CHECK(keep.rev == 99); }
    CHECK(!ParseSnapshot(nullptr, 5, &s));
    CHECK(!Parse(std::string("{\"state\":\"idle\",\"pad\":\"") + std::string(kMaxBody, 'a') + "\"}", &s));
}

static void TestFormat() {
    char b[16];
    FormatClock(1477, b, sizeof b); CHECK(std::string(b) == "24:37");
    FormatClock(309, b, sizeof b); CHECK(std::string(b) == "5:09");
    FormatClock(0, b, sizeof b); CHECK(std::string(b) == "0:00");
    FormatClock(-3, b, sizeof b); CHECK(std::string(b) == "0:00");
    FormatClock(3600, b, sizeof b); CHECK(std::string(b) == "1:00:00");
    FormatClock(3909, b, sizeof b); CHECK(std::string(b) == "1:05:09");
    FormatClock(10 * 3600, b, sizeof b); CHECK(std::string(b) == "3:00:00");
    char tiny[4]; FormatClock(1477, tiny, sizeof tiny); CHECK(std::string(tiny) == "24:");   // truncated, never overflows
    CHECK(PercentLeft(750, 1500) == 50 && PercentLeft(1500, 1500) == 100 && PercentLeft(2000, 1500) == 100);
    CHECK(PercentLeft(0, 1500) == 0 && PercentLeft(5, 0) == 0 && PercentLeft(1, 1500) == 0 && PercentLeft(8, 1500) == 1);
}

static void TestCountdownAndAlertOnce() {
    Tracker t;
    CHECK(t.Tick(0).view == View::kHidden);
    t.OnSnapshot(Run(100, 20), 1000);
    Frame f = t.Tick(1000);
    CHECK(f.view == View::kRunning && f.remaining_s == 20 && !f.alert_now && f.duration_s == 1500);
    CHECK(t.Tick(1500).remaining_s == 20);          // 19.5 s left shows 20 (ceil: 0 only when over)
    CHECK(t.Tick(6000).remaining_s == 15);
    // local countdown continues if the Pi is silent
    t.OnPollFailed();
    CHECK(t.Tick(20000).remaining_s == 1 && t.Tick(20000).view == View::kRunning);
    f = t.Tick(21000);
    CHECK(f.view == View::kAlert && f.alert_now && f.alert_id == 100);
    f = t.Tick(22000);
    CHECK(f.view == View::kAlert && !f.alert_now);  // exactly once
    // the Pi's later saves of the same finished timer (rev 2, 3, 4) never alert again
    t.OnSnapshot(Fin(100, 1, 2), 23000); t.OnSnapshot(Fin(100, 2, 3), 24000); t.OnSnapshot(Fin(100, 3, 4), 25000);
    for (int64_t ms = 25000; ms < 60000; ms += 1000) CHECK(!t.Tick(ms).alert_now);
    CHECK(t.Tick(60000).view == View::kHidden);      // hides itself after kAlertShowMs
    t.OnSnapshot(Fin(100, 40), 61000);
    CHECK(t.Tick(61000).view == View::kHidden && !t.Tick(62000).alert_now);
    t.OnSnapshot(Run(100, 5), 62000);                // a stale "running" for an alerted timer is ignored
    CHECK(t.Tick(62000).view == View::kHidden);
}

static void TestAlertFromFinishedSnapshot() {
    Tracker t;
    t.OnSnapshot(Fin(7, 30), 0);                     // she was off / rebooted when it ended 30 s ago
    Frame f = t.Tick(0);
    CHECK(f.view == View::kAlert && f.alert_now && f.alert_id == 7);
    Tracker late;
    late.OnSnapshot(Fin(8, kLateAlertMaxS + 1), 0);  // ended long ago: shown to nobody
    CHECK(late.Tick(0).view == View::kHidden && !late.Tick(1000).alert_now);
    Tracker edge;
    edge.OnSnapshot(Fin(9, kLateAlertMaxS), 0);
    CHECK(edge.Tick(0).alert_now);
}

static void TestRebootDoesNotRepeat() {
    Tracker before;
    before.OnSnapshot(Run(5, 1), 0);
    Frame f = before.Tick(1000);
    CHECK(f.alert_now);
    const uint32_t saved = f.alert_id;               // what the overlay writes to NVS
    Tracker after;                                   // reboot: a fresh tracker, the id restored
    after.SetAlertedId(saved);
    CHECK(after.alerted_id() == 5);
    after.OnSnapshot(Fin(5, 20), 0);
    CHECK(!after.Tick(0).alert_now && after.Tick(0).view == View::kHidden);
    after.OnSnapshot(Run(6, 3), 1000);               // the next timer still works
    CHECK(after.Tick(1000).view == View::kRunning && after.Tick(4000).alert_now);
}

static void TestStopAndReplace() {
    Tracker t;
    t.OnSnapshot(Run(1, 600), 0);
    CHECK(t.Tick(0).view == View::kRunning);
    Snapshot stopped; stopped.state = State::kStopped; stopped.id = 1; stopped.remaining_s = 500; stopped.duration_s = 600;
    t.OnSnapshot(stopped, 1000);
    CHECK(t.Tick(1000).view == View::kHidden);
    CHECK(!t.Tick(700000).alert_now);                // a stopped timer never alerts
    t.OnSnapshot(Run(2, 600), 2000);
    Snapshot idle; idle.state = State::kIdle;
    t.OnSnapshot(idle, 3000);
    CHECK(t.Tick(3000).view == View::kHidden && !t.Tick(700000).alert_now);
    // a new timer replaces a running one: the countdown restarts from the new numbers
    t.OnSnapshot(Run(3, 100), 10000);
    t.OnSnapshot(Run(4, 50, 60), 11000);
    Frame f = t.Tick(11000);
    CHECK(f.remaining_s == 50 && f.duration_s == 60);
    // extended on the phone: the next poll moves the deadline out
    t.OnSnapshot(Run(4, 350, 360), 16000);
    CHECK(t.Tick(16000).remaining_s == 350 && !t.Tick(60000).alert_now);
}

static void TestAlertDismissAndReplacement() {
    Tracker t;
    t.OnSnapshot(Run(1, 1), 0);
    CHECK(t.Tick(1000).alert_now);
    t.DismissAlert();
    CHECK(t.Tick(1500).view == View::kHidden);
    t.DismissAlert();                                // no-op when nothing shows
    CHECK(t.Tick(1600).view == View::kHidden);
    t.OnSnapshot(Fin(1, 1), 1600);                   // the same timer's later saves stay quiet after a dismiss
    CHECK(!t.Tick(1600).alert_now && t.Tick(1600).view == View::kHidden);
    // a new timer started while the alert shows takes over the screen
    Tracker u;
    u.OnSnapshot(Run(1, 1), 0);
    u.Tick(1000);
    u.OnSnapshot(Run(2, 900), 2000);
    CHECK(u.Tick(2000).view == View::kRunning);
}

static void TestIdentityGuards() {
    Tracker t;
    t.OnSnapshot(Run(0, 5), 0);                      // a reply without an identity is never trusted to alert once
    CHECK(t.Tick(0).view == View::kHidden && !t.Tick(10000).alert_now);
    t.OnSnapshot(Fin(0, 1), 0);
    for (int i = 0; i < 5; ++i) CHECK(!t.Tick(i * 1000).alert_now);
}

static void TestClearWhenNoServer() {
    Tracker t;
    t.OnSnapshot(Run(1, 600), 0);
    t.Clear();
    CHECK(t.Tick(1000).view == View::kHidden && !t.Tick(700000).alert_now);
    t.OnSnapshot(Fin(2, 3), 0);
    t.Clear();
    CHECK(!t.Tick(0).alert_now);
}

static void TestPollCadenceAndBackoff() {
    Tracker t;
    CHECK(t.NextPollDelayMs(0) == kPollIdleMs);
    t.OnSnapshot(Run(1, 600), 0);
    CHECK(t.NextPollDelayMs(0) == kPollIdleMs);
    CHECK(t.NextPollDelayMs(590000) == kPollNearEndMs);   // 10 s left
    CHECK(t.NextPollDelayMs(589999) == kPollIdleMs);
    t.OnPollFailed(); CHECK(t.NextPollDelayMs(0) == 10000);
    t.OnPollFailed(); CHECK(t.NextPollDelayMs(0) == 20000);
    t.OnPollFailed(); CHECK(t.NextPollDelayMs(0) == 40000);
    t.OnPollFailed(); CHECK(t.NextPollDelayMs(0) == kBackoffMaxMs);
    for (int i = 0; i < 100; ++i) t.OnPollFailed();
    CHECK(t.NextPollDelayMs(0) == kBackoffMaxMs);
    t.OnSnapshot(Run(1, 600), 0);                    // one good answer ends the backoff
    CHECK(t.NextPollDelayMs(0) == kPollIdleMs);
}

static bool Split(const char* r, std::string* body) {
    const char* b = nullptr; size_t n = 0;
    const std::string raw(r);
    if (!SplitHttpReply(raw.data(), raw.size(), &b, &n)) return false;
    *body = std::string(b, n);
    return true;
}

static void TestBootSettle() {
    CHECK(!BootSettled(0, true) && !BootSettled(kBootSettleMs - 1, true));       // never during boot / audio init
    CHECK(BootSettled(kBootSettleMs, true) && BootSettled(10 * kBootSettleMs, true));
    CHECK(!BootSettled(10 * kBootSettleMs, false));                               // and never mid-conversation
    CHECK(kBootSettleMs >= 20000);                                                // well past the ~10 s AFE / codec init
}

static void TestSplitAndRequest() {
    std::string h, p; int port = 0;
    CHECK(SplitHttpUrl("http://192.0.2.10:8003/xiaozhi/apps/focus-timer", &h, &port, &p));
    CHECK(h == "192.0.2.10" && port == 8003 && p == "/xiaozhi/apps/focus-timer");
    CHECK(SplitHttpUrl("http://pi.local/x", &h, &port, &p) && h == "pi.local" && port == 80 && p == "/x");
    CHECK(SplitHttpUrl("http://pi.local", &h, &port, &p) && p == "/");
    CHECK(!SplitHttpUrl("https://pi.local/x", &h, &port, &p) && !SplitHttpUrl("http://", &h, &port, &p));
    CHECK(!SplitHttpUrl("http://pi:0/x", &h, &port, &p) && !SplitHttpUrl("http://pi:99999/x", &h, &port, &p));
    CHECK(!SplitHttpUrl("http://:80/x", &h, &port, &p));
    const std::string r = BuildRequest("pi.local", 8003, "/a", "AA:BB");
    CHECK(r == "GET /a HTTP/1.0\r\nHost: pi.local:8003\r\nAccept: application/json\r\nConnection: close\r\nDevice-Id: AA:BB\r\n\r\n");
    CHECK(BuildRequest("pi.local", 80, "/a", "").find("Host: pi.local\r\n") != std::string::npos);
    CHECK(BuildRequest("pi.local", 80, "/a", "").find("Device-Id") == std::string::npos);
}

static void TestSplitHttpReply() {
    std::string b;
    CHECK(Split("HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\n{}", &b) && b == "{}");
    CHECK(Split("HTTP/1.1 200 OK\r\ncontent-length: 2\r\nContent-Type: application/json\r\n\r\n{}", &b) && b == "{}");
    CHECK(Split("HTTP/1.0 200 OK\r\nServer: x\r\n\r\n{\"a\":1}", &b) && b == "{\"a\":1}");     // no length: EOF ends it
    CHECK(Split("HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n", &b) && b.empty());
    CHECK(!Split("HTTP/1.0 200 OK\r\nContent-Length: 10\r\n\r\n{}", &b));                     // truncated
    CHECK(!Split("HTTP/1.0 200 OK\r\nContent-Length: 1\r\n\r\n{}", &b));                      // trailing junk
    CHECK(!Split("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n", &b));
    CHECK(!Split("HTTP/1.0 404 Not Found\r\nContent-Length: 2\r\n\r\n{}", &b));
    CHECK(!Split("HTTP/1.0 500 x\r\n\r\n", &b) && !Split("HTTP/1.0 2000 x\r\n\r\n", &b));
    CHECK(!Split("HTTP/1.0 200 OK\r\nContent-Length: 2\r\n{}", &b));                          // no blank line
    CHECK(!Split("", &b) && !Split("HTTP/1.0 200", &b) && !Split("garbage garbage garbage", &b));
    CHECK(!Split("HTTP/1.0 200 OK\r\nContent-Length: -5\r\n\r\n{}", &b));
    const std::string json = "{\"state\":\"running\",\"remaining_s\":90,\"duration_s\":100,\"id\":3}";
    Snapshot s;
    CHECK(Split(("HTTP/1.0 200 OK\r\nContent-Length: " + std::to_string(json.size()) + "\r\n\r\n" + json).c_str(), &b));
    CHECK(Parse(b, &s) && s.state == State::kRunning && s.remaining_s == 90);
}

int main() {
    TestBaseFromOtaUrl(); TestParse(); TestFormat(); TestCountdownAndAlertOnce(); TestAlertFromFinishedSnapshot();
    TestRebootDoesNotRepeat(); TestStopAndReplace(); TestAlertDismissAndReplacement(); TestIdentityGuards();
    TestClearWhenNoServer(); TestPollCadenceAndBackoff();
    TestBootSettle(); TestSplitAndRequest(); TestSplitHttpReply();
    std::printf("%d checks, %d failed\n", g_run, g_fail);
    return g_fail ? 1 : 0;
}
