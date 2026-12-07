"""Review flow on a real local collection, with the sync faked. AI-drafted (Claude Sonnet 5.5); human review pending."""
from __future__ import annotations

import json
import os
import stat
import threading
from types import SimpleNamespace

import pytest
from anki_testkit import FakeClock, add_note, seed_basic

from anki.collection import Collection
from stackchan_anki import session as sess, syncer
from stackchan_anki.config import Config


class FakeSync:
    def __init__(self):
        self.calls, self.result, self.error = [], "synced", None

    def __call__(self, col, auth, backup_dir=None):
        self.calls.append(backup_dir)
        if self.error:
            raise self.error
        return self.result, ""


@pytest.fixture()
def world(tmp_path, monkeypatch):
    fake = FakeSync()
    monkeypatch.setattr(sess.syncer, "sync", fake)
    cfg = Config(tmp_path / "anki", hkey="hk")
    clock = FakeClock()
    made = []

    def build(seed=lambda c: seed_basic(c), **kw):
        cfg.data_dir.mkdir(mode=0o700, exist_ok=True)
        col = Collection(str(cfg.collection_path))
        seed(col)
        col.close()
        r = sess.Reviewer(cfg, clock=clock, auth_factory=lambda c: SimpleNamespace(endpoint=""), **kw)
        made.append(r)
        return r

    yield SimpleNamespace(build=build, fake=fake, cfg=cfg, clock=clock)
    for r in made:
        r.shutdown()


def finish(r, ease="easy", limit=40):
    """Check and grade until the queue is empty; returns the number of grades."""
    for n in range(limit):
        r.check("some answer")
        if r.grade(ease)["done"]:
            return n + 1
    raise AssertionError("review never finished")


def test_full_review_with_the_real_scheduler(world):
    r = world.build()
    out = r.start("Spanish")
    assert out["ok"] and not out["done"] and "3 cards due in Spanish." in out["say"] and "question" in out["say"]
    assert len(world.fake.calls) == 1  # stale (never synced): synced first
    first = r.check("question zero")
    assert first["ok"] and first["say"].startswith("answer ") and first["compare"]["hint"] in {"partial", "different", "close"}
    assert finish(r) == 3
    out = r.stop()
    assert out["say"].startswith("Reviewed 3: 3 right, 0 missed. 0 left in Spanish.")
    assert len(world.fake.calls) == 2 and r._col is None
    col = Collection(str(world.cfg.collection_path))
    assert col.db.scalar("select count() from revlog") == 3  # recorded by Anki itself
    assert col.db.scalar("select count() from cards where type=2") == 3  # all graduated to review
    col.close()


def test_start_does_not_sync_again_within_five_minutes(world):
    r = world.build()
    r.start("Spanish")
    r.check("")
    r.grade("easy")
    r.stop()
    world.clock.now += 200
    r.start("Spanish")
    assert len(world.fake.calls) == 2  # the first start, and stop's; not the second start
    r.stop()  # nothing reviewed since: no sync
    world.clock.now += 400
    r.start("Spanish")
    assert len(world.fake.calls) == 3


def test_check_and_grade_guards(world):
    r = world.build()
    assert not r.check("x")["ok"] and not r.grade("good")["ok"] and not r.skip()["ok"]
    r.start()
    bad = r.grade("excellent")
    assert not bad["ok"] and "again, hard, good or easy" in bad["say"]
    noisy = r.grade("good")
    assert not noisy["ok"] and "Check the answer first" in noisy["say"]
    assert r._tally() == (0, 0, 0)
    r.check("")
    assert r.grade(" EASY ")["ok"]  # case and spaces tolerated once checked


def test_again_brings_the_card_back_and_counts_as_missed(world):
    r = world.build(lambda c: seed_basic(c, n=1))
    r.start("Spanish")
    r.check("")
    out = r.grade("again")
    assert not out["done"] and "Marked again." in out["say"] and "question 0" in out["say"]  # relearning step
    r.check("answer 0")
    assert r.grade("easy")["done"]
    assert r.stop()["say"].startswith("Reviewed 2: 1 right, 1 missed.")


def test_regrade_replaces_the_last_review_instead_of_doubling(world):
    r = world.build()
    r.start("Spanish")
    r.check("answer 0")
    r.grade("good")
    out = r.regrade_last("again")
    assert out == {"ok": True, "say": "Changed to again."}
    col = r._col
    rows = col.db.all("select cid, ease from revlog")
    assert len(rows) == 1 and rows[0][1] == 1  # one review, now an 'again'
    assert r._tally() == (1, 0, 1)
    r.regrade_last("easy")  # and again: still a single review
    assert [e for _, e in col.db.all("select cid, ease from revlog")] == [4]
    assert r._tally() == (1, 1, 0)
    # the next card was not disturbed
    assert r.check("x")["ok"] and r.grade("easy")["ok"]


def test_regrade_refuses_without_a_last_grade_a_bad_ease_or_a_lost_undo(world):
    r = world.build()
    assert "can't change" in r.regrade_last("good")["say"]
    r.start()
    assert "can't change" in r.regrade_last("good")["say"]
    r.check("")
    r.grade("good")
    assert "again, hard, good or easy" in r.regrade_last("meh")["say"]
    r._col.undo()  # what a sync does to the undo stack
    assert "can't change" in r.regrade_last("again")["say"]
    assert r._tally() == (1, 1, 0)


def test_skip_buries_the_card_until_tomorrow_and_it_is_mentioned_at_the_end(world):
    r = world.build()
    r.start("Spanish")
    first_card = r._card.id
    out = r.skip()
    assert out["ok"] and out["say"].startswith("Skipping that one until tomorrow.") and r._card.id != first_card
    assert r._col.get_card(first_card).queue == -3  # buried by hand, as Anki's own skip does
    assert finish(r) == 2
    assert r._card is None and not r.skip()["ok"]
    assert r._col.db.scalar("select count() from revlog where cid=?", first_card) == 0
    assert "1 card skipped until tomorrow" in r._finished_line()


def test_skipping_the_last_card_ends_the_review_and_blocks_a_regrade(world):
    r = world.build(lambda c: seed_basic(c, n=2))
    r.start("Spanish")
    r.check("")
    r.grade("good")
    out = r.skip()  # the relearning card or the second card
    assert out["ok"]
    assert "can't change" in r.regrade_last("again")["say"]  # the undo stack now ends with the burial


def test_periodic_sync_every_ten_cards_and_five_minutes(world):
    r = world.build(lambda c: seed_basic(c, n=12))
    r.start("Spanish")
    for _ in range(10):
        r.check("")
        r.grade("easy")
    assert len(world.fake.calls) == 1
    r.check("")
    r.grade("easy")  # the 11th grade syncs first (10 cards since the last sync)
    assert len(world.fake.calls) == 2
    world.clock.now += 301
    r.check("")
    r.grade("easy")
    assert len(world.fake.calls) == 3


def test_failed_sync_never_stops_the_review_and_backs_off(world):
    world.fake.error = syncer.SyncFailed("I couldn't reach the sync server.")
    r = world.build()
    out = r.start("Spanish")
    assert out["ok"] and "couldn't reach" in out["say"] and "question" in out["say"]
    assert len(world.fake.calls) == 1
    world.clock.now += 400  # a sync is due again by time, but the retry delay (120 s) has passed: one more try
    r.check("")
    r.grade("easy")
    assert len(world.fake.calls) == 2
    r.check("")
    r.grade("easy")  # inside the back-off: no new attempt, no delay
    assert len(world.fake.calls) == 2


def test_refused_full_upload_is_spoken_and_the_review_carries_on(world):
    world.fake.error = syncer.FullUploadRefused("AnkiWeb wants a full upload. I refuse.")
    r = world.build()
    out = r.start("Spanish")
    assert "I refuse" in out["say"] and "carry on" in out["say"] and out["ok"] and "question" in out["say"]


def test_a_full_download_mid_session_drops_the_place_without_recording(world):
    r = world.build()
    r.start("Spanish")
    world.fake.result = "downloaded"
    world.clock.now += 400
    r.check("")
    out = r.grade("easy")
    assert not out["ok"] and "lost my place" in out["say"] and not r.active
    assert r._col.db.scalar("select count() from revlog") == 0


def test_decks_lists_due_counts_hides_empty_default_and_says_when_nothing_due(world):
    def seed(c):
        seed_basic(c, "Lang::Spanish", 2)
        add_note(c, "Basic", "Bio", Front="q", Back="a")
        add_note(c, "Basic", "Done", Front="q", Back="a")
        c.sched.suspend_cards([c.find_cards("deck:Done")[0]])

    r = world.build(seed)
    out = r.decks()
    assert out["ok"] and len(world.fake.calls) == 1  # first use syncs
    assert "Lang then Spanish has 2" in out["say"] and "Bio has 1" in out["say"] and "Done" not in out["say"]
    names = {d["name"] for d in out["decks"]}
    assert {"Lang", "Lang::Spanish", "Bio", "Done"} <= names and "Default" not in names
    r.decks()
    assert len(world.fake.calls) == 1


def test_decks_empty_collection_and_many_decks(world):
    r = world.build(lambda c: None)
    assert "no decks yet" in r.decks()["say"]
    r.shutdown()
    r2 = world.build(lambda c: [add_note(c, "Basic", f"D{i}", Front="q", Back="a") for i in range(10)])
    out = r2.decks()
    assert "and 2 more decks with cards due" in out["say"]


def test_decks_nothing_due(world):
    def seed(c):
        add_note(c, "Basic", "Done", Front="q", Back="a")
        c.sched.suspend_cards(c.find_cards("deck:Done"))

    assert "Nothing is due in any deck" in world.build(seed).decks()["say"]


def test_deck_matching_by_spoken_name(world):
    def seed(c):
        seed_basic(c, "Lang::Spanish", 1)
        seed_basic(c, "Lang::French", 1)
        seed_basic(c, "Biology", 1)

    r = world.build(seed)
    assert "1 card due in Lang then French" in r.start("french")["say"]
    r.stop()
    assert "1 card due in Biology" in r.start("bio")["say"]
    r.stop()
    amb = r.start("lang")  # "Lang" is a real deck (exact), so it wins over its children
    assert amb["ok"] and "2 cards due in Lang" in amb["say"]
    r.stop()
    out = r.start("an")  # substring of Lang, Lang::Spanish, Lang::French ... ambiguous
    assert not out["ok"] and out["say"].startswith("Which one:")
    out = r.start("klingon")
    assert not out["ok"] and "couldn't find a deck called klingon" in out["say"]
    assert not r.start("!!!")["ok"]


def test_start_without_a_deck_picks_the_busiest_and_reports_nothing_due(world):
    def seed(c):
        seed_basic(c, "Small", 1)
        seed_basic(c, "Big", 4)

    r = world.build(seed)
    assert "4 cards due in Big" in r.start()["say"]
    r.stop()
    r.shutdown()
    r2 = world.build(lambda c: c.sched.suspend_cards(c.find_cards("")))
    assert "Nothing is due in any deck" in r2.start()["say"]


def test_start_deck_with_nothing_due(world):
    def seed(c):
        add_note(c, "Basic", "Done", Front="q", Back="a")
        c.sched.suspend_cards(c.find_cards("deck:Done"))

    out = world.build(seed).start("Done")
    assert out["done"] and "Nothing is due in Done" in out["say"]


def test_start_again_resumes_and_a_new_deck_keeps_the_tally(world):
    def seed(c):
        seed_basic(c, "A", 2)
        seed_basic(c, "B", 2)

    r = world.build(seed)
    r.start("A")
    r.check("")
    r.grade("easy")
    assert r.start()["say"].startswith("Carrying on.")
    out = r.start("B")
    assert "cards due in B" in out["say"]
    assert r._tally() == (1, 1, 0)


def test_status_and_stop_when_idle_or_empty(world):
    r = world.build()
    assert "No review is running. Last sync: never." in r.status()["say"]
    assert r.stop()["say"] == "No review is running."
    r.start("Spanish")
    st = r.status()
    assert st["active"] and st["left"] == 3 and "Reviewing Spanish: 0 done" in st["say"]
    r.check("")
    r.grade("again")
    st = r.status()
    assert (st["reviewed"], st["right"], st["missed"]) == (1, 0, 1)
    assert r.stop()["say"].startswith("Reviewed 1: 0 right, 1 missed. 3 left in Spanish.")
    world.clock.now += 130
    assert "2 minutes ago" in r.status()["say"]


def test_stop_without_reviewing_syncs_nothing_extra(world):
    r = world.build()
    r.start("Spanish")
    assert r.stop()["say"] == "No cards were reviewed."
    assert len(world.fake.calls) == 1


def test_stop_reports_a_failed_sync_but_still_closes(world):
    r = world.build()
    r.start("Spanish")
    r.check("")
    r.grade("easy")
    world.clock.now += 1000
    world.fake.error = syncer.SyncFailed("I couldn't reach the sync server.")
    out = r.stop()
    assert "Reviewed 1" in out["say"] and "couldn't reach" in out["say"] and r._col is None


def test_type_in_and_cloze_flags_reach_the_model(world):
    def seed(c):
        add_note(c, "Basic (type in the answer)", "T", Front="Capital of France?", Back="Paris")
        add_note(c, "Cloze", "C", Text="{{c1::Paris}} is big")

    r = world.build(seed)
    out = r.start("T")
    assert out["type_in"] and not out["cloze"]
    got = r.check("paris")
    assert got["compare"]["exact"] and got["type_in"] and "The answer is Paris." == got["say"]
    r.stop()
    out = r.start("C")
    assert out["cloze"] and "blank is big" in out["say"]
    assert r.check("Paris")["cloze"] == ["Paris"]


def test_session_log_has_decisions_but_no_card_text(world):
    r = world.build()
    r.start("Spanish")
    r.check("answer zero")
    r.grade("good")
    r.regrade_last("hard")
    lines = [json.loads(ln) for ln in world.cfg.log_path.read_text().splitlines()]
    assert [(e["ease"], e["via"]) for e in lines] == [("good", "grade"), ("hard", "regrade")]
    assert lines[0]["hint"] and "similarity" in lines[1]  # regrade keeps the original comparison facts
    text = world.cfg.log_path.read_text()
    assert "answer" not in text and "question" not in text
    assert stat.S_IMODE(os.stat(world.cfg.log_path).st_mode) == 0o600


def test_an_unwritable_log_never_breaks_a_review(world):
    r = world.build()
    world.cfg.log_path.mkdir()  # a directory where the file should be
    r.start("Spanish")
    r.check("")
    assert r.grade("good")["ok"]


def test_idle_collection_is_synced_and_released(world):
    r = world.build()
    r.start("Spanish")
    r.check("")
    r.grade("easy")
    world.clock.now += sess.IDLE_CLOSE_S + 5
    out = r.status()  # the next call finds the session expired
    assert "No review is running" in out["say"] and r._col is None and not r.active
    assert len(world.fake.calls) == 2  # the reviews were synced on the way out


def test_idle_expiry_survives_a_failed_sync(world):
    r = world.build()
    r.start("Spanish")
    r.check("")
    r.grade("easy")
    world.fake.error = syncer.SyncFailed("nope")
    world.clock.now += sess.IDLE_CLOSE_S + 5
    r.status()
    assert r._col is None


def test_reaper_closes_only_when_idle_and_free(world):
    r = world.build()
    r.start("Spanish")
    r._reap()
    assert r._col is not None  # not idle yet
    world.clock.now += sess.IDLE_CLOSE_S + 5
    r._mutex.acquire()
    r._reap()  # a call is in progress: leave it alone
    assert r._col is not None
    r._mutex.release()
    r._reap()
    assert r._col is None
    r._reap()  # nothing open: no error


def test_a_second_tool_call_waits_then_reports_busy(world, monkeypatch):
    r = world.build()
    monkeypatch.setattr(sess, "MUTEX_WAIT_S", 0.05)
    release, held = threading.Event(), threading.Event()

    def hold():
        with r._mutex:
            held.set()
            release.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    with pytest.raises(sess.Busy):
        r.status()
    release.set()
    t.join()
    assert r.status()["ok"]


def test_concurrent_calls_are_serialised_and_never_open_the_collection_twice(world):
    r = world.build()
    opens = []
    real = r._opener

    def counting(cfg, lock):
        opens.append(1)
        return real(cfg, lock)

    r._opener = counting
    errors = []

    def work():
        try:
            r.decks()
            r.start("Spanish")
            r.status()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and sum(opens) == 1


def test_a_second_process_style_opener_is_refused(world):
    r1 = world.build()
    r1.start("Spanish")
    r2 = sess.Reviewer(world.cfg, clock=world.clock, auth_factory=lambda c: SimpleNamespace(endpoint=""))
    with pytest.raises(sess.Busy) as err:
        r2.decks()
    assert "open in another program" in str(err.value)
    r1.stop()
    assert r2.decks()["ok"]  # released by stop
    r2.shutdown()


def test_disabled_without_a_key(world):
    r = world.build()
    r.cfg = Config(world.cfg.data_dir, hkey="")
    assert not r.start("x")["ok"] and "login script" in r.start()["say"]


def test_sync_now_reports_both_outcomes_and_remembers_the_endpoint(world, monkeypatch):
    r = world.build()
    assert r.sync_now() == {"ok": True, "result": "synced", "say": "Synced."}
    world.fake.error = syncer.FullUploadRefused("refused")
    assert r.sync_now() == {"ok": False, "say": "refused"}
    state = json.loads(world.cfg.state_path.read_text())
    assert state["last_sync"] and stat.S_IMODE(os.stat(world.cfg.state_path).st_mode) == 0o600

    def redirect(col, auth, backup_dir=None):
        return "synced", "https://sync7.example.invalid/"

    monkeypatch.setattr(sess.syncer, "sync", redirect)
    r._auth = None
    r.sync_now()
    assert json.loads(world.cfg.state_path.read_text())["endpoint"] == "https://sync7.example.invalid/"
    r3 = sess.Reviewer(world.cfg, clock=world.clock, auth_factory=lambda c: SimpleNamespace(endpoint=""))
    r.shutdown()
    r3.sync_now()
    assert r3._auth.endpoint == "https://sync7.example.invalid/"  # learned endpoint reused
    r3.shutdown()


def test_explicit_endpoint_wins_over_a_learned_one(world, monkeypatch):
    world.cfg.data_dir.mkdir(exist_ok=True)
    world.cfg.state_path.write_text(json.dumps({"endpoint": "https://old.example.invalid/"}))
    cfg = Config(world.cfg.data_dir, hkey="hk", endpoint="http://127.0.0.1:1/")
    r = sess.Reviewer(cfg, clock=world.clock, auth_factory=lambda c: SimpleNamespace(endpoint=c.endpoint))
    r.sync_now()
    assert r._auth.endpoint == "http://127.0.0.1:1/"
    r.shutdown()


def test_make_auth_builds_a_real_syncauth(world):
    auth = sess.make_auth(Config(world.cfg.data_dir, hkey="abc", endpoint="http://127.0.0.1:9/"))
    assert (auth.hkey, auth.endpoint, auth.io_timeout_secs) == ("abc", "http://127.0.0.1:9/", sess.IO_TIMEOUT_S)
    assert not sess.make_auth(Config(world.cfg.data_dir, hkey="abc")).endpoint


def test_finish_line_with_no_deck_name_resets_cleanly(world):
    r = world.build(lambda c: seed_basic(c, n=1))
    r.start("Spanish")
    assert finish(r) == 1
    assert r.stop()["say"].startswith("Reviewed 1: 1 right, 0 missed.")
