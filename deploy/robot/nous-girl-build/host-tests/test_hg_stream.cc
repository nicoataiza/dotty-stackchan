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
    c.provisioned = true;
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
    c.provisioned = false;                       // no stream key / certificate: say that first (the fix is USB)
    CHECK(CheckStart(c) == Refusal::kNotProvisioned);
    CHECK(std::string(RefusalCode(Refusal::kNotProvisioned)) == "not_provisioned");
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
    // the pinned certificate: a DER SEQUENCE of a plausible size
    std::string der(400, '\x01');
    der[0] = '\x30';
    CHECK(CertLooksDer(der) && !CertLooksDer("") && !CertLooksDer(der.substr(0, 99)) && !CertLooksDer(std::string(3000, '\x30')));
    std::string pem = der;
    pem[0] = '-';
    CHECK(!CertLooksDer(pem));
    const std::string ota = "http://192.0.2.10:8003/xiaozhi/ota/";
    Endpoint e;
    // only TLS, only the host she polls, only port 8443, only the stream key, only the pinned certificate
    CHECK(PickEndpoint(ota, kKey, der, &e) && e.host == "192.0.2.10" && e.port == kTlsPort && kTlsPort == 8443 &&
          e.path == "/mcp/vision/stream" && e.token == kKey && e.ca_der == der);
    CHECK(PickEndpoint("http://stackchan-pi.local:8003/xiaozhi/ota/", kKey, der, &e) && e.host == "stackchan-pi.local");
    Endpoint untouched;
    untouched.host = "keep";
    CHECK(!PickEndpoint(ota, "", der, &untouched) && untouched.host == "keep");        // no stream key: no stream
    CHECK(!PickEndpoint(ota, kKey, "", &untouched) && untouched.host == "keep");       // no certificate: no stream
    CHECK(!PickEndpoint("", kKey, der, &untouched));                                    // no server set
    CHECK(!PickEndpoint("https://api.tenclass.net/xiaozhi/ota/", kKey, der, &untouched));   // never a cloud server
    CHECK(!PickEndpoint("http://user@pi/xiaozhi/ota/", kKey, der, &untouched) && untouched.host == "keep");
    std::string head;
    CHECK(RequestHead(e.host, e.port, e.path, e.token, "aa:bb", "id", &head) &&
          head.find("Host: stackchan-pi.local:8443\r\n") != std::string::npos);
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

static const std::string kOkHead = "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nTransfer-Encoding: chunked\r\n\r\n";

static std::string Chunk(const std::string& body) {
    char n[16];
    std::snprintf(n, sizeof(n), "%zx\r\n", body.size());
    return n + body + "\r\n";
}

static void TestReplyReader() {
    int y = 0, p = 0;
    {   // the Pi's open reply: head moves, newest wins, then a stop
        ReplyReader r;
        r.Feed(kOkHead.data(), kOkHead.size());
        CHECK(!r.Ended() && !r.TakeHead(&y, &p));
        const std::string a = Chunk("H 10 20\n") + Chunk("H -128 87\n");
        r.Feed(a.data(), a.size());
        CHECK(!r.Ended() && r.TakeHead(&y, &p) && y == -128 && p == 87 && !r.TakeHead(&y, &p));
        const std::string b = Chunk("S\n");
        r.Feed(b.data(), b.size());
        CHECK(r.Ended());
    }
    {   // byte by byte (a line split across reads) and the last chunk
        ReplyReader r;
        const std::string all = kOkHead + Chunk("H 5 3\n") + "0\r\n\r\n";
        bool got = false;
        for (char c : all) {
            r.Feed(&c, 1);
            if (r.TakeHead(&y, &p)) got = (y == 5 && p == 3);
        }
        CHECK(got && r.Ended());
    }
    {   // out of range or malformed head lines are ignored, not acted on, and do not end it
        ReplyReader r;
        r.Feed(kOkHead.data(), kOkHead.size());
        for (const char* bad : {"H 129 10\n", "H 0 2\n", "H 0 88\n", "H 1\n", "H a b\n", "H 1 2 3\n", "H 1  2\n",
                                "H 12345 3\n", "H --1 3\n", "Hx 1 3\n", "X 1 2\n"}) {
            const std::string c = Chunk(bad);
            r.Feed(c.data(), c.size());
        }
        CHECK(!r.Ended() && !r.TakeHead(&y, &p));
    }
    {   // an error status, or an older Pi's final JSON reply, stops her (fail safe)
        ReplyReader r;
        const std::string e = "HTTP/1.1 401 Unauthorized\r\nContent-Length: 2\r\n\r\n{}";
        r.Feed(e.data(), e.size());
        CHECK(r.Ended());
        ReplyReader old;
        const std::string j = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 20\r\n\r\n{\"success\":true}";
        old.Feed(j.data(), j.size());
        CHECK(!old.Ended());   // the caller sees EOF right after and stops
    }
    {   // a header block or a line that is too long: stop
        ReplyReader r;
        const std::string big(2000, 'x');
        r.Feed(big.data(), big.size());
        CHECK(r.Ended());
        ReplyReader l;
        l.Feed(kOkHead.data(), kOkHead.size());
        const std::string longline(100, 'H');
        l.Feed(longline.data(), longline.size());
        CHECK(l.Ended());
    }
    CHECK(kFrameSendDeadlineMs >= 2 * kSocketTimeoutMs && kSocketTimeoutMs >= 500);
    // the camera waits for a conversation to close (her reply takes a few seconds) but not forever
    CHECK(kIdleWaitMs >= 10000 && kIdleWaitMs <= 30000 && std::string(kWhyConversation) == "a conversation started");
}

int main() {
    TestClampSeconds();
    TestCheckStart();
    TestEndpoint();
    TestWakeRequest();
    TestReplyReader();
    TestRequestHead();
    TestFraming();
    TestSleep();
    TestSession();
    TestEndChat();
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
