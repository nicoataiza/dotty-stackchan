// Host-side test of hg_timer_menu_logic.h (Settings > Focus timer: the POST, the reply classes, the page text, the
// one-slot queue): g++ -std=c++17 -I<dir with hg_timer_logic.h and hg_timer_menu_logic.h>.
// AI-drafted (Claude Sonnet 5.5); human review pending.
#include "hg_timer_menu_logic.h"

#include <cstdio>
#include <set>

using namespace hg_timer;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static const std::string kKey(64, 'a');
static const std::string kMac = "aa:bb:cc:dd:ee:ff";

static Command Start(int m) { Command c; c.action = Action::kStart; c.minutes = m; return c; }
static Command Stop() { Command c; c.action = Action::kStop; return c; }

static bool Resp(const std::string& raw, int* status, std::string* body) {
    const char* b = nullptr; size_t n = 0;
    if (!SplitHttpResponse(raw.data(), raw.size(), status, &b, &n)) return false;
    body->assign(b, n);
    return true;
}

static void TestPresetsAndToken() {
    CHECK(ValidPreset(5) && ValidPreset(15) && ValidPreset(25) && ValidPreset(50));
    CHECK(!ValidPreset(0) && !ValidPreset(10) && !ValidPreset(181) && !ValidPreset(-5));
    CHECK(ValidToken(kKey) && ValidToken(std::string(64, 'F')) && ValidToken("0123456789abcdefABCDEF0123456789abcdef0123456789abcdef0123456789"));
    CHECK(!ValidToken(std::string()) && !ValidToken(std::string(63, 'a')) && !ValidToken(std::string(65, 'a')));
    CHECK(!ValidToken(std::string(63, 'a') + "g") && !ValidToken(std::string(63, 'a') + " ") && !ValidToken(std::string(63, 'a') + "\n"));
    CHECK(!ValidToken(std::string(32, 'a') + std::string(1, '\0') + std::string(31, 'a')));   // an embedded NUL
    CHECK(!ValidToken(static_cast<const char*>(nullptr)) && !ValidToken("") && !ValidToken(kKey.c_str() + 1));
    CHECK(ValidToken(kKey.c_str()));
}

static void TestBody() {
    CHECK(BuildCommandBody(Start(25)) == "{\"action\":\"start\",\"minutes\":25}");
    CHECK(BuildCommandBody(Start(1)) == "{\"action\":\"start\",\"minutes\":1}" && !BuildCommandBody(Start(180)).empty());
    CHECK(BuildCommandBody(Stop()) == "{\"action\":\"stop\"}");
    CHECK(BuildCommandBody(Start(0)).empty() && BuildCommandBody(Start(181)).empty() && BuildCommandBody(Start(-1)).empty());
    CHECK(BuildCommandBody(Command()).empty());
}

static void TestPostRequest() {
    const std::string body = BuildCommandBody(Start(25));
    const std::string r = BuildPostRequest("pi.local", 8003, "/xiaozhi/apps/focus-timer", kMac, kKey, body);
    CHECK(r == "POST /xiaozhi/apps/focus-timer HTTP/1.0\r\nHost: pi.local:8003\r\nAccept: application/json\r\n"
               "Content-Type: application/json\r\nConnection: close\r\nDevice-Id: aa:bb:cc:dd:ee:ff\r\n"
               "Authorization: Bearer " + kKey + "\r\nContent-Length: " + std::to_string(body.size()) + "\r\n\r\n" + body);
    CHECK(BuildPostRequest("pi.local", 80, "/p", kMac, kKey, body).find("Host: pi.local\r\n") != std::string::npos);
    CHECK(BuildPostRequest("pi.local", 80, "/p", kMac, kKey, body).find("pi.local:80") == std::string::npos);
    // nothing is sent without a good body, device id or key
    CHECK(BuildPostRequest("h", 80, "/p", kMac, kKey, "").empty());
    CHECK(BuildPostRequest("h", 80, "/p", "", kKey, body).empty());
    CHECK(BuildPostRequest("h", 80, "/p", kMac, "", body).empty());
    CHECK(BuildPostRequest("h", 80, "/p", kMac, std::string(63, 'a'), body).empty());
    CHECK(BuildPostRequest("h", 80, "/p", kMac, std::string(63, 'a') + "\r", body).empty());   // no header smuggling through the key
    // bounded
    CHECK(BuildPostRequest(std::string(600, 'h'), 80, "/p", kMac, kKey, body).empty());
    // exactly one header block, one body
    size_t blank = 0, pos = 0;
    while ((pos = r.find("\r\n\r\n", pos)) != std::string::npos) { ++blank; pos += 4; }
    CHECK(blank == 1 && r.size() < static_cast<size_t>(kMaxRequestBytes));
}

static void TestResponse() {
    int st = 0; std::string b;
    CHECK(Resp("HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\n{}", &st, &b) && st == 200 && b == "{}");
    CHECK(Resp("HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Bearer\r\nContent-Length: 2\r\n\r\n{}", &st, &b) && st == 401);
    CHECK(Resp("HTTP/1.0 429 Too Many Requests\r\nRetry-After: 60\r\n\r\n{\"error\":\"x\"}", &st, &b) && st == 429 && b == "{\"error\":\"x\"}");
    CHECK(Resp("HTTP/1.0 503 Service Unavailable\r\n\r\n", &st, &b) && st == 503 && b.empty());
    CHECK(!Resp("HTTP/1.0 200 OK\r\nContent-Length: 10\r\n\r\n{}", &st, &b));                           // truncated
    CHECK(!Resp("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n", &st, &b));
    CHECK(!Resp("HTTP/1.0 20 OK\r\n\r\n", &st, &b) && !Resp("HTTP/1.0 2x0 OK\r\n\r\n", &st, &b) && !Resp("HTTP/1.0200 OK\r\n\r\n", &st, &b));
    CHECK(!Resp("", &st, &b) && !Resp("HTTP/1.0 200", &st, &b) && !Resp("garbage garbage garbage", &st, &b));
    CHECK(!Resp("HTTP/1.0 200 OK\r\nContent-Length: 2\r\n{}", &st, &b));                               // no blank line
    CHECK(!SplitHttpResponse(nullptr, 100, &st, nullptr, nullptr));
}

static void TestClassify() {
    CHECK(ClassifyStatus(200) == Outcome::kOk);
    CHECK(ClassifyStatus(401) == Outcome::kNotAuthorised && ClassifyStatus(403) == Outcome::kNotAuthorised);
    CHECK(ClassifyStatus(429) == Outcome::kTooFast);
    CHECK(ClassifyStatus(400) == Outcome::kRejected && ClassifyStatus(413) == Outcome::kRejected);
    CHECK(ClassifyStatus(500) == Outcome::kServerError && ClassifyStatus(503) == Outcome::kServerError && ClassifyStatus(599) == Outcome::kServerError);
    CHECK(ClassifyStatus(204) == Outcome::kBadReply && ClassifyStatus(301) == Outcome::kBadReply && ClassifyStatus(404) == Outcome::kBadReply &&
          ClassifyStatus(0) == Outcome::kBadReply && ClassifyStatus(600) == Outcome::kBadReply);
}

static void TestTexts() {
    const Outcome all[] = {Outcome::kOk, Outcome::kNoServer, Outcome::kNoKey, Outcome::kBusy, Outcome::kUnreachable,
                           Outcome::kBadReply, Outcome::kNotAuthorised, Outcome::kTooFast, Outcome::kRejected, Outcome::kServerError};
    std::set<std::string> seen;
    for (Outcome o : all) {
        const std::string t = OutcomeText(o);
        CHECK(!t.empty() && t.size() <= 28);          // short enough for the 2" screen
        seen.insert(t);
    }
    CHECK(seen.size() == sizeof(all) / sizeof(all[0]));   // every outcome says something different
    CHECK(std::string(OutcomeText(Outcome::kUnreachable)) == "Pi unreachable");
    CHECK(std::string(OutcomeText(Outcome::kNotAuthorised)).find("Not authorised") == 0);
    CHECK(DoneText(Start(25)) == "Started 25 min" && DoneText(Stop()) == "Stopped");
    CHECK(StatusLine(State::kRunning, 1477, true) == "Running: 24:37 left");
    CHECK(StatusLine(State::kRunning, 3725, true) == "Running: 1:02:05 left");
    CHECK(StatusLine(State::kStopped, 540, true) == "Stopped: 9:00 left");
    CHECK(StatusLine(State::kFinished, 0, true) == "Finished" && StatusLine(State::kIdle, 0, true) == "No timer running");
    CHECK(StatusLine(State::kRunning, 5, false) == "Checking...");
    CHECK(StatusLine(State::kRunning, -4, true) == "Running: 0:00 left");
}

static void TestSlot() {
    ActionSlot s;
    bool expired = true;
    CHECK(!s.Pending() && s.Take(0, true, &expired).action == Action::kNone && !expired);
    s.Submit(Start(25), 1000);
    CHECK(s.Pending());
    CHECK(s.Take(1500, false, &expired).action == Action::kNone && !expired && s.Pending());       // busy: keeps waiting
    Command c = s.Take(2000, true, &expired);
    CHECK(c.action == Action::kStart && c.minutes == 25 && !expired && !s.Pending());               // sent once
    CHECK(s.Take(2100, true, &expired).action == Action::kNone);
    // a newer press replaces an older one
    s.Submit(Start(5), 0); s.Submit(Stop(), 100);
    CHECK(s.Take(200, true, &expired).action == Action::kStop);
    // she never goes idle: it expires after kActionWaitMs, once
    s.Submit(Start(15), 10000);
    CHECK(s.Take(10000 + kActionWaitMs - 1, false, &expired).action == Action::kNone && !expired);
    CHECK(s.Take(10000 + kActionWaitMs, true, &expired).action == Action::kNone && expired && !s.Pending());   // too late even if idle now
    CHECK(s.Take(10000 + kActionWaitMs + 1, true, &expired).action == Action::kNone && !expired);
    // junk is never queued
    s.Submit(Command(), 0); s.Submit(Start(0), 0); s.Submit(Start(999), 0);
    CHECK(!s.Pending());
}

static void TestReplyDrivesTheBadge() {
    // a start reply from the Pi, parsed and fed to the Tracker, shows the countdown at once
    const std::string json = "{\"state\":\"running\",\"remaining_s\":1500,\"duration_s\":1500,\"rev\":3,\"id\":1796000000,\"label\":\"\",\"finished_ago_s\":0}";
    int st = 0; std::string body;
    CHECK(Resp("HTTP/1.0 200 OK\r\nContent-Length: " + std::to_string(json.size()) + "\r\n\r\n" + json, &st, &body));
    Snapshot snap;
    CHECK(ClassifyStatus(st) == Outcome::kOk && ParseSnapshot(body.data(), body.size(), &snap));
    Tracker t;
    t.OnSnapshot(snap, 1000);
    Frame f = t.Tick(1000);
    CHECK(f.view == View::kRunning && f.remaining_s == 1500);
    // and a stop reply hides it
    const std::string stopped = "{\"state\":\"stopped\",\"remaining_s\":1200,\"duration_s\":1500,\"rev\":4,\"id\":1796000000}";
    CHECK(ParseSnapshot(stopped.data(), stopped.size(), &snap));
    t.OnSnapshot(snap, 5000);
    CHECK(t.Tick(5000).view == View::kHidden);
    // the presets the page offers are exactly what the server accepts
    for (int m : kPresetMinutes) CHECK(!BuildCommandBody(Start(m)).empty());
}

int main() {
    TestPresetsAndToken(); TestBody(); TestPostRequest(); TestResponse(); TestClassify(); TestTexts(); TestSlot(); TestReplyDrivesTheBadge();
    std::printf("%d checks, %d failed\n", g_run, g_fail);
    return g_fail ? 1 : 0;
}
