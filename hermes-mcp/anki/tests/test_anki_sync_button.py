"""The Sync buttons (dashboard, robot) and "sync my flashcards" by voice: one sync path, outcomes written to the shared
state file, requests answered by the refresher's poll. Deck names are made up; no test reaches AnkiWeb (the sync is faked
here, and the end-to-end tests use a throwaway loopback server). AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from anki_testkit import PASSWORD, USER, FakeClock, phone_upload, seed_basic

from anki.collection import Collection
from stackchan_anki import config, login, session as sess, syncer, tools
from stackchan_anki.store import CollectionLock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps"))
from stackchan_apps import anki_study  # noqa: E402


class FakeSync:
    """Stands in for ``syncer.sync``: records calls, can fail with a given error or ask for a download."""

    def __init__(self):
        self.calls, self.error, self.result = [], None, "synced"

    def __call__(self, col, auth, backup_dir=None):
        self.calls.append(backup_dir)
        if self.error:
            raise self.error
        return self.result, ""


@pytest.fixture()
def world(tmp_path, monkeypatch):
    fake = FakeSync()
    monkeypatch.setattr(sess.syncer, "sync", fake)
    cfg = config.Config(tmp_path / "anki", hkey="hk", study_file=tmp_path / "state" / "anki-study.json")
    clock = FakeClock()
    study = anki_study.AnkiStudy(cfg.study_file, clock)
    made = []

    def build(seed=None, **kw):
        cfg.data_dir.mkdir(mode=0o700, exist_ok=True)
        col = Collection(str(cfg.collection_path))
        (seed or garden)(col)
        col.close()
        r = sess.Reviewer(cfg, clock=clock, auth_factory=lambda c: SimpleNamespace(endpoint=""), study=kw.pop("study", study), **kw)
        made.append(r)
        return r

    yield SimpleNamespace(build=build, fake=fake, cfg=cfg, clock=clock, study=study)
    for r in made:
        r.shutdown()


def garden(c):
    seed_basic(c, "Garden::Herbs", 2)
    seed_basic(c, "Garden::Roses", 1)
    seed_basic(c, "Chess", 4)


def ask(world, by="phone"):
    return world.study.request_sync(by)


# ---- every sync attempt leaves its outcome in the state file --------------------------------------------------------------

def test_a_review_sync_is_recorded_as_automatic(world):
    r = world.build()
    r.decks()                                                   # first use: syncs
    s = world.study.status()
    assert (s["last_sync_result"], s["last_sync_by"], s["sync_age_s"]) == ("ok", "", 0)


@pytest.mark.parametrize("error,code", [
    (syncer.SyncFailed("I couldn't reach the sync server.", "network"), "network"),
    (syncer.SyncFailed("login", "auth"), "auth"),
    (syncer.SyncFailed("it broke"), "failed"),
    (syncer.FullUploadRefused("no"), "refused"),
])
def test_a_failed_sync_is_recorded_with_its_class(world, error, code):
    r = world.build()
    world.fake.error = error
    assert "carry on" in r.decks()["say"]
    assert world.study.status()["last_sync_result"] == code


def test_a_status_file_that_cannot_be_written_never_fails_the_sync(world, caplog):
    class Broken:
        def record_sync(self, *a, **k):
            raise anki_study.StudyError("storage", "no")

        def status(self):
            return {"selected_deck": None}

        def update_decks(self, rows):
            raise anki_study.StudyError("storage", "no")

    r = world.build(study=Broken())
    assert r.sync_now()["ok"] is True and "sync status not written" in caplog.text


# ---- the Sync button's request, answered by the poll --------------------------------------------------------------------

def test_no_request_means_no_sync(world):
    r = world.build()
    assert r.serve_sync_request() is False and world.fake.calls == [] and r._col is None


def test_a_request_runs_one_normal_sync_publishes_decks_and_lets_go_of_the_collection(world):
    r = world.build()
    ask(world, "phone")
    assert r.serve_sync_request() is False
    s = world.study.status()
    assert len(world.fake.calls) == 1 and s["sync_state"] == "idle"
    assert (s["last_sync_result"], s["last_sync_by"]) == ("ok", "phone")
    assert {d["name"]: d["due"] for d in s["decks"]}["Chess"] == 4
    assert r._col is None and r._flock._fd is None            # the owner's Anki app can have it again
    assert r._reaper is None


def test_two_taps_and_two_devices_make_one_sync(world):
    r = world.build()
    ask(world, "phone")
    ask(world, "robot")
    ask(world, "phone")
    r.serve_sync_request()
    r.serve_sync_request()
    assert len(world.fake.calls) == 1


def test_a_request_inside_the_debounce_window_is_answered_by_the_sync_just_done(world):
    r = world.build()
    ask(world)
    r.serve_sync_request()
    at = world.study.status()["last_sync_at"]
    world.clock.now += sess.SYNC_MIN_GAP_S - 1
    ask(world, "robot")
    assert r.serve_sync_request() is False
    s = world.study.status()
    assert len(world.fake.calls) == 1 and s["sync_state"] == "idle" and s["last_sync_at"] == at   # nothing new was tried
    world.clock.now += 2
    ask(world, "robot")
    r.serve_sync_request()
    assert len(world.fake.calls) == 2 and world.study.status()["last_sync_by"] == "robot"


def test_a_failed_attempt_is_debounced_too_so_a_stuck_button_cannot_hammer_ankiweb(world):
    r = world.build()
    world.fake.error = syncer.SyncFailed("I couldn't reach the sync server.", "network")
    ask(world)
    r.serve_sync_request()
    world.clock.now += 5
    ask(world)
    r.serve_sync_request()
    s = world.study.status()
    assert len(world.fake.calls) == 1 and s["last_sync_result"] == "network" and s["sync_state"] == "idle"


def test_a_full_upload_request_from_the_server_is_refused_and_shown(world):
    r = world.build()
    world.fake.error = syncer.FullUploadRefused("I refuse")
    ask(world)
    r.serve_sync_request()
    assert world.study.status()["last_sync_result"] == "refused" and world.study.status()["sync_state"] == "idle"


def test_a_collection_open_in_another_program_is_reported_busy_not_waited_for(world):
    r = world.build()
    other = CollectionLock(world.cfg.lock_path)
    other.acquire()
    try:
        ask(world)
        assert r.serve_sync_request() is False
        s = world.study.status()
        assert world.fake.calls == [] and (s["last_sync_result"], s["sync_state"]) == ("busy", "idle")
    finally:
        other.release()


def test_a_busy_tool_call_means_ask_again_at_the_next_poll(world):
    r = world.build()
    ask(world)
    with r._mutex:
        assert r.serve_sync_request() is True
    assert world.fake.calls == [] and world.study.status()["sync_state"] == "pending"
    assert r.serve_sync_request() is False and len(world.fake.calls) == 1


def test_the_sync_feature_off_or_without_a_picker_does_nothing(world, tmp_path):
    assert sess.Reviewer(config.Config(tmp_path / "x", hkey="hk")).serve_sync_request() is False      # no state file
    off = world.build()
    off.cfg = config.Config(world.cfg.data_dir, hkey="", study_file=world.cfg.study_file)
    ask(world)
    assert off.serve_sync_request() is False and world.fake.calls == []


# ---- a review in progress -------------------------------------------------------------------------------------------------------

def test_a_request_during_a_review_waits_for_the_reviews_own_sync(world):
    r = world.build()
    r.start("Chess")
    base = len(world.fake.calls)
    world.clock.now += 40                                        # past the debounce window, short of the review's own 5 minutes
    ask(world, "phone")
    assert r.serve_sync_request() is True                        # keeps asking
    assert world.study.status()["sync_state"] == "waiting" and len(world.fake.calls) == base
    assert r.serve_sync_request() is True and len(world.fake.calls) == base
    r.check("x")
    world.clock.now += sess.SYNC_EVERY_S                         # the review's own periodic sync, just before a grade
    assert r.grade("good")["ok"]
    s = world.study.status()
    assert len(world.fake.calls) == base + 1 and s["sync_state"] == "idle" and s["last_sync_by"] == "phone"
    assert r.serve_sync_request() is False and len(world.fake.calls) == base + 1


def test_a_request_held_for_a_review_is_answered_when_the_review_ends(world):
    r = world.build()
    r.start("Chess")
    world.clock.now += 40
    ask(world)
    r.serve_sync_request()
    r.stop()                                                     # no card was reviewed: stop does not sync
    assert world.study.status()["sync_state"] == "waiting"
    world.clock.now += 40
    assert r.serve_sync_request() is False
    assert world.study.status()["sync_state"] == "idle" and world.study.status()["last_sync_by"] == "phone"


# ---- by voice -------------------------------------------------------------------------------------------------------------------

def test_the_voice_tool_syncs_and_says_the_study_decks_due_count(world):
    r = world.build()
    r.decks()
    world.study.select("Garden::Herbs", "voice")
    world.clock.now += 100
    out = r.sync_flashcards()
    assert out == {"ok": True, "result": "synced", "say": "Synced. 2 due in Garden then Herbs."}
    assert len(world.fake.calls) == 2 and world.study.status()["last_sync_by"] == "voice"


def test_the_voice_tool_without_a_study_deck_says_the_total_of_the_top_level_decks(world):
    r = world.build()
    assert r.sync_flashcards()["say"] == "Synced. 7 cards due."           # Garden 3 (its children already inside) + Chess 4


def test_the_voice_tool_with_nothing_due(world, tmp_path):
    cfg = config.Config(tmp_path / "empty", hkey="hk")
    r = sess.Reviewer(cfg, clock=world.clock, auth_factory=lambda c: SimpleNamespace(endpoint=""))
    try:
        assert r.sync_flashcards()["say"] == "Synced. Nothing is due."
    finally:
        r.shutdown()


def test_the_voice_tool_says_why_when_the_sync_fails(world):
    r = world.build()
    world.fake.error = syncer.SyncFailed("I couldn't reach the sync server.", "network")
    out = r.sync_flashcards()
    assert out == {"ok": False, "say": "I couldn't reach the sync server."}
    assert world.study.status()["last_sync_result"] == "network"


def test_the_voice_tool_does_not_sync_twice_in_half_a_minute(world):
    r = world.build()
    r.sync_flashcards()
    world.clock.now += 10
    ask(world, "phone")                                          # a pending button press is covered by the same sync
    again = r.sync_flashcards()
    assert again["ok"] and again["result"] == "recent" and again["say"].startswith("Already synced a moment ago. ")
    assert len(world.fake.calls) == 1 and world.study.status()["sync_state"] == "idle"


def test_the_voice_tool_does_not_retry_a_failure_at_once(world):
    r = world.build()
    world.fake.error = syncer.SyncFailed("it broke")
    r.sync_flashcards()
    out = r.sync_flashcards()
    assert not out["ok"] and "half a minute" in out["say"] and len(world.fake.calls) == 1


def test_the_voice_tool_works_in_the_middle_of_a_review(world):
    r = world.build()
    r.start("Chess")
    world.clock.now += 40
    out = r.sync_flashcards()
    assert out["ok"] and r.active and "carry on" not in out["say"]
    assert r.check("x")["ok"]                                    # the review is where it was


def test_a_full_download_during_the_voice_sync_tells_a_running_review_to_start_again(world):
    r = world.build()
    r.start("Chess")
    world.clock.now += 40
    world.fake.result = "downloaded"
    out = r.sync_flashcards()
    assert out["say"].startswith("Synced. I refreshed my copy from AnkiWeb, so say start to carry on the review.") and not r.active
    world.clock.now += 40
    assert r.sync_flashcards()["say"].startswith("Synced. I refreshed my copy from AnkiWeb. ")


def test_the_voice_tool_without_the_picker_has_no_status_file_to_write(world, tmp_path):
    r = sess.Reviewer(config.Config(tmp_path / "np", hkey="hk"), clock=world.clock, auth_factory=lambda c: SimpleNamespace(endpoint=""))
    try:
        assert r.sync_flashcards()["ok"] is True
        world.clock.now += 1
        assert r.sync_flashcards()["result"] == "recent"
    finally:
        r.shutdown()


def test_a_status_write_failure_while_answering_a_recent_request_is_only_logged(world, caplog):
    r = world.build()
    r.sync_flashcards()

    def boom():
        raise anki_study.StudyError("storage", "no")

    world.study.serve_sync = boom
    assert r.sync_flashcards()["result"] == "recent" and "sync status not written" in caplog.text


# ---- the tool and the refresher poll ---------------------------------------------------------------------------------------------

def test_anki_sync_dispatches_to_the_reviewer_and_is_described_for_the_model():
    class Rec:
        cfg = SimpleNamespace(enabled=True)

        def sync_flashcards(self):
            return {"ok": True, "say": "Synced."}

    assert tools.call("anki_sync", {"anything": 1}, Rec()) == {"ok": True, "say": "Synced."}
    text = tools.TOOLS["anki_sync"]["description"]
    assert "sync my flashcards" in text and "AnkiWeb" in text
    assert not tools.call("anki_sync", {}, SimpleNamespace(cfg=SimpleNamespace(enabled=False)))["ok"]


class PollReviewer:
    """What the refresher thread needs from a Reviewer, with a scripted answer for each look."""

    def __init__(self, path, answers):
        self.cfg = SimpleNamespace(enabled=True, study_file=path)
        self._study = object()
        self.answers, self.looks, self.refreshed = list(answers), 0, 0
        self.seen = threading.Event()

    def serve_sync_request(self):
        self.looks += 1
        self.seen.set()
        out = self.answers.pop(0) if self.answers else False
        if isinstance(out, Exception):
            raise out
        return out

    def refresh_snapshot(self):
        self.refreshed += 1


def run_poller(r, ticks, **kw):
    stop = threading.Event()
    t = tools.start_refresher(stop, reviewer=r, poll=0.01, **kw)
    ticks(stop)
    stop.set()
    t.join(5)
    assert not t.is_alive()


def test_the_poll_looks_once_at_start_then_only_when_the_state_file_changes(tmp_path):
    path = tmp_path / "anki-study.json"
    r = PollReviewer(path, [False, False])
    import time

    def ticks(stop):
        assert r.seen.wait(5)
        time.sleep(0.15)                                          # many ticks, file absent and unchanged: no more looks
        assert r.looks == 1
        path.write_text("{}")
        for _ in range(200):
            if r.looks == 2:
                break
            time.sleep(0.01)
        time.sleep(0.1)
        assert r.looks == 2

    run_poller(r, ticks, first=1000, every=1000)
    assert r.refreshed == 0


def test_the_poll_keeps_looking_while_a_request_is_still_waiting_and_survives_errors(tmp_path):
    r = PollReviewer(tmp_path / "s.json", [True, RuntimeError("boom"), True, True, False])
    import time

    def ticks(stop):
        for _ in range(300):
            if r.looks >= 6 or (r.looks >= 5 and not r.answers):
                break
            time.sleep(0.01)

    run_poller(r, ticks, first=1000, every=1000)
    assert r.looks >= 5 and not r.answers                         # an error does not stop it, a True makes it ask again


def test_the_poll_still_refreshes_the_snapshot_on_schedule(tmp_path):
    r = PollReviewer(tmp_path / "s.json", [])
    import time

    def ticks(stop):
        for _ in range(300):
            if r.refreshed >= 2:
                break
            time.sleep(0.01)

    run_poller(r, ticks, first=0.01, every=0.02)
    assert r.refreshed >= 2


def test_the_signature_changes_when_the_file_is_replaced_and_is_none_when_absent(tmp_path):
    p = tmp_path / "f.json"
    assert tools._signature(p) is None and tools._signature(None) is None
    p.write_text("a")
    first = tools._signature(p)
    tmp = tmp_path / "f.tmp"
    tmp.write_text("a")
    tmp.replace(p)                                                # an atomic replace with identical bytes: a new inode
    assert tools._signature(p) != first
    p.write_text("longer")
    assert tools._signature(p) != first


# ---- the server tool ----------------------------------------------------------------------------------------------------------------

def test_the_error_classes_carry_a_code():
    assert syncer.SyncRefused("x").code == "failed" and syncer.FullUploadRefused("x").code == "refused"
    assert syncer.SyncFailed("x").code == "failed" and syncer.SyncFailed("x", "auth").code == "auth"


# ---- end to end against a throwaway loopback server (never AnkiWeb) -----------------------------------------------------------

def live_reviewer(tmp_path, server, clock):
    cfg = config.Config(tmp_path / "pi", hkey=login.obtain_hkey(USER, PASSWORD, server.url), endpoint=server.url,
                        study_file=tmp_path / "state" / "anki-study.json")
    study = anki_study.AnkiStudy(cfg.study_file, clock)
    return sess.Reviewer(cfg, clock=clock, study=study), study


def test_e2e_a_button_press_syncs_for_real_and_a_wanted_upload_is_refused(tmp_path, anki_server):
    clock = FakeClock()
    pi, study = live_reviewer(tmp_path, anki_server, clock)
    try:
        pi._open()
        seed_basic(pi._col, "Local", 2)                           # a Pi collection with cards against an empty "AnkiWeb"
        study.request_sync("robot")
        assert pi.serve_sync_request() is False
        s = study.status()
        assert (s["last_sync_result"], s["sync_state"], s["last_sync_by"]) == ("refused", "idle", "robot")
    finally:
        pi.shutdown()
    probe = Collection(str(tmp_path / "probe.anki2"))
    try:
        assert probe.sync_collection(anki_server.login(probe), False).required == syncer.NO_CHANGES   # nothing was uploaded
    finally:
        probe.close()


def test_e2e_a_button_press_downloads_the_owners_collection_and_reports_the_decks(tmp_path, anki_server):

    phone = Collection(str(tmp_path / "phone.anki2"))
    try:
        seed_basic(phone, "Spanish", 3)
        phone_upload(anki_server, phone)
    finally:
        phone.close()
    clock = FakeClock()
    pi, study = live_reviewer(tmp_path, anki_server, clock)
    try:
        study.request_sync("phone")
        pi.serve_sync_request()
        s = study.status()
        assert s["last_sync_result"] == "ok" and {d["name"]: d["due"] for d in s["decks"]}["Spanish"] == 3
        clock.now += 60
        assert pi.sync_flashcards()["say"] == "Synced. 3 cards due."          # now an ordinary incremental sync
    finally:
        pi.shutdown()


# ---- review fixes: any failure counts as an attempt; the debounce is not the grading record --------------------------------

def test_a_sync_that_blows_up_is_one_failed_attempt_not_a_retry_storm(world):
    r = world.build()
    world.fake.error = RuntimeError("disk full")
    ask(world)
    for _ in range(5):
        try:
            r.serve_sync_request()
        except RuntimeError:
            pass
    assert len(world.fake.calls) == 1                           # the 30 s debounce applies to a crash too
    s = world.study.status()
    assert s["last_sync_result"] == "failed" and s["sync_state"] == "idle"   # and the request is answered


def test_a_request_after_check_and_grade_is_held_not_an_error(world):
    r = world.build()
    r.start("Chess")
    r.check("x")
    assert r.grade("good")["ok"]
    world.clock.now += 40                                        # past the debounce window
    ask(world)
    assert r.serve_sync_request() is True and world.study.status()["sync_wait"] == "review"


def test_voice_sync_after_check_and_grade_works(world):
    r = world.build()
    r.start("Chess")
    r.check("x")
    assert r.grade("good")["ok"]
    world.clock.now += 40
    base = len(world.fake.calls)
    assert r.sync_flashcards()["ok"] is True and len(world.fake.calls) == base + 1


def test_the_debounce_survives_a_session_reset(world):
    r = world.build()
    assert r.sync_flashcards()["ok"] is True
    r._reset_session()
    assert r._recent_attempt() == "ok"


def test_the_poll_backs_off_while_it_keeps_failing(tmp_path):
    r = PollReviewer(tmp_path / "s.json", [RuntimeError("a")] * 3 + [False])
    import time

    def ticks(stop):
        for _ in range(300):
            if r.looks >= 4:
                break
            time.sleep(0.01)
        assert r.looks >= 4

    run_poller(r, ticks, first=1000, every=1000)
