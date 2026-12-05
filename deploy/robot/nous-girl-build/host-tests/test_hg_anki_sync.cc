// Host-side test of the Sync button's logic in hg_anki_logic.h (anki-sync.patch): the reply's sync fields, the request, the
// texts for the 2" screen and SyncWatch, the bounded follow-up reads. g++ -std=c++17 -I<dir with hg_timer_logic.h,
// hg_timer_menu_logic.h and hg_anki_logic.h (anki-deck-menu.patch, then anki-sync.patch applied)>, under
// -fsanitize=address,undefined. Deck names here are made up. AI-drafted (Claude Sonnet 5.5); human review pending.
#include "hg_anki_logic.h"

#include <cstdio>

using namespace hg_anki;

static int g_fail = 0, g_run = 0;
#define CHECK(cond) do { ++g_run; if (!(cond)) { ++g_fail; std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static const std::string kKey(64, 'b');
static const std::string kMac = "aa:bb:cc:dd:ee:ff";

static bool Parse(const std::string& body, DeckList* l) { return ParseDeckList(body.data(), body.size(), l); }

static void TestParseSyncFields() {
    DeckList l;
    CHECK(Parse("{\"sel\":\"\",\"age_s\":5,\"sync\":\"pending\",\"sync_res\":\"ok\",\"sync_age_s\":42,\"decks\":[{\"n\":\"Garden\",\"d\":3}]}", &l));
    CHECK(l.sync == SyncState::kPending && l.sync_res == SyncRes::kOk && l.sync_age_s == 42 && l.decks.size() == 1 && l.age_s == 5);
    const struct { const char* v; SyncState s; } states[] = {{"idle", SyncState::kIdle}, {"pending", SyncState::kPending},
        {"waiting", SyncState::kWaiting}, {"stalled", SyncState::kStalled}, {"", SyncState::kUnknown}, {"from-the-future", SyncState::kUnknown}};
    for (const auto& st : states) {
        DeckList x;
        CHECK(Parse(std::string("{\"sync\":\"") + st.v + "\",\"decks\":[]}", &x) && x.sync == st.s);
    }
    const struct { const char* v; SyncRes r; } results[] = {{"", SyncRes::kNone}, {"ok", SyncRes::kOk}, {"network", SyncRes::kNetwork},
        {"auth", SyncRes::kAuth}, {"refused", SyncRes::kRefused}, {"failed", SyncRes::kFailed}, {"busy", SyncRes::kBusy},
        {"something new", SyncRes::kFailed}};
    for (const auto& rs : results) {
        DeckList x;
        CHECK(Parse(std::string("{\"sync_res\":\"") + rs.v + "\",\"decks\":[]}", &x) && x.sync_res == rs.r);
    }
}

static void TestAnOlderPiSendsNothingAboutSyncing() {
    DeckList l;
    CHECK(Parse("{\"sel\":\"Garden\",\"age_s\":3,\"decks\":[{\"n\":\"Garden\",\"d\":1}]}", &l));
    CHECK(l.sync == SyncState::kUnknown && l.sync_res == SyncRes::kNone && l.sync_age_s == -1 && l.selected == 0);
    CHECK(SyncText(l).empty());                                                       // nothing to say, nothing shown
}

static void TestSyncFieldsAreValidated() {
    DeckList l;
    CHECK(!Parse("{\"sync\":5,\"decks\":[]}", &l));                                   // a number where a word belongs
    CHECK(!Parse("{\"sync\":{\"a\":1},\"decks\":[]}", &l) && !Parse("{\"sync_res\":[\"ok\"],\"decks\":[]}", &l));
    CHECK(!Parse("{\"sync_age_s\":\"soon\",\"decks\":[]}", &l));
    CHECK(!Parse("{\"sync\":\"idle,\"decks\":[]}", &l));                              // unterminated
    DeckList big;
    CHECK(Parse("{\"sync_age_s\":99999999999,\"decks\":[]}", &big) && big.sync_age_s == 2000000000);   // clamped
    CHECK(Parse("{\"sync_age_s\":-7,\"decks\":[]}", &big) && big.sync_age_s == -1);
    CHECK(!Parse("{\"sync\":\"" + std::string(70, 'x') + "\",\"decks\":[]}", &l));    // an over-long word is a malformed reply
    CHECK(l.decks.empty() && l.sync == SyncState::kUnknown);                          // a refused reply leaves the target untouched
}

static void TestTheRequest() {
    DeckCommand c;
    c.kind = Kind::kSync;
    const std::string req = BuildCommandRequest(c, "192.0.2.7", 8003, kMac, kKey);
    CHECK(req.rfind("POST /xiaozhi/apps/anki-sync HTTP/1.0\r\nHost: 192.0.2.7:8003\r\n", 0) == 0);
    CHECK(req.find("Device-Id: " + kMac + "\r\n") != std::string::npos && req.find("Authorization: Bearer " + kKey + "\r\n") != std::string::npos);
    CHECK(req.find("Content-Length: 0\r\n") != std::string::npos && req.find("Content-Type") == std::string::npos);   // an empty POST says so
    CHECK(req.size() >= 4 && req.compare(req.size() - 4, 4, "\r\n\r\n") == 0);                                         // and has no body
    CHECK(BuildCommandRequest(c, "h", 8003, kMac, "").empty() && BuildCommandRequest(c, "h", 8003, "", kKey).empty());   // no key: no request
    CHECK(BuildCommandRequest(c, "h", 8003, kMac, std::string(63, 'a')).empty());
    CHECK(BuildCommandRequest(c, std::string(1100, 'h'), 8003, kMac, kKey).empty());   // a silly host is refused, not truncated
    // the other requests are exactly what they were: the list has no length, a pick has a type and a length, in that order
    DeckCommand load;
    load.kind = Kind::kLoad;
    CHECK(BuildCommandRequest(load, "h", 8003, kMac, kKey).find("Content-Length") == std::string::npos);
    DeckCommand pick;
    pick.kind = Kind::kSelect;
    pick.raw = "Garden";
    const std::string post = BuildCommandRequest(pick, "h", 8003, kMac, kKey);
    CHECK(post.find("Content-Type: application/json\r\nContent-Length: 17\r\n\r\n{\"deck\":\"Garden\"}") != std::string::npos);
    CHECK(BuildSelectBody(c).empty());                                                // a sync has no body to build
}

static void TestStatusCodes() {
    CHECK(ClassifyStatus(404) == Result::kNotSupported && ClassifyStatus(200) == Result::kOk && ClassifyStatus(429) == Result::kTooFast);
    CHECK(ClassifyStatus(503) == Result::kServerError && ClassifyStatus(401) == Result::kNotAuthorised && ClassifyStatus(302) == Result::kBadReply);
    CHECK(std::string(ResultText(Result::kNotSupported)) == "Update the Pi to sync");
}

static void TestAgeText() {
    CHECK(AgeText(-1).empty() && AgeText(0) == "just now" && AgeText(59) == "just now");
    CHECK(AgeText(60) == "1 min ago" && AgeText(3599) == "59 min ago" && AgeText(3600) == "1 h ago" && AgeText(86399) == "23 h ago");
    CHECK(AgeText(86400) == "1 d ago" && AgeText(86400 * 5) == "5 d ago" && AgeText(2000000000) == "999 d ago");
}

static DeckList With(SyncState s, SyncRes r, int age = -1) {
    DeckList l;
    l.sync = s;
    l.sync_res = r;
    l.sync_age_s = age;
    return l;
}

static void TestSyncText() {
    CHECK(SyncText(With(SyncState::kPending, SyncRes::kOk, 5)) == "Syncing...");                 // a request waiting beats the old result
    CHECK(SyncText(With(SyncState::kWaiting, SyncRes::kNone)) == "Waiting: a review is running");
    CHECK(SyncText(With(SyncState::kStalled, SyncRes::kOk, 5)) == "The Pi's Anki is not answering");
    CHECK(SyncText(With(SyncState::kIdle, SyncRes::kOk, 125)) == "Synced 2 min ago" && SyncText(With(SyncState::kIdle, SyncRes::kOk, 3)) == "Synced just now");
    CHECK(SyncText(With(SyncState::kIdle, SyncRes::kOk, -1)) == "Synced");
    CHECK(SyncText(With(SyncState::kIdle, SyncRes::kNetwork)) == "Sync failed: no connection");
    CHECK(SyncText(With(SyncState::kIdle, SyncRes::kAuth)) == "AnkiWeb login needs renewing");
    CHECK(SyncText(With(SyncState::kIdle, SyncRes::kRefused)) == "AnkiWeb wants an upload: refused");
    CHECK(SyncText(With(SyncState::kIdle, SyncRes::kFailed)) == "The sync did not work");
    CHECK(SyncText(With(SyncState::kIdle, SyncRes::kBusy)) == "Anki is open on the Pi");
    CHECK(SyncText(With(SyncState::kIdle, SyncRes::kNone)) == "Not synced yet" && SyncText(With(SyncState::kUnknown, SyncRes::kNone)).empty());
    // every line fits her screen: printable ASCII, one or two lines at the Settings font
    const SyncState states[] = {SyncState::kUnknown, SyncState::kIdle, SyncState::kPending, SyncState::kWaiting, SyncState::kStalled};
    const SyncRes results[] = {SyncRes::kNone, SyncRes::kOk, SyncRes::kNetwork, SyncRes::kAuth, SyncRes::kRefused, SyncRes::kFailed, SyncRes::kBusy};
    for (SyncState s : states)
        for (SyncRes r : results) {
            const std::string t = SyncText(With(s, r, 86400 * 400));
            CHECK(t.size() <= 34);
            for (char ch : t) CHECK(ch >= 0x20 && ch < 0x7F);
        }
}

static void TestSameList() {
    DeckList a, b;
    CHECK(Parse("{\"sel\":\"G\",\"decks\":[{\"n\":\"G\",\"d\":3},{\"n\":\"H\",\"d\":1}]}", &a));
    CHECK(Parse("{\"sel\":\"G\",\"sync\":\"pending\",\"age_s\":99,\"decks\":[{\"n\":\"G\",\"d\":3},{\"n\":\"H\",\"d\":1}]}", &b));
    CHECK(SameList(a, b));                                                              // only the status differs: no redraw
    CHECK(Parse("{\"sel\":\"G\",\"decks\":[{\"n\":\"G\",\"d\":4},{\"n\":\"H\",\"d\":1}]}", &b) && !SameList(a, b));     // a due count
    CHECK(Parse("{\"sel\":\"H\",\"decks\":[{\"n\":\"G\",\"d\":3},{\"n\":\"H\",\"d\":1}]}", &b) && !SameList(a, b));     // the pick
    CHECK(Parse("{\"sel\":\"G\",\"decks\":[{\"n\":\"G\",\"d\":3}]}", &b) && !SameList(a, b));                            // a deck gone
    CHECK(Parse("{\"sel\":\"G\",\"decks\":[{\"n\":\"G\",\"d\":3},{\"n\":\"I\",\"d\":1}]}", &b) && !SameList(a, b));     // a renamed deck
}

static void TestTheWatchPollsOnTimeAndStopsWhenAnswered() {
    SyncWatch w;
    bool expired = true;
    CHECK(!w.Active() && !w.Due(0, true, &expired) && !expired);                         // never started: nothing is due
    w.Start(1000);
    CHECK(w.Active() && !w.Due(2999, true, &expired) && !expired);                       // not before kFirstMs
    CHECK(!w.Due(3000, false, &expired) && !expired && w.Active());                      // due, but she is in a conversation: wait
    CHECK(w.Due(3000, true, &expired) && !expired);
    const DeckList pending = With(SyncState::kPending, SyncRes::kOk, 400);
    bool done = true;
    CHECK(w.OnPoll(Result::kOk, &pending, 3000, &done) == "Syncing..." && !done && w.Active());
    CHECK(!w.Due(5999, true, &expired) && w.Due(6000, true, &expired));                  // then every kEveryMs
    const DeckList answered = With(SyncState::kIdle, SyncRes::kOk, 1);
    CHECK(w.OnPoll(Result::kOk, &answered, 6000, &done) == "Synced just now" && done && !w.Active());
    CHECK(!w.Due(9000, true, &expired));                                                 // over: no more reads
}

static void TestTheWatchGivesUpAfterEightReads() {
    SyncWatch w;
    w.Start(0);
    const DeckList pending = With(SyncState::kPending, SyncRes::kNone);
    int64_t t = SyncWatch::kFirstMs;
    bool done = false, expired = false;
    int reads = 0;
    std::string last;
    while (!done) {
        CHECK(w.Due(t, true, &expired));
        last = w.OnPoll(Result::kOk, &pending, t, &done);
        ++reads;
        t += SyncWatch::kEveryMs;
        CHECK(reads <= SyncWatch::kMaxPolls);
    }
    CHECK(reads == SyncWatch::kMaxPolls && last == "No answer yet: try again soon" && !w.Active());
    CHECK(SyncWatch::kFirstMs + (SyncWatch::kMaxPolls - 1) * SyncWatch::kEveryMs < SyncWatch::kGiveUpMs);   // the reads fit before the deadline
}

static void TestAReviewKeepsTheRequestWaitingButOnlyForEightReads() {
    SyncWatch w;
    w.Start(0);
    const DeckList waiting = With(SyncState::kWaiting, SyncRes::kOk, 100);
    bool done = false;
    std::string last;
    for (int i = 0; i < SyncWatch::kMaxPolls; ++i) {
        CHECK(!done);
        last = w.OnPoll(Result::kOk, &waiting, 1000 * i, &done);
    }
    CHECK(done && last == "Waiting: a review is running" && !w.Active());               // the words stay true: she IS waiting for the review
}

static void TestTheWatchDropsAfterTheDeadlineWhateverHappens() {
    SyncWatch w;
    w.Start(0);
    bool expired = false;
    CHECK(!w.Due(SyncWatch::kGiveUpMs - 1, false, &expired) && !expired && w.Active());   // she was busy talking the whole time...
    CHECK(!w.Due(SyncWatch::kGiveUpMs, true, &expired) && expired && !w.Active());        // ...so it ends here without a read
    CHECK(!w.Due(SyncWatch::kGiveUpMs + 1, true, &expired) && !expired);
}

static void TestTheWatchStopsOnAnyFailure() {
    const Result bad[] = {Result::kUnreachable, Result::kNotAuthorised, Result::kTooFast, Result::kBadReply, Result::kServerError, Result::kNoKey};
    for (Result r : bad) {
        SyncWatch w;
        w.Start(0);
        bool done = false;
        CHECK(w.OnPoll(r, nullptr, 100, &done) == ResultText(r) && done && !w.Active());
    }
    SyncWatch w;
    w.Start(0);
    bool done = false;
    CHECK(w.OnPoll(Result::kOk, nullptr, 100, &done) == ResultText(Result::kBadReply) && done);   // "ok" with nothing to show is still bad
    const DeckList stalled = With(SyncState::kStalled, SyncRes::kNone);
    w.Start(0);
    CHECK(w.OnPoll(Result::kOk, &stalled, 100, &done) == "The Pi's Anki is not answering" && done);
    const DeckList old_pi = With(SyncState::kUnknown, SyncRes::kNone);
    w.Start(0);
    CHECK(w.OnPoll(Result::kOk, &old_pi, 100, &done) == "" && done);                               // a Pi that cannot sync: stop asking
    w.Stop();
    CHECK(!w.Active());
}

static void TestASyncPressIsQueuedLikeAnyOther() {
    DeckSlot slot;
    DeckCommand sync, clear;
    sync.kind = Kind::kSync;
    clear.kind = Kind::kClear;
    bool expired = true;
    slot.Submit(sync, 1000);
    CHECK(slot.Pending());
    CHECK(slot.Take(1500, false, &expired).kind == Kind::kNone && !expired && slot.Pending());      // mid-conversation: it waits
    CHECK(slot.Take(1500, true, &expired).kind == Kind::kSync && !slot.Pending());
    slot.Submit(sync, 1000);
    slot.Submit(clear, 1200);                                                                       // a newer press replaces the older
    CHECK(slot.Take(1300, true, &expired).kind == Kind::kClear);
    slot.Submit(sync, 1000);
    CHECK(slot.Take(1000 + hg_timer::kActionWaitMs, true, &expired).kind == Kind::kNone && expired);   // never idle: dropped, not sent late
}

int main() {
    TestParseSyncFields();
    TestAnOlderPiSendsNothingAboutSyncing();
    TestSyncFieldsAreValidated();
    TestTheRequest();
    TestStatusCodes();
    TestAgeText();
    TestSyncText();
    TestSameList();
    TestTheWatchPollsOnTimeAndStopsWhenAnswered();
    TestTheWatchGivesUpAfterEightReads();
    TestAReviewKeepsTheRequestWaitingButOnlyForEightReads();
    TestTheWatchDropsAfterTheDeadlineWhateverHappens();
    TestTheWatchStopsOnAnyFailure();
    TestASyncPressIsQueuedLikeAnyOther();
    std::printf("%d checks, %d failed\n", g_run, g_fail);
    return g_fail == 0 ? 0 : 1;
}
