// Host-side test of hg_stream_logic.h and hg_end_chat.h (camera-stream.patch):
// g++ -std=c++17 -I<core-s3 headers> -I<main headers>. AI-drafted (Claude Opus 5.5); human review pending.
#include "hg_stream_logic.h"
#include "hg_end_chat.h"

#include <cstdio>
#include <string>

using namespace hg_stream;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static void TestClampSeconds() {
    CHECK(ClampSeconds(-5) == kMinSeconds);
    CHECK(ClampSeconds(9) == 10 && ClampSeconds(10) == 10 && ClampSeconds(300) == 300);
    CHECK(ClampSeconds(600) == 600 && ClampSeconds(601) == 600 && ClampSeconds(1 << 30) == 600);
}

static StartCheck Good() {
    StartCheck c;
    c.camera_enabled = true;
    c.wake_engine = "microWakeWord";
    c.internal_free = kStartInternalFree;
    c.internal_largest = kStartInternalLargest;
    c.server_known = true;
    return c;
}

static void TestCheckStart() {
    CHECK(CheckStart(Good()) == Refusal::kNone);
    StartCheck c = Good();
    c.camera_enabled = false;
    c.wake_engine = "MultiNet";   // the first reason wins
    CHECK(CheckStart(c) == Refusal::kCameraOff);
    for (const char* engine : {"MultiNet", "none", "", "microwakeword"}) {
        c = Good();
        c.wake_engine = engine;
        CHECK(CheckStart(c) == Refusal::kWakeEngine);
    }
    c = Good();
    c.wake_engine = nullptr;
    CHECK(CheckStart(c) == Refusal::kWakeEngine);
    c = Good();
    c.server_known = false;
    CHECK(CheckStart(c) == Refusal::kNoServer);
    c = Good();
    c.internal_free = kStartInternalFree - 1;
    CHECK(CheckStart(c) == Refusal::kLowMemory);
    c = Good();
    c.internal_largest = kStartInternalLargest - 1;
    CHECK(CheckStart(c) == Refusal::kLowMemory);
    CHECK(std::string(RefusalCode(Refusal::kWakeEngine)) == "wake_engine");
    CHECK(std::string(RefusalCode(Refusal::kNone)).empty());
    CHECK(ShouldStopForMemory(kStopInternalFree - 1) && !ShouldStopForMemory(kStopInternalFree));
    CHECK(kStopInternalFree < kStartInternalFree);   // a stream that just started is never stopped at once
}

static void TestStreamUrl() {
    std::string u;
    CHECK(StreamUrlFromExplain("http://192.0.2.10:8003/mcp/vision/explain", &u) && u == "http://192.0.2.10:8003/mcp/vision/stream");
    CHECK(StreamUrlFromExplain("http://pi.local/mcp/vision/explain?x=1", &u) && u == "http://pi.local/mcp/vision/stream");
    CHECK(StreamUrlFromExplain("http://pi.local:8003/explain", &u) && u == "http://pi.local:8003/stream");
    u = "unchanged";
    const char* bad[] = {"", "https://api.example.invalid/mcp/vision/explain", "http://pi.local:8003/mcp/vision/",
                         "http://pi.local:8003/mcp/vision/explainer", "http://pi.local:8003", "http://pi.local:8003/explain/",
                         "http://user@pi/mcp/vision/explain", "http://pi.local:8003/mcp/vision%0d/explain",
                         "http://pi.local:8003/a b/explain", "ftp://pi/mcp/vision/explain", "http://pi:0/explain"};
    for (const char* b : bad) CHECK(!StreamUrlFromExplain(b, &u));
    CHECK(u == "unchanged");
}

static void TestRequestHead() {
    std::string h;
    CHECK(RequestHead("pi.local", 8003, "/mcp/vision/stream", "tok", "aa:bb", "uuid-1", &h));
    CHECK(h.rfind("POST /mcp/vision/stream HTTP/1.1\r\nHost: pi.local:8003\r\n", 0) == 0);
    CHECK(h.find("Content-Type: multipart/x-mixed-replace; boundary=hgframe\r\n") != std::string::npos);
    CHECK(h.find("Transfer-Encoding: chunked\r\n") != std::string::npos);
    CHECK(h.find("Authorization: Bearer tok\r\n") != std::string::npos);
    CHECK(h.find("Device-Id: aa:bb\r\nClient-Id: uuid-1\r\n") != std::string::npos);
    CHECK(h.size() >= 4 && h.compare(h.size() - 4, 4, "\r\n\r\n") == 0);
    CHECK(RequestHead("pi", 80, "/s", "", "", "", &h) && h.find("Host: pi\r\n") != std::string::npos &&
          h.find("Authorization") == std::string::npos && h.find("Device-Id") == std::string::npos);
    CHECK(!RequestHead("pi", 80, "/s", "tok\r\nX-Evil: 1", "d", "c", &h));
    CHECK(!RequestHead("pi", 80, "/s", "tok", "d\n", "c", &h));
    CHECK(!RequestHead("pi", 80, "/s", std::string(513, 'a'), "d", "c", &h));
    CHECK(!RequestHead("pi", 80, "/s", std::string("t\x7f"), "d", "c", &h));
}

static void TestFraming() {
    CHECK(PartHead(1234) == "--hgframe\r\nContent-Type: image/jpeg\r\nContent-Length: 1234\r\n\r\n");
    CHECK(ChunkHead(0) == "0\r\n" && ChunkHead(255) == "ff\r\n" && ChunkHead(70000) == "11170\r\n");
    CHECK(FrameChunkSize(1234) == PartHead(1234).size() + 1234 + 2);
    // A whole frame, assembled as the task sends it, decodes as one chunk holding exactly one part.
    const std::string jpeg = "\xff\xd8 fake \xff\xd9";
    const std::string wire = ChunkHead(FrameChunkSize(jpeg.size())) + PartHead(jpeg.size()) + jpeg + "\r\n" + "\r\n";
    const size_t eol = wire.find("\r\n");
    const size_t n = std::stoul(wire.substr(0, eol), nullptr, 16);
    CHECK(wire.size() == eol + 2 + n + 2);
    CHECK(wire.compare(eol + 2 + n, 2, "\r\n") == 0);
    const std::string t = Trailer();
    CHECK(t == "d\r\n--hgframe--\r\n\r\n0\r\n\r\n");
}

static void TestSleep() {
    CHECK(SleepMs(1000, 1000) == kFrameIntervalMs);
    CHECK(SleepMs(1000, 1100) == kFrameIntervalMs - 100);
    CHECK(SleepMs(1000, 1000 + kFrameIntervalMs) == kMinSleepMs);
    CHECK(SleepMs(1000, 5000) == kMinSleepMs);
}

static void TestSession() {
    Session s;
    CHECK(!s.Running() && !s.KeepGoing(0) && s.RemainingS(0) == 0);
    CHECK(s.Arm(1000, 300));                  // first arm starts the task
    CHECK(s.Running() && s.KeepGoing(1000) && s.KeepGoing(300999) && !s.KeepGoing(301000));
    CHECK(s.RemainingS(1000) == 300 && s.RemainingS(300500) == 1);
    CHECK(!s.Arm(2000, 5));                   // re-arm while running: no second task; clamped to 10 s from now
    CHECK(s.KeepGoing(11999) && !s.KeepGoing(12000));
    s.RequestStop();
    CHECK(!s.KeepGoing(3000));
    CHECK(!s.Finish(3000) && !s.Running());   // stopped: the task parks
    CHECK(s.Arm(4000, 60) && s.KeepGoing(4000));   // a new arm after it parked starts it again
    // The task saw "time is up", but an arm arrived before it finished: it must go round again, not drop the request.
    Session r;
    CHECK(r.Arm(0, 10));
    CHECK(!r.KeepGoing(10000));
    CHECK(!r.Arm(10000, 30));                 // still marked running, so the arm does not notify the task
    CHECK(r.Finish(10001) && r.Running());    // ... so Finish says "again"
    CHECK(!r.Finish(40001) && !r.Running());
}

static void TestEndChat() {
    hg_end_chat::Flag f;
    CHECK(!f.Take(0));                        // never armed
    f.Arm(1000);
    CHECK(f.Take(1000 + hg_end_chat::kWindowMs));
    CHECK(!f.Take(1000));                     // taken once only
    f.Arm(1000);
    CHECK(!f.Take(1001 + hg_end_chat::kWindowMs));   // too old: a later chat is never cut short
    CHECK(!f.Take(2000));                     // and the stale flag is gone
    f.Arm(5000);
    CHECK(!f.Take(4999));                     // a clock before the arm is not trusted
    f.Arm(5000);
    f.Clear();
    CHECK(!f.Take(5001));
    CHECK(&hg_end_chat::Get() == &hg_end_chat::Get());
    hg_end_chat::Flag q;
    CHECK(!q.Pending(100));
    q.Arm(100);
    CHECK(q.Pending(100) && q.Pending(100 + hg_end_chat::kWindowMs) && !q.Pending(101 + hg_end_chat::kWindowMs));
    CHECK(!q.Pending(99));
    CHECK(q.Pending(150) && q.Take(150) && !q.Pending(150));   // peeking does not take it; taking clears it
    CHECK(!hg_end_chat::SleepFace().exchange(false));
    hg_end_chat::SleepFace().store(true);
    CHECK(hg_end_chat::SleepFace().exchange(false) && !hg_end_chat::SleepFace().load());   // one-shot
}

static const std::string kKey = "0123456789abcdef0123456789ABCDEF0123456789abcdef0123456789abcdef";

static void TestEndpoint() {
    CHECK(KeyLooksValid(kKey));
    CHECK(!KeyLooksValid("") && !KeyLooksValid(kKey.substr(1)) && !KeyLooksValid(kKey + "0"));
    CHECK(!KeyLooksValid(kKey.substr(0, 63) + "g") && !KeyLooksValid(kKey.substr(0, 63) + "\n"));
    std::string u;
    CHECK(StreamUrlFromOta("http://192.0.2.10:8003/xiaozhi/ota/", &u) && u == "http://192.0.2.10:8003/mcp/vision/stream");
    CHECK(!StreamUrlFromOta("https://api.tenclass.net/xiaozhi/ota/", &u) && !StreamUrlFromOta("", &u));
    const std::string ota = "http://192.0.2.10:8003/xiaozhi/ota/", explain = "http://192.0.2.10:8003/mcp/vision/explain";
    Endpoint e;
    // the apps key wins: it never expires, so a wake from idle works hours later or right after a reboot
    CHECK(PickEndpoint(ota, kKey, explain, "jwt", &e) && e.token == kKey && std::string(e.via) == "apps key" &&
          e.url == "http://192.0.2.10:8003/mcp/vision/stream");
    CHECK(PickEndpoint(ota, kKey, "", "", &e) && e.token == kKey);              // no conversation since boot: fine
    CHECK(PickEndpoint(ota, "", explain, "jwt", &e) && e.token == "jwt" && std::string(e.via) == "vision token");
    CHECK(PickEndpoint("", kKey, explain, "jwt", &e) && e.token == "jwt");      // no server set: the vision URL
    Endpoint untouched;
    untouched.url = "keep";
    CHECK(!PickEndpoint("", "", "", "", &untouched) && untouched.url == "keep");
    CHECK(!PickEndpoint("https://cloud/xiaozhi/ota/", kKey, "https://cloud/mcp/vision/explain", "t", &untouched));
}

static void TestWakeRequest() {
    WakeRequest w;
    auto parse = [&](const std::string& b) { w = WakeRequest{}; return ParseWakeRequest(b.data(), b.size(), &w); };
    CHECK(parse("{\"state\":\"idle\",\"remaining_s\":0,\"cam_req\":123456,\"cam_s\":120}") && w.id == 123456 && w.seconds == 120);
    CHECK(parse("{\"cam_req\": 7 }") && w.id == 7 && w.seconds == kDefaultSeconds);     // seconds missing: the default
    CHECK(parse("{ \"cam_req\" : 2147483647 , \"cam_s\" : 99999 }") && w.id == 2147483647u && w.seconds == kMaxSeconds);
    CHECK(parse("{\"cam_req\":9,\"cam_s\":1}") && w.seconds == kMinSeconds);
    CHECK(!parse("{\"state\":\"idle\",\"remaining_s\":0}"));                           // no request: the usual reply
    CHECK(!parse("{\"cam_req\":0}") && !parse("{\"cam_req\":2147483648}") && !parse("{\"cam_req\":-5}"));
    CHECK(!parse("{\"cam_req\":12345678901}") && !parse("{\"cam_req\":1.5}") && !parse("{\"cam_req\":\"5\"}"));
    CHECK(!parse("{\"label\":\"x\\\",\\\"cam_req\\\":5\"}"));                   // inside a string value: not a key
    CHECK(!parse("{\"label\":\"say \\\"cam_req\\\":5 now\"}"));
    CHECK(!parse("{\"xcam_req\":5}") && !parse("{\"cam_reqx\":5}"));
    CHECK(!ParseWakeRequest(nullptr, 5, &w) && !ParseWakeRequest("{}", 0, &w));
    WakeGate g;
    CHECK(!g.Take(0));
    CHECK(g.Take(42) && !g.Take(42) && !g.Take(42));   // the Pi repeats the request on every poll: one stream
    CHECK(g.Take(43) && g.Take(42));                    // a new press is a new id
}

int main() {
    TestClampSeconds();
    TestCheckStart();
    TestStreamUrl();
    TestEndpoint();
    TestWakeRequest();
    TestRequestHead();
    TestFraming();
    TestSleep();
    TestSession();
    TestEndChat();
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
