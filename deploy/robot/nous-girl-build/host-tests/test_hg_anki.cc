// Host-side test of hg_anki_logic.h (Settings > Flashcards: the requests, the deck-list parser, the name shortening, the reply
// classes, the page text and the one-slot queue): g++ -std=c++17 -I<dir with hg_timer_logic.h, hg_timer_menu_logic.h and
// hg_anki_logic.h>. Run under -fsanitize=address,undefined. Deck names here are made up.
// AI-drafted (Claude Sonnet 5.5); human review pending.
#include "hg_anki_logic.h"

#include <cstdio>

using namespace hg_anki;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static const std::string kKey(64, 'b');
static const std::string kMac = "aa:bb:cc:dd:ee:ff";

static bool Parse(const std::string& body, DeckList* l) { return ParseDeckList(body.data(), body.size(), l); }
static std::string Title(const std::string& utf8, size_t i = 0) { return MakeShortName(utf8, i).title; }
static std::string Hint(const std::string& utf8, size_t i = 0) { return MakeShortName(utf8, i).hint; }

static void TestAsciiFold() {
    CHECK(AsciiOnly("Plain name") == "Plain name");
    CHECK(AsciiOnly("\xF0\x9F\x90\x8D Snakes") == "Snakes");                       // emoji: dropped, the space after it trimmed
    CHECK(AsciiOnly("Snakes \xF0\x9F\x90\x8D") == "Snakes");
    CHECK(AsciiOnly("a \xF0\x9F\x90\x8D b") == "a b");                             // one space, not two
    CHECK(AsciiOnly("Caf\xC3\xA9 cr\xC3\xA8me") == "Cafe creme");                  // Latin-1 letters fold to the plain letter
    CHECK(AsciiOnly("\xC3\x80\xC3\x9F\xC3\xBF") == "AsY" || AsciiOnly("\xC3\x80\xC3\x9F\xC3\xBF") == "Asy");
    CHECK(AsciiOnly("\xC3\x97 \xC3\xB7") == "");                                    // x and / signs: nothing to show
    CHECK(AsciiOnly("\xE6\x97\xA5\xE6\x9C\xAC\xE8\xAA\x9E") == "");                // CJK: nothing the font can draw
    CHECK(AsciiOnly("\xC2\xA9 2026") == "2026");                                    // a non-letter Latin-1 sign
    CHECK(AsciiOnly("std\\:\\:array") == "std::array");                             // Anki's escaped colons
    CHECK(AsciiOnly("a\\b") == "a\\b" && AsciiOnly("end\\") == "end\\");            // a lone backslash stays
    CHECK(AsciiOnly("  tab\there \n x  ") == "tab here x");                         // control characters become one space
    CHECK(AsciiOnly("") == "" && AsciiOnly("   ") == "");
    // broken UTF-8 never reads past the end and never produces junk
    CHECK(AsciiOnly("\xF0\x9F") == "" && AsciiOnly("ok\xE6") == "ok" && AsciiOnly("\x80\x80ok") == "ok" && AsciiOnly("\xC3") == "");
    CHECK(AsciiOnly("\xC3(") == "(");                                                // a lead byte with no continuation: skipped alone
    CHECK(AsciiOnly(std::string("a\0b", 3)) == "a b");                              // an embedded NUL is a control character
    const std::string out = AsciiOnly("\x01\x02 A \x7F B");
    for (char c : out) CHECK(c >= 0x20 && c < 0x7F);
}

static void TestShortNames() {
    CHECK(Title("Garden") == "Garden" && Hint("Garden") == "");
    CHECK(Title("Garden::Herbs") == "Herbs" && Hint("Garden::Herbs") == "Garden");
    CHECK(Title("Garden::Herbs::Basil") == "Basil" && Hint("Garden::Herbs::Basil") == "Garden/Herbs");
    CHECK(Title("A::B::C::D") == "D" && Hint("A::B::C::D") == "A/C");                // root and parent; the middle is dropped
    CHECK(Title("Maths \xF0\x9F\xA7\xAE::Algebra") == "Algebra" && Hint("Maths \xF0\x9F\xA7\xAE::Algebra") == "Maths");
    CHECK(Title("\xF0\x9F\xA7\xAE::Algebra") == "Algebra" && Hint("\xF0\x9F\xA7\xAE::Algebra") == "");   // an emoji-only parent vanishes
    CHECK(Title("Garden::\xF0\x9F\x8C\xB9") == "Garden" && Hint("Garden::\xF0\x9F\x8C\xB9") == "");      // an emoji-only leaf: the parent is the title
    CHECK(Title("std\\:\\:array") == "std::array");
    CHECK(Title("\xE6\x97\xA5\xE6\x9C\xAC", 6) == "Deck 7" && Hint("\xE6\x97\xA5\xE6\x9C\xAC", 6) == "");  // nothing displayable
    CHECK(Title("", 0) == "Deck 1" && Title("::", 2) == "Deck 3" && Title("::::", 0) == "Deck 1");
    CHECK(Title("a::::b") == "b" && Hint("a::::b") == "a");                        // an empty part is skipped
    CHECK(Title(std::string(100, 'x')) == std::string(23, 'x') + "...");           // clipped to kMaxTitle with dots
    CHECK(Title(std::string(26, 'x')) == std::string(26, 'x'));                     // exactly the limit: untouched
    CHECK(Title(std::string(27, 'x')).size() == kMaxTitle);
    CHECK(Hint(std::string(100, 'p') + "::leaf").size() == kMaxHint && Hint(std::string(100, 'p') + "::leaf").substr(27) == "...");
    for (size_t i = 0; i < 256; ++i) {                                              // every single byte as a name: ASCII out, never a crash
        const std::string n(1, static_cast<char>(i));
        for (char c : Title(n)) CHECK(c >= 0x20 && c < 0x7F);
    }
    CHECK(DueText(0) == "0" && DueText(7) == "7" && DueText(999) == "999" && DueText(1000) == "999+" && DueText(1047) == "999+" && DueText(-5) == "0");
}

static void TestDecode() {
    std::string out;
    CHECK(DecodeName("Garden", &out) && out == "Garden");
    CHECK(DecodeName("a\\\"b\\\\c\\/d", &out) && out == "a\"b\\c/d");
    CHECK(DecodeName("t\\tn\\nr\\rb\\bf\\f", &out) && out == "t n r b f ");
    CHECK(DecodeName("\\u00e9", &out) && out == "\xC3\xA9");
    CHECK(DecodeName("\\u65E5", &out) && out == "\xE6\x97\xA5");
    CHECK(DecodeName("\\ud83e\\uddee", &out) && out == "\xF0\x9F\xA7\xAE");        // a surrogate pair is one character
    CHECK(DecodeName("\\ud83e", &out) && out == "\xEF\xBF\xBD");                    // a lone high surrogate: U+FFFD
    CHECK(DecodeName("\\ud83ex", &out) && out == "\xEF\xBF\xBD" "x");
    CHECK(DecodeName("\\ud83e\\u0041", &out) && out == "\xEF\xBF\xBD" "A");         // high surrogate then a normal escape
    CHECK(DecodeName("\\udc00", &out) && out == "\xEF\xBF\xBD");                    // a lone low surrogate
    CHECK(DecodeName("raw \xF0\x9F\xA7\xAE utf8", &out) && out == "raw \xF0\x9F\xA7\xAE utf8");
    CHECK(!DecodeName("bad \\q", &out) && !DecodeName("trail\\", &out) && !DecodeName("\\u12", &out) && !DecodeName("\\u12G4", &out));
    CHECK(!DecodeName("quote\"inside", &out) && !DecodeName("ctl\x01", &out) && !DecodeName("nl\n", &out));
    CHECK(DecodeName("", &out) && out.empty());
    CHECK(Title(out = "") == "Deck 1");
}

static void TestValidRawName() {
    CHECK(ValidRawName("Garden") && ValidRawName("a\\\"b") && ValidRawName("\xF0\x9F\xA7\xAE") && ValidRawName("\\ud83e\\uddee"));
    CHECK(!ValidRawName("") && !ValidRawName("a\"b") && !ValidRawName("a\\") && !ValidRawName("a\nb") && !ValidRawName("a\\xb"));
    CHECK(ValidRawName(std::string(kMaxRawName, 'a')) && !ValidRawName(std::string(kMaxRawName + 1, 'a')));
}

static const char* kList =
    "{\"sel\":\"Garden::Herbs\",\"age_s\":412,\"decks\":[{\"n\":\"Garden\",\"d\":3},{\"n\":\"Garden::Herbs\",\"d\":2},"
    "{\"n\":\"Chess\",\"d\":1047},{\"n\":\"\xF0\x9F\xA7\xAE Maths \\\"hard\\\"\",\"d\":0}]}";

static void TestParse() {
    DeckList l;
    CHECK(Parse(kList, &l));
    CHECK(l.decks.size() == 4 && l.age_s == 412 && l.sel_raw == "Garden::Herbs" && l.selected == 1);
    CHECK(l.decks[0].raw == "Garden" && l.decks[0].due == 3 && l.decks[2].due == 1047);
    CHECK(l.decks[3].raw == "\xF0\x9F\xA7\xAE Maths \\\"hard\\\"");                  // the raw token is kept byte for byte
    CHECK(ShortOf(l.decks[3], 3).title == "Maths \"hard\"");
    CHECK(ShortOf(l.decks[1], 1).title == "Herbs" && ShortOf(l.decks[1], 1).hint == "Garden");
    // order of keys and extra scalar keys do not matter
    CHECK(Parse(" { \"x\" : true , \"decks\" : [ { \"d\" : 4 , \"extra\":null, \"n\" : \"A\" } ] , \"age_s\": -1 , \"sel\" : \"\" } ", &l));
    CHECK(l.decks.size() == 1 && l.decks[0].due == 4 && l.age_s == -1 && l.selected == -1 && l.sel_raw.empty());
    CHECK(Parse("{\"decks\":[]}", &l) && l.decks.empty() && l.age_s == -1);
    CHECK(Parse("{\"sel\":\"Gone\",\"decks\":[{\"n\":\"A\",\"d\":1}]}", &l) && l.selected == -1);   // a pick that is not in the list
    CHECK(Parse("{\"decks\":[{\"n\":\"A\"}]}", &l) && l.decks[0].due == 0);                          // no count: zero
    CHECK(Parse("{\"decks\":[{\"n\":\"A\",\"d\":-5},{\"n\":\"B\",\"d\":99999999999}]}", &l) && l.decks[0].due == 0 && l.decks[1].due == kMaxDue);
    CHECK(Parse("{\"age_s\":99999999999,\"decks\":[]}", &l) && l.age_s == 2000000000);
    // the same name twice: the first one is the selected one
    CHECK(Parse("{\"sel\":\"A\",\"decks\":[{\"n\":\"B\"},{\"n\":\"A\"},{\"n\":\"A\"}]}", &l) && l.selected == 1);
}

static void TestParseRefusals() {
    DeckList keep;
    keep.age_s = 77;
    const char* bad[] = {
        "", "{", "}", "[]", "null", "{}", "{\"sel\":\"A\"}", "{\"decks\":5}", "{\"decks\":{}}", "{\"decks\":[5]}", "{\"decks\":[[]]}",
        "{\"decks\":[{}]}", "{\"decks\":[{\"d\":1}]}", "{\"decks\":[{\"n\":\"\"}]}", "{\"decks\":[{\"n\":5}]}", "{\"decks\":[{\"n\":\"A\",\"d\":\"x\"}]}",
        "{\"decks\":[{\"n\":\"A\"},]}", "{\"decks\":[{\"n\":\"A\",}]}", "{\"decks\":[{\"n\":\"A\"} {\"n\":\"B\"}]}", "{\"decks\":[{\"n\":\"A\"}]",
        "{\"decks\":[{\"n\":\"A\"}]} x", "{\"decks\":[{\"n\":\"A\"}]}}", "{\"decks\":[{\"n\":\"A\"}],\"y\":{}}", "{\"decks\":[{\"n\":\"A\"}],\"y\":[1]}",
        "{\"decks\":[{\"n\":\"A\",\"z\":{}}]}", "{\"decks\":[{\"n\":\"unterminated}]}", "{\"decks\":[{\"n\":\"bad\\q\"}]}", "{\"decks\":[{\"n\":\"a\\u12\"}]}",
        "{\"decks\":[{\"n\":\"ctl\x01\"}]}", "{\"sel\":5,\"decks\":[]}", "{\"age_s\":\"x\",\"decks\":[]}", "{\"decks\":[],\"q\":tru}", "{\"decks\":[],\"q\":}",
        "{\"decks\" []}", "{decks:[]}", "{\"decks\":[{\"n\":\"A\",\"d\":1e999}]}",
    };
    for (const char* b : bad) {
        DeckList l = keep;
        CHECK(!Parse(b, &l));
        CHECK(l.age_s == 77 && l.decks.empty());                                    // *out untouched
    }
    CHECK(!ParseDeckList(nullptr, 5, &keep) && !ParseDeckList("{}", 0, &keep));
}

static void TestParseBounds() {
    auto list_of = [](size_t n, size_t name_len) {
        std::string s = "{\"decks\":[";
        for (size_t i = 0; i < n; ++i) s += (i ? "," : "") + std::string("{\"n\":\"") + std::string(name_len, 'a' + static_cast<char>(i % 26)) + "\",\"d\":1}";
        return s + "]}";
    };
    DeckList l;
    CHECK(Parse(list_of(kMaxDecks, 20), &l) && l.decks.size() == kMaxDecks);        // the most decks she takes
    CHECK(!Parse(list_of(kMaxDecks + 1, 20), &l));                                    // one more: the whole reply is refused
    CHECK(Parse(list_of(3, kMaxRawName), &l) && !Parse(list_of(3, kMaxRawName + 1), &l));
    CHECK(!Parse(std::string(kMaxReply + 1, ' '), &l));                               // over the byte cap, before any parsing
    std::string huge = "{\"decks\":[],\"pad\":\"" + std::string(kMaxReply, 'x') + "\"}";
    CHECK(!Parse(huge, &l));
    std::string nested = "{\"decks\":[" + std::string(5000, '[') + "]}";             // no recursion to overflow
    CHECK(!Parse(nested, &l));
    CHECK(!Parse("{\"decks\":[" + std::string(30000, '{'), &l));
    std::string many_keys = "{";
    for (int i = 0; i < 2000; ++i) many_keys += "\"k" + std::to_string(i % 10) + "\":1,";
    CHECK(Parse(many_keys + "\"decks\":[]}", &l));                                   // unknown scalar keys cost nothing
    // a worst-case real reply: 120 decks, every name 160 bytes of escaped quotes
    std::string worst = "{\"sel\":\"\",\"age_s\":1,\"decks\":[";
    for (size_t i = 0; i < kMaxDecks; ++i) worst += (i ? "," : "") + std::string("{\"n\":\"") + std::string(160, 'z').replace(0, 0, "") + "\",\"d\":999999}";
    worst += "]}";
    CHECK(worst.size() < kMaxReply && Parse(worst, &l) && l.decks.size() == kMaxDecks);
}

static void TestParseRandomBytesNeverCrash() {
    unsigned seed = 12345;
    auto next = [&seed]() { seed = seed * 1103515245u + 12345u; return (seed >> 16) & 0xFF; };
    const std::string base = kList;
    for (int round = 0; round < 3000; ++round) {
        std::string s = base;
        const int edits = 1 + round % 4;
        for (int e = 0; e < edits; ++e) {
            const size_t at = next() % s.size();
            switch (next() % 3) {
                case 0: s[at] = static_cast<char>(next()); break;
                case 1: s.erase(at, 1 + next() % 5); break;
                default: s.insert(at, 1, static_cast<char>(next())); break;
            }
            if (s.empty()) s = "x";
        }
        DeckList l;
        if (Parse(s, &l)) { CHECK(l.decks.size() <= kMaxDecks); for (const Deck& d : l.decks) CHECK(ValidRawName(d.raw)); }
    }
    for (int round = 0; round < 500; ++round) {
        std::string s;
        for (int i = 0, n = static_cast<int>(next()); i < n; ++i) s.push_back(static_cast<char>(next()));
        DeckList l;
        Parse(s, &l);
    }
}

static void TestRequests() {
    const std::string get = BuildListRequest("192.0.2.7", 8003, kMac, kKey);
    CHECK(get.rfind("GET /xiaozhi/apps/anki-decks HTTP/1.0\r\nHost: 192.0.2.7:8003\r\n", 0) == 0);
    CHECK(get.find("Device-Id: " + kMac + "\r\n") != std::string::npos && get.find("Authorization: Bearer " + kKey + "\r\n") != std::string::npos);
    CHECK(get.find("Connection: close") != std::string::npos && get.find("Content-Length") == std::string::npos);
    CHECK(get.size() >= 4 && get.compare(get.size() - 4, 4, "\r\n\r\n") == 0);
    CHECK(BuildListRequest("h", 80, kMac, kKey).find("Host: h\r\n") != std::string::npos);        // the default port is not repeated
    CHECK(BuildListRequest("h", 8003, "", kKey).empty() && BuildListRequest("h", 8003, kMac, "").empty());       // no id, no key: no request
    CHECK(BuildListRequest("h", 8003, kMac, std::string(63, 'a')).empty() && BuildListRequest("h", 8003, kMac, std::string(64, 'g')).empty());

    DeckCommand pick;
    pick.kind = Kind::kSelect;
    pick.raw = "Garden::Herbs";
    CHECK(BuildSelectBody(pick) == "{\"deck\":\"Garden::Herbs\"}");
    pick.raw = "q\\\"x \xF0\x9F\xA7\xAE";                                                   // pasted back byte for byte
    CHECK(BuildSelectBody(pick) == "{\"deck\":\"q\\\"x \xF0\x9F\xA7\xAE\"}");
    const std::string post = BuildCommandRequest(pick, "192.0.2.7", 8003, kMac, kKey);
    CHECK(post.rfind("POST /xiaozhi/apps/anki-deck HTTP/1.0\r\n", 0) == 0 && post.find("Content-Type: application/json\r\n") != std::string::npos);
    const std::string body = BuildSelectBody(pick);
    CHECK(post.find("Content-Length: " + std::to_string(body.size()) + "\r\n\r\n" + body) != std::string::npos);
    CHECK(post.size() >= body.size() && post.compare(post.size() - body.size(), body.size(), body) == 0);
    DeckCommand clear;
    clear.kind = Kind::kClear;
    CHECK(BuildSelectBody(clear) == "{\"deck\":null}" && BuildCommandRequest(clear, "h", 8003, kMac, kKey).find("{\"deck\":null}") != std::string::npos);
    DeckCommand load;
    load.kind = Kind::kLoad;
    CHECK(BuildCommandRequest(load, "h", 8003, kMac, kKey) == BuildListRequest("h", 8003, kMac, kKey) && BuildSelectBody(load).empty());
    // commands that are not sendable never become requests
    DeckCommand none, evil, empty_pick;
    evil.kind = Kind::kSelect;
    evil.raw = "x\",\"deck\":\"y";                                                         // an unescaped quote would break out of the body
    empty_pick.kind = Kind::kSelect;
    CHECK(BuildCommandRequest(none, "h", 8003, kMac, kKey).empty() && BuildCommandRequest(evil, "h", 8003, kMac, kKey).empty());
    CHECK(BuildCommandRequest(empty_pick, "h", 8003, kMac, kKey).empty() && BuildCommandRequest(pick, "h", 8003, kMac, "").empty());
    DeckCommand big;
    big.kind = Kind::kSelect;
    big.raw = std::string(kMaxRawName, 'a');
    CHECK(!BuildCommandRequest(big, std::string(100, 'h'), 8003, kMac, kKey).empty());          // the largest real request fits
    CHECK(BuildCommandRequest(big, std::string(900, 'h'), 8003, kMac, kKey).empty());           // a silly host: refused, not truncated
}

static std::string Http(int code, const std::string& body, bool with_len = true) {
    return "HTTP/1.1 " + std::to_string(code) + " X\r\nContent-Type: application/json\r\n" +
           (with_len ? "Content-Length: " + std::to_string(body.size()) + "\r\n" : std::string()) + "\r\n" + body;
}

static void TestReplyHandling() {
    const std::string ok = Http(200, kList);
    int status = 0;
    const char* body = nullptr;
    size_t n = 0;
    CHECK(hg_timer::SplitHttpResponse(ok.data(), ok.size(), &status, &body, &n) && status == 200 && n == std::string(kList).size());
    DeckList l;
    CHECK(ParseDeckList(body, n, &l) && l.decks.size() == 4);
    const std::string cut = ok.substr(0, ok.size() - 10);                                   // truncated: never used
    CHECK(!hg_timer::SplitHttpResponse(cut.data(), cut.size(), &status, &body, &n));
    CHECK(ClassifyStatus(200) == Result::kOk && ClassifyStatus(401) == Result::kNotAuthorised && ClassifyStatus(403) == Result::kNotAuthorised);
    CHECK(ClassifyStatus(429) == Result::kTooFast && ClassifyStatus(409) == Result::kStale && ClassifyStatus(400) == Result::kRejected);
    CHECK(ClassifyStatus(413) == Result::kRejected && ClassifyStatus(503) == Result::kServerError && ClassifyStatus(500) == Result::kServerError);
    CHECK(ClassifyStatus(302) == Result::kBadReply && ClassifyStatus(204) == Result::kBadReply && ClassifyStatus(0) == Result::kBadReply && ClassifyStatus(600) == Result::kBadReply);
    for (int r = static_cast<int>(Result::kOk); r <= static_cast<int>(Result::kServerError); ++r) {
        const std::string t = ResultText(static_cast<Result>(r));
        CHECK(!t.empty() && t.size() <= 26);                                                 // one line at the Settings font
    }
    CHECK(std::string(ResultText(Result::kStale)) == "List changed: pick again" && std::string(ResultText(Result::kOk)) == "Done");
    CHECK(std::string(ResultText(static_cast<Result>(99))) == "Error");
}

static void TestStatusLine() {
    DeckList l;
    CHECK(StatusLine(l, false) == "Loading decks...");
    CHECK(StatusLine(l, true).rfind("No decks yet", 0) == 0);
    CHECK(Parse(kList, &l) && StatusLine(l, true) == "Study deck: Herbs");
    CHECK(Parse("{\"decks\":[{\"n\":\"A\"}]}", &l) && StatusLine(l, true) == "No study deck: she starts the busiest");
}

static void TestSlot() {
    DeckSlot slot;
    bool expired = true;
    CHECK(!slot.Pending() && slot.Take(0, true, &expired).kind == Kind::kNone && !expired);
    DeckCommand pick;
    pick.kind = Kind::kSelect;
    pick.raw = "Garden";
    slot.Submit(pick, 1000);
    CHECK(slot.Pending());
    CHECK(slot.Take(1500, false, &expired).kind == Kind::kNone && !expired && slot.Pending());   // not idle: keeps waiting
    DeckCommand got = slot.Take(2000, true, &expired);
    CHECK(got.kind == Kind::kSelect && got.raw == "Garden" && !expired && !slot.Pending());
    CHECK(slot.Take(2001, true, &expired).kind == Kind::kNone);                                   // taken once only
    slot.Submit(pick, 0);                                                                          // never idle: it expires
    CHECK(slot.Take(hg_timer::kActionWaitMs - 1, false, &expired).kind == Kind::kNone && !expired);
    CHECK(slot.Take(hg_timer::kActionWaitMs, true, &expired).kind == Kind::kNone && expired && !slot.Pending());
    DeckCommand clear;
    clear.kind = Kind::kClear;
    slot.Submit(pick, 0);
    slot.Submit(clear, 10);                                                                         // a newer press replaces the older
    CHECK(slot.Take(20, true, &expired).kind == Kind::kClear);
    DeckCommand bad, none;
    bad.kind = Kind::kSelect;
    bad.raw = "has \"quote";
    slot.Submit(bad, 0);
    slot.Submit(none, 0);
    CHECK(!slot.Pending());                                                                         // unsendable commands never queue
    DeckCommand load;
    load.kind = Kind::kLoad;
    slot.Submit(load, 0);
    CHECK(slot.Take(0, true, &expired).kind == Kind::kLoad);
}

// The whole chain on one reply, as the page sees it: parse, pick a row, build the POST for exactly that deck.
static void TestPickRoundTrip() {
    DeckList l;
    CHECK(Parse(kList, &l));
    DeckCommand pick;
    pick.kind = Kind::kSelect;
    pick.raw = l.decks[3].raw;
    const std::string req = BuildCommandRequest(pick, "192.0.2.7", 8003, kMac, kKey);
    CHECK(req.find("{\"deck\":\"\xF0\x9F\xA7\xAE Maths \\\"hard\\\"\"}") != std::string::npos);
}

int main() {
    TestAsciiFold();
    TestShortNames();
    TestDecode();
    TestValidRawName();
    TestParse();
    TestParseRefusals();
    TestParseBounds();
    TestParseRandomBytesNeverCrash();
    TestRequests();
    TestReplyHandling();
    TestStatusLine();
    TestSlot();
    TestPickRoundTrip();
    std::printf("%d checks, %d failed\n", g_run, g_fail);
    return g_fail == 0 ? 0 : 1;
}
