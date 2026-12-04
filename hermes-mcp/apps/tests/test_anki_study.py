"""The flashcard deck picker's shared state: validation, selection rules, atomic writes, ownership.

Deck names here are made up. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stackchan_apps import anki_study as st  # noqa: E402

DECKS = [{"name": "Garden", "due": 3}, {"name": "Garden::Herbs", "due": 2},
         {"name": "Maths \U0001F9EE::Algebra", "due": 0}, {"name": "std\\:\\:array", "due": 1}]


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture()
def study(tmp_path):
    clock = Clock()
    s = st.AnkiStudy(tmp_path / "state" / "anki-study.json", clock)
    s.clock = clock
    return s


def stored(s):
    return json.loads(s.path.read_text(encoding="utf-8"))


def refused(code, fn, *args):
    with pytest.raises(st.StudyError) as cm:
        fn(*args)
    assert cm.value.code == code and cm.value.say
    return cm.value


def test_fresh_state_is_empty_and_writes_nothing(study):
    v = study.status()
    assert v["selected_deck"] is None and v["decks"] == [] and v["age_s"] is None and not v["selected_exists"]
    assert v["selected_due"] is None and not study.path.exists()


def test_update_decks_stores_a_snapshot_with_its_age(study):
    v = study.update_decks(DECKS + [{"name": "Garden", "due": 9}])      # a duplicate name keeps the first
    assert [d["name"] for d in v["decks"]] == [d["name"] for d in DECKS] and v["rev"] == 1
    study.clock.now += 90
    assert study.status()["age_s"] == 90
    assert stored(study)["decks"][2]["name"] == "Maths \U0001F9EE::Algebra"     # raw UTF-8, not \u escapes
    assert "\\ud83e" not in study.path.read_text(encoding="utf-8")


def test_refresh_with_the_same_decks_moves_the_age_but_not_the_rev(study):
    study.update_decks(DECKS)
    study.clock.now += 1800
    v = study.update_decks(DECKS)
    assert v["rev"] == 1 and v["age_s"] == 0 and stored(study)["decks_updated_at"] == study.clock.now
    study.update_decks([{"name": "Garden", "due": 4}])
    assert study.status()["rev"] == 2


def test_select_needs_a_snapshot_deck_spelled_exactly(study):
    refused("unknown_deck", study.select, "Garden")           # no snapshot yet
    study.update_decks(DECKS)
    v = study.select("Garden::Herbs", "phone")
    assert (v["selected_deck"], v["selected_by"], v["selected_exists"], v["selected_due"]) == ("Garden::Herbs", "phone", True, 2)
    assert v["selected_at"] == study.clock.now
    refused("unknown_deck", study.select, "garden::herbs")
    refused("bad_deck", study.select, "")
    refused("bad_deck", study.select, 7)
    refused("bad_deck", study.select, "x" * 161)
    assert study.status()["selected_deck"] == "Garden::Herbs"      # refusals changed nothing


def test_selecting_the_same_deck_again_does_not_bump_rev(study):
    study.update_decks(DECKS)
    rev = study.select("Garden", "voice")["rev"]
    study.clock.now += 5
    again = study.select("Garden", "robot")
    assert again["rev"] == rev and again["selected_by"] == "voice"
    assert study.select("Garden", "bogus-source")["rev"] == rev     # unchanged either way
    assert study.select("Garden::Herbs", "bogus-source")["selected_by"] == ""


def test_clear_goes_back_to_asking_and_is_idempotent(study):
    study.update_decks(DECKS)
    study.select("Garden")
    v = study.clear("phone")
    assert v["selected_deck"] is None and v["selected_at"] == 0.0 and v["selected_by"] == ""
    rev = v["rev"]
    assert study.clear()["rev"] == rev


def test_a_selection_whose_deck_vanished_is_kept_but_flagged(study):
    study.update_decks(DECKS)
    study.select("Garden::Herbs")
    v = study.update_decks([{"name": "Garden", "due": 1}])
    assert v["selected_deck"] == "Garden::Herbs" and v["selected_exists"] is False and v["selected_due"] is None


def test_valid_name_rules():
    assert st.valid_name("A") and st.valid_name("日本語") and st.valid_name("\U0001F40D Snakes")
    for bad in ("", "   ", None, 5, "tab\there", "nl\n", "nul\x00", "x" * 161, "\ud800", "a​b"):
        assert not st.valid_name(bad), repr(bad)
    assert st.valid_name("é" * 80) and not st.valid_name("é" * 81)        # the budget is bytes, not characters


def test_clean_decks_filters_and_caps():
    rows = [{"name": "ok", "due": 1}, "junk", {"name": "no-due"}, {"name": "bool", "due": True}, {"name": "neg", "due": -1},
            {"name": "big", "due": st.MAX_DUE + 1}, {"name": "float", "due": 1.5}, {"name": "ok", "due": 5},
            {"name": "extra", "due": 0, "id": 7}]
    assert st.clean_decks(rows) == [{"name": "ok", "due": 1}, {"name": "extra", "due": 0}]
    assert st.clean_decks(None) == [] and st.clean_decks({"a": 1}) == []
    many = [{"name": f"d{i}", "due": i} for i in range(st.MAX_DECKS + 50)]
    assert len(st.clean_decks(many)) == st.MAX_DECKS


@pytest.mark.parametrize("raw", [
    "not json", "[1,2]", "null", '{"rev": "x", "decks": "no", "selected_deck": 5}', '{"selected_deck": "x\\u0000y"}',
    '{"rev": -4, "decks_updated_at": -1, "selected_at": "soon"}',
])
def test_a_corrupt_file_reads_as_empty(study, raw):
    study.path.parent.mkdir(parents=True)
    study.path.write_text(raw, encoding="utf-8")
    v = study.status()
    assert v["selected_deck"] is None and v["decks"] == [] and v["rev"] == 0 and v["age_s"] is None


def test_a_selection_in_a_hand_edited_file_is_revalidated(study):
    study.path.parent.mkdir(parents=True)
    study.path.write_text(json.dumps({"selected_deck": "Hand", "selected_by": "evil", "selected_at": 5, "rev": 3,
                                      "decks": [{"name": "Hand", "due": 2}], "decks_updated_at": 999_000}), encoding="utf-8")
    v = study.status()
    assert (v["selected_deck"], v["selected_by"], v["selected_exists"], v["rev"], v["age_s"]) == ("Hand", "", True, 3, 1000)


def test_oversized_and_non_regular_files_are_empty(study):
    study.path.parent.mkdir(parents=True)
    study.path.write_text(" " * (st.MAX_FILE_BYTES + 1) + "{}", encoding="utf-8")
    assert study.status()["decks"] == []
    study.path.unlink()
    study.path.mkdir()                                  # a directory where the file should be
    assert study.status()["decks"] == []
    study.path.rmdir()
    fifo = study.path
    os.mkfifo(fifo)                                     # a FIFO must not block the reader
    assert study.status()["decks"] == []
    fifo.unlink()
    study.path.symlink_to(study.path.parent / "elsewhere")
    assert study.status()["decks"] == []                # O_NOFOLLOW: a symlink is refused


def test_peek_survives_a_read_error(study):
    study.update_decks(DECKS)
    with mock.patch.object(st.os, "read", side_effect=OSError("boom")):
        assert study.peek()["decks"] == []


def test_saved_file_is_private_json_with_no_temp_left_behind(study):
    study.update_decks(DECKS)
    assert oct(study.path.stat().st_mode & 0o777) == "0o600"
    assert sorted(p.name for p in study.path.parent.iterdir()) == ["anki-study.json", "anki-study.json.lock"]


def test_save_failure_is_a_storage_error_and_leaves_the_old_file(study):
    study.update_decks(DECKS)
    with mock.patch.object(st.json, "dump", side_effect=OSError("disk full")):
        refused("storage", study.select, "Garden")
    assert study.status()["selected_deck"] is None
    assert not [p for p in study.path.parent.iterdir() if p.name.endswith(".tmp")]


def test_unusable_state_directory_is_a_storage_error(tmp_path):
    (tmp_path / "file").write_text("x")
    s = st.AnkiStudy(tmp_path / "file" / "sub" / "anki-study.json")
    refused("storage", s.update_decks, DECKS)


def test_lock_that_never_frees_is_busy_not_a_hang(study):
    study.update_decks(DECKS)
    with mock.patch.object(st, "LOCK_WAIT_S", 0.05), study._locked():
        refused("busy", study.select, "Garden")


def test_concurrent_writers_are_serialised(study):
    study.update_decks([{"name": f"d{i}", "due": 0} for i in range(8)])
    errors = []

    def pick(i):
        try:
            study.select(f"d{i}", "phone")
        except Exception as exc:    # pragma: no cover - a failure here is the test failing
            errors.append(exc)

    threads = [threading.Thread(target=pick, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    v = study.status()
    assert v["selected_deck"].startswith("d") and v["rev"] == 9      # the snapshot, then eight real changes: none lost


def test_from_env():
    assert st.AnkiStudy.from_env({}) is None and st.AnkiStudy.from_env({st.ENV_FILE: "  "}) is None
    s = st.AnkiStudy.from_env({st.ENV_FILE: "/x/y.json"}, adopt_dir_owner=True)
    assert s.path == Path("/x/y.json") and s._adopt is True
    with mock.patch.dict(os.environ, {st.ENV_FILE: "/z.json"}):
        assert st.AnkiStudy.from_env().path == Path("/z.json")


def _root_dir_owned_by_user(monkeypatch, s, uid=4242):
    calls = []
    monkeypatch.setattr(st.os, "geteuid", lambda: 0)
    monkeypatch.setattr(st.os, "fchown", lambda fd, u, g: calls.append(("chown", u, g)))
    monkeypatch.setattr(st.os, "fchmod", lambda fd, m: calls.append(("chmod", m)))
    real = Path.stat

    def fake_stat(self, *a, **k):
        r = real(self, *a, **k)
        if self == s.path.parent:
            return mock.Mock(st_uid=uid, st_gid=uid, st_mode=r.st_mode)
        return r
    monkeypatch.setattr(Path, "stat", fake_stat)
    return calls


def test_a_root_writer_hands_files_to_the_directory_owner(tmp_path, monkeypatch):
    s = st.AnkiStudy(tmp_path / "anki-study.json", adopt_dir_owner=True)
    calls = _root_dir_owned_by_user(monkeypatch, s)
    s.update_decks(DECKS)
    assert calls.count(("chown", 4242, 4242)) == 2 and calls.count(("chmod", 0o600)) == 2      # the lock and the state file


def test_adoption_is_a_noop_unless_root_with_a_user_owned_directory(tmp_path, monkeypatch):
    s = st.AnkiStudy(tmp_path / "anki-study.json", adopt_dir_owner=True)
    calls = []
    monkeypatch.setattr(st.os, "fchown", lambda *a: calls.append(a))
    s.update_decks(DECKS)                                              # not root in the test run
    plain = st.AnkiStudy(tmp_path / "plain.json")
    monkeypatch.setattr(st.os, "geteuid", lambda: 0)
    plain.update_decks(DECKS)                                           # root but not asked to adopt
    root_dir = _root_dir_owned_by_user(monkeypatch, s, uid=0)           # root, directory owned by root
    s.update_decks([{"name": "Other", "due": 1}])
    assert calls == [] and root_dir == []


def test_a_failed_adoption_is_a_storage_error(tmp_path, monkeypatch):
    s = st.AnkiStudy(tmp_path / "anki-study.json", adopt_dir_owner=True)
    _root_dir_owned_by_user(monkeypatch, s)
    monkeypatch.setattr(st.os, "fchown", mock.Mock(side_effect=PermissionError))
    refused("storage", s.update_decks, DECKS)
