// Host-side test of the cam-udp.patch rules in hg_stream_logic.h (after camera-stream, link-resilience, cam-udp).
// g++ -std=c++17 -I<core-s3 headers>. Prints the header and nonce of one datagram for tests/test_cam_udp_patch.py to
// compare with the Pi's Python side. AI-drafted (Claude Opus 5.5); human review pending.
#include "hg_stream_logic.h"

#include <cstdio>
#include <string>

using namespace hg_stream;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static const std::string kOkHead = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n";
static const std::string kKey = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f";

static std::string Chunk(const std::string& body) {
    char n[16];
    std::snprintf(n, sizeof(n), "%zx\r\n", body.size());
    return n + body + "\r\n";
}

static void TestUdpLine() {
    UdpSession s;
    CHECK(ParseUdpLine("8444 0badf00d " + kKey, &s) && s.port == 8444 && s.session == 0x0badf00d);
    CHECK(s.key[0] == 0x00 && s.key[1] == 0x01 && s.key[31] == 0x1f);
    UdpSession untouched;
    untouched.port = 7;
    for (const std::string& bad : {std::string("0 0badf00d ") + kKey, std::string("65536 0badf00d ") + kKey,
                                  std::string("8444 00000000 ") + kKey, std::string("8444 0badf00 ") + kKey,
                                  std::string("8444 0badf00d ") + kKey.substr(2), std::string("8444 0badf00d ") + kKey + "0",
                                  std::string("8444 0badf00g ") + kKey, std::string("8444 0badf00d ") + "zz" + kKey.substr(2),
                                  std::string("8444  0badf00d ") + kKey, std::string(""), std::string("8444")}) {
        CHECK(!ParseUdpLine(bad, &untouched) && untouched.port == 7);
    }
    s.Wipe();
    bool zero = s.port == 0 && s.session == 0;
    for (uint8_t b : s.key) zero = zero && b == 0;
    CHECK(zero);
}

static void TestReplyReaderUdp() {
    {   // the "U" line comes first; head moves and the stop still work after it; the key is handed over once
        ReplyReader r;
        const std::string all = kOkHead + Chunk("U 8444 0badf00d " + kKey + "\n") + Chunk("H 10 20\n");
        r.Feed(all.data(), all.size());
        UdpSession s;
        int y = 0, p = 0;
        CHECK(!r.Ended() && r.TakeUdp(&s) && s.port == 8444 && s.session == 0x0badf00d && s.key[31] == 0x1f);
        CHECK(!r.TakeUdp(&s));
        CHECK(r.TakeHead(&y, &p) && y == 10 && p == 20);
        const std::string again = Chunk("U 9000 12345678 " + kKey + "\n");   // a second offer is ignored
        r.Feed(again.data(), again.size());
        CHECK(!r.TakeUdp(&s) && !r.Ended());
        const std::string stop = Chunk("S\n");
        r.Feed(stop.data(), stop.size());
        CHECK(r.Ended());
    }
    {   // a malformed offer is ignored (she streams over TLS) and does not end the stream
        ReplyReader r;
        const std::string all = kOkHead + Chunk("U 8444 nothex!! " + kKey + "\n");
        r.Feed(all.data(), all.size());
        UdpSession s;
        CHECK(!r.Ended() && !r.TakeUdp(&s));
    }
    {   // byte by byte
        ReplyReader r;
        const std::string all = kOkHead + Chunk("U 8444 0badf00d " + kKey + "\n");
        for (char c : all) r.Feed(&c, 1);
        UdpSession s;
        CHECK(r.TakeUdp(&s) && s.session == 0x0badf00d);
    }
    {   // lines are still bounded
        ReplyReader r;
        r.Feed(kOkHead.data(), kOkHead.size());
        const std::string longline(200, 'U');
        r.Feed(longline.data(), longline.size());
        CHECK(r.Ended());
    }
}

static void TestPacking() {
    CHECK(UdpParts(0) == 1 && UdpParts(1) == 1 && UdpParts(kUdpPartBytes) == 1 && UdpParts(kUdpPartBytes + 1) == 2);
    CHECK(UdpParts(kUdpPartBytes * kUdpMaxParts) == kUdpMaxParts && UdpParts(kUdpPartBytes * kUdpMaxParts + 1) == 0);
    CHECK(kUdpHeaderBytes + kUdpPartBytes + kUdpTagBytes <= 1472);   // one datagram, no IP fragmentation
    uint8_t h[kUdpHeaderBytes], n[kUdpNonceBytes];
    PackUdpHeader(0x0badf00d, 0x01020304, 2, 3, h);
    UdpNonce(h, n);
    const uint8_t want_h[] = {'H', 'G', 'V', '1', 0x0b, 0xad, 0xf0, 0x0d, 1, 2, 3, 4, 2, 3};
    const uint8_t want_n[] = {0x0b, 0xad, 0xf0, 0x0d, 1, 2, 3, 4, 2, 3, 0, 0};
    bool same = true;
    for (size_t i = 0; i < sizeof(want_h); ++i) same = same && h[i] == want_h[i];
    for (size_t i = 0; i < sizeof(want_n); ++i) same = same && n[i] == want_n[i];
    CHECK(same);
    std::printf("header ");
    for (uint8_t b : h) std::printf("%02x", b);
    std::printf("\nnonce ");
    for (uint8_t b : n) std::printf("%02x", b);
    std::printf("\n");
}

static void TestRequestHeadUdp() {
    std::string h;
    CHECK(RequestHead("pi.local", 8443, "/mcp/vision/stream", "tok", "aa:bb", "id", &h, true) &&
          h.find("X-HG-Transport: udp\r\n") != std::string::npos);
    CHECK(RequestHead("pi.local", 8443, "/mcp/vision/stream", "tok", "aa:bb", "id", &h) &&
          h.find("X-HG-Transport") == std::string::npos);
}

int main() {
    TestUdpLine();
    TestReplyReaderUdp();
    TestPacking();
    TestRequestHeadUdp();
    std::printf("%d/%d checks passed\n", g_run - g_fail, g_run);
    return g_fail == 0 ? 0 : 1;
}
