"""The deck picker on the Anki side: spoken deck matching, the deck snapshot, the selected deck for ``anki_start``,
``anki_select_deck``, and the periodic refresh (which must respect the collection lock). Deck names are made up.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from anki_testkit import FakeClock, add_note, seed_basic

from anki.collection import Collection
from stackchan_anki import config, deckmatch, session as sess, studylink, tools
from stackchan_anki.store import CollectionLock

APPS = Path(__file__).resolve().parents[2] / "apps"
sys.path.insert(0, str(APPS))
from stackchan_apps.anki_study import AnkiStudy  # noqa: E402


# ---- deckmatch ------------------------------------------------------------------------------------------

ROWS = [{"name": n} for n in (
    "Programming", "Programming::C++", "Programming::C++::References", "Programming::C++::Templates",
    "Programming::Python", "Programming::Python::References", "Programming::C#", "Cooking", "Cooking::std\\:\\:array",
    "Spanish", "Spanist")]


def found(text):
    row, problem = deckmatch.find_deck(text, ROWS)
    return (row["name"] if row else None), problem


@pytest.mark.parametrize("said,expect", [
    ("C plus plus references", "Programming::C++::References"),       # the leaf is named, the parent is on its path
    ("c++ templates", "Programming::C++::Templates"),
    ("python references", "Programming::Python::References"),
    ("programming c plus plus", "Programming::C++"),                    # the leaf of C++ is just "c plusplus": all words, tier 3
    ("c sharp", "Programming::C#"),
    ("cooking", "Cooking"),                                             # the whole name beats its children
    ("programming::c++::references", "Programming::C++::References"),
    ("STD array", "Cooking::std\\:\\:array"),                           # an escaped colon pair in a name
    ("templats", "Programming::C++::Templates"),                        # a slip of the recognizer, only one deck is close
    ("spanish1", "Spanish"),                                            # a near miss, clearly one
])
def test_spoken_names_find_their_deck(said, expect):
    assert found(said) == (expect, "")


def test_unclear_and_unknown_names():
    row, ask = found("references")
    assert row is None and ask == "Which one: Programming then C++ then References, Programming then Python then References?"
    row, ask = found("spanisk")                                        # two decks equally close
    assert row is None and "Spanish" in ask and "Spanist" in ask
    assert found("cook")[1].startswith("Which one: Cooking, Cooking then std")           # a piece of two names
    assert found("klingon") == (None, "I couldn't find a deck called klingon.")
    assert found("!!!") == (None, "") and found("") == (None, "")
    row, ask = deckmatch.find_deck("anything", [])
    assert row is None and "couldn't find" in ask
    assert len(found("pro")[1].split(",")) <= deckmatch.MAX_ASKED


def test_words_read_symbols_like_people_say_them():
    assert deckmatch.words("C++ & F#") == ["c", "plusplus", "and", "f", "sharp"]
    assert deckmatch.words("c plus plus") == ["c", "plusplus"] and deckmatch.words("a+b") == ["a", "plus", "b"]
    assert deckmatch.words("std\\:\\:array") == ["std", "array"] and deckmatch.words(None) == []


# ---- the reviewer with a picker -----------------------------------------------------------------------------------------

class FakeSync:
    def __init__(self):
        self.calls = []

    def __call__(self, col, auth, backup_dir=None):
        self.calls.append(backup_dir)
        return "synced", ""


@pytest.fixture()
def world(tmp_path, monkeypatch):
    fake = FakeSync()
    monkeypatch.setattr(sess.syncer, "sync", fake)
    cfg = config.Config(tmp_path / "anki", hkey="hk", study_file=tmp_path / "state" / "anki-study.json")
    clock = FakeClock()
    study = AnkiStudy(cfg.study_file, clock)
    made = []

    def build(seed, **kw):
        cfg.data_dir.mkdir(mode=0o700, exist_ok=True)
        col = Collection(str(cfg.collection_path))
        seed(col)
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


def test_decks_writes_the_snapshot_and_names_the_study_deck(world):
    r = world.build(garden)
    out = r.decks()
    assert out["selected"] is None and "study deck" not in out["say"]
    snap = world.study.status()
    assert {d["name"]: d["due"] for d in snap["decks"]} == {"Chess": 4, "Garden": 3, "Garden::Herbs": 2, "Garden::Roses": 1}
    assert "Default" not in {d["name"] for d in snap["decks"]}                    # the empty Default deck is not offered
    world.study.select("Garden::Herbs", "phone")
    out = r.decks()
    assert out["selected"] == "Garden::Herbs" and out["say"].endswith("Your study deck is Garden then Herbs.")


def test_start_with_no_deck_uses_the_selected_one_even_if_another_has_more_due(world):
    r = world.build(garden)
    r.decks()
    world.study.select("Garden::Roses", "robot")
    out = r.start()
    assert out["ok"] and "1 card due in Garden then Roses." in out["say"]
    r.stop()
    assert "4 cards due in Chess" in r.start("chess")["say"]                      # naming a deck still wins
    r.stop()


def test_start_without_a_selection_or_with_a_vanished_one_falls_back_to_the_busiest(world):
    r = world.build(garden)
    assert "4 cards due in Chess" in r.start()["say"]
    r.stop()
    r.decks()
    world.study.select("Garden::Roses")
    world.study.update_decks([{"name": "Chess", "due": 4}])                       # the picked deck is gone from the snapshot...
    r._col.decks.remove([r._col.decks.id("Garden::Roses")])                         # ...and from the collection
    out = r.start()
    assert "4 cards due in Chess" in out["say"]


def test_selected_deck_with_nothing_due_says_so_instead_of_switching(world):
    def seed(c):
        seed_basic(c, "Busy", 3)
        add_note(c, "Basic", "Quiet::Deck", Front="q", Back="a")
        c.sched.suspend_cards(c.find_cards("deck:Quiet*"))

    r = world.build(seed)
    r.decks()
    world.study.select("Quiet::Deck")
    out = r.start()
    assert out["ok"] and out["done"] and "Nothing is due in Quiet then Deck." in out["say"]


def test_no_picker_means_the_old_behaviour(world):
    r = world.build(garden, study=None)                                           # study=None builds from cfg.study_file...
    r._study = None                                                               # ...so force it off
    assert "selected" in r.decks() and r.decks()["selected"] is None
    assert "4 cards due in Chess" in r.start()["say"]
    assert r.select_deck("chess") == {"ok": False, "say": "The deck picker isn't set up on this Pi."}


def test_select_deck_by_voice(world):
    r = world.build(garden)
    out = r.select_deck("garden herbs")
    assert out == {"ok": True, "deck": "Garden::Herbs", "due": 2, "say": "Okay, Garden then Herbs is your study deck, with 2 cards due."}
    snap = world.study.status()
    assert (snap["selected_deck"], snap["selected_by"]) == ("Garden::Herbs", "voice")
    assert "1 card due" in r.select_deck("roses")["say"]
    assert r.select_deck("klingon") == {"ok": False, "say": "I couldn't find a deck called klingon."}
    assert r.select_deck("!!!") == {"ok": False, "say": "Which deck did you mean?"}
    assert r.select_deck("garden")["ok"]                                          # "Garden" is a deck of its own
    assert world.study.status()["selected_deck"] == "Garden"


def test_select_deck_refuses_a_deck_the_snapshot_cannot_carry(world):
    long_name = "L" * 200
    r = world.build(lambda c: seed_basic(c, long_name, 1))
    out = r.select_deck("L" * 200)
    assert not out["ok"] and out["say"] == "I can't use that deck name."
    broken = SimpleNamespace(update_decks=lambda rows: None, status=lambda: {"selected_deck": None},
                             select=lambda *a: (_ for _ in ()).throw(OSError("disk")))
    r.shutdown()
    r2 = world.build(garden, study=broken)
    assert r2.select_deck("chess") == {"ok": False, "say": "I couldn't save that choice."}


def test_a_broken_state_file_never_breaks_a_review(world, caplog):
    class Broken:
        def update_decks(self, rows):
            raise RuntimeError("/srv/secret")

        def status(self):
            return {"selected_deck": None}

    r = world.build(garden, study=Broken())
    with caplog.at_level("WARNING"):
        assert r.decks()["ok"] and "4 cards due in Chess" in r.start()["say"]
    assert "deck snapshot not written (RuntimeError)" in caplog.text and "/srv/secret" not in caplog.text


def test_stop_and_sync_now_refresh_the_snapshot(world):
    r = world.build(lambda c: seed_basic(c, "Spanish", 2))
    r.start("spanish")
    assert world.study.status()["decks"] == [{"name": "Spanish", "due": 2}]
    r.check("x")
    r.grade("easy")
    r.stop()
    assert world.study.status()["decks"] == [{"name": "Spanish", "due": 1}]
    r2 = world.build(lambda c: None)
    assert r2.sync_now()["ok"]


def test_refresh_snapshot_syncs_publishes_and_releases_the_collection(world):
    r = world.build(garden)
    assert r.refresh_snapshot() is True
    assert len(world.fake.calls) == 1                                              # never synced: stale
    assert {d["name"] for d in world.study.status()["decks"]} == {"Chess", "Garden", "Garden::Herbs", "Garden::Roses"}
    assert r._col is None
    probe = CollectionLock(world.cfg.lock_path)
    probe.acquire()                                                                # free for the owner's other programs
    probe.release()
    assert r.refresh_snapshot() is True and len(world.fake.calls) == 1             # fresh: no second sync
    world.clock.now += sess.SYNC_STALE_S + 1
    assert r.refresh_snapshot() and len(world.fake.calls) == 2


def test_refresh_snapshot_does_not_disturb_a_review_or_a_busy_call(world):
    r = world.build(garden)
    r.start("chess")
    calls = len(world.fake.calls)
    assert r.refresh_snapshot() is False and r._col is not None and len(world.fake.calls) == calls   # review running
    r.stop()
    with r._mutex:                                                                 # a tool call holds the mutex
        assert r.refresh_snapshot() is False
    assert world.study.status()["decks"]


def test_refresh_snapshot_respects_the_collection_lock(world):
    r = world.build(garden)
    other = CollectionLock(world.cfg.lock_path)
    other.acquire()                                                                # the login script or Anki itself
    try:
        before = world.study.status()["rev"]
        assert r.refresh_snapshot() is False
        assert world.study.status()["rev"] == before and world.fake.calls == []
    finally:
        other.release()
    assert r.refresh_snapshot() is True


def test_refresh_snapshot_syncs_unsynced_reviews_first_and_needs_a_picker_and_a_login(world, tmp_path):
    r = world.build(garden)
    r.start("chess")
    r.check("")
    r.grade("good")
    r.stop()
    assert r._since_sync == 0                                                      # stop synced them
    r._since_sync = 1
    n = len(world.fake.calls)
    assert r.refresh_snapshot() and len(world.fake.calls) == n + 1
    r._study = None
    assert r.refresh_snapshot() is False
    off = sess.Reviewer(config.Config(tmp_path / "off", study_file=world.cfg.study_file), study=world.study)
    assert off.refresh_snapshot() is False


# ---- tools: dispatch and the refresher thread --------------------------------------------------------------------------------

def test_select_deck_tool_reaches_the_reviewer_with_a_bounded_name():
    seen = []

    class Rec:
        cfg = SimpleNamespace(enabled=True)

        def select_deck(self, name):
            seen.append(name)
            return {"ok": True, "say": "x"}

    assert tools.call("anki_select_deck", {"name": "n" * 500}, Rec())["ok"]
    assert tools.call("anki_select_deck", {"name": 5}, Rec())["ok"]
    assert seen == ["n" * 80, ""]
    assert "study" in tools.TOOLS["anki_select_deck"]["description"]


def test_the_refresher_runs_on_a_schedule_survives_errors_and_stops():
    ticks, done = [], threading.Event()

    class R:
        cfg = SimpleNamespace(enabled=True)
        _study = object()

        def refresh_snapshot(self):
            ticks.append(1)
            if len(ticks) == 1:
                raise RuntimeError("boom")
            if len(ticks) == 3:
                done.set()

    stop = threading.Event()
    t = tools.start_refresher(stop, first=0.01, every=0.01, reviewer=R())
    assert done.wait(5) and t.daemon
    stop.set()
    t.join(5)
    assert not t.is_alive() and len(ticks) >= 3                                    # the first call raised and it carried on


def test_no_refresher_without_a_login_or_a_picker():
    stop = threading.Event()
    assert tools.start_refresher(stop, reviewer=SimpleNamespace(cfg=SimpleNamespace(enabled=False), _study=object())) is None
    assert tools.start_refresher(stop, reviewer=SimpleNamespace(cfg=SimpleNamespace(enabled=True), _study=None)) is None
    default = SimpleNamespace(cfg=SimpleNamespace(enabled=False), _study=None)
    tools._reviewer = default
    try:
        assert tools.start_refresher(stop) is None                                 # the default reviewer
    finally:
        tools._reviewer = None


# ---- config and the link to the shared module ----------------------------------------------------------------------------

def test_config_reads_the_study_file():
    assert config.Config.from_env({}).study_file is None
    assert config.Config.from_env({"STACKCHAN_ANKI_STUDY_FILE": "${X}"}).study_file is None
    cfg = config.Config.from_env({"STACKCHAN_ANKI_STUDY_FILE": "~/s/anki-study.json"})
    assert cfg.study_file.name == "anki-study.json" and "~" not in str(cfg.study_file)


def test_open_study(tmp_path, monkeypatch):
    assert studylink.open_study(config.Config(tmp_path)) is None
    cfg = config.Config(tmp_path, study_file=tmp_path / "s.json")
    assert studylink.open_study(cfg).path == tmp_path / "s.json"                    # importable already
    # not importable: found next to this package; not there either: off
    monkeypatch.setattr(sys, "path", [p for p in sys.path if not Path(p, "stackchan_apps").exists()])
    for name in [m for m in sys.modules if m.startswith("stackchan_apps")]:
        monkeypatch.delitem(sys.modules, name)
    fake = tmp_path / "apps"
    (fake / "stackchan_apps").mkdir(parents=True)
    (fake / "stackchan_apps" / "__init__.py").write_text("")
    (fake / "stackchan_apps" / "anki_study.py").write_text("class AnkiStudy:\n    def __init__(self, path):\n        self.path = path\n")
    monkeypatch.setattr(studylink, "APPS_DIR", fake)
    assert studylink.open_study(cfg).path == tmp_path / "s.json" and str(fake) in sys.path
    for name in [m for m in sys.modules if m.startswith("stackchan_apps")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(fake)])
    monkeypatch.setattr(studylink, "APPS_DIR", tmp_path / "nowhere")
    assert studylink.open_study(cfg) is None


def test_the_state_file_written_by_a_review_is_plain_private_json(world):
    r = world.build(garden)
    r.decks()
    data = json.loads(world.cfg.study_file.read_text(encoding="utf-8"))
    assert set(data) == {"selected_deck", "selected_by", "selected_at", "decks", "decks_updated_at", "rev", "sync_requested_at",
                         "sync_requested_by", "sync_served_at", "sync_wait", "last_sync_at", "last_sync_result", "last_sync_by"}
