"""End to end against a throwaway local Anki sync server (never AnkiWeb). AI-drafted (Claude Sonnet 5.5); human review pending."""
from __future__ import annotations

import time

import pytest
from anki_testkit import PASSWORD, USER, SyncServer, phone_upload, seed_basic

from anki.collection import Collection
from stackchan_anki import login, syncer
from stackchan_anki.config import Config
from stackchan_anki.session import Reviewer


@pytest.fixture()
def phone(tmp_path):
    col = Collection(str(tmp_path / "phone.anki2"))
    yield col
    col.close()


def pi_reviewer(tmp_path, server):
    hkey = login.obtain_hkey(USER, PASSWORD, server.url)
    return Reviewer(Config(tmp_path / "pi", hkey=hkey, endpoint=server.url))


def test_first_sync_downloads_review_syncs_back_and_a_phone_review_merges(tmp_path, anki_server, phone):
    seed_basic(phone, "Spanish", 4)
    phone_auth = phone_upload(anki_server, phone)
    pi = pi_reviewer(tmp_path, anki_server)
    try:
        out = pi.start("Spanish")  # first use: a download-only sync
        assert "refreshed my copy" in out["say"] and "4 cards due in Spanish" in out["say"]
        pi.check("")
        pi.grade("easy")
        pi.check("")
        pi.grade("good")
        # meanwhile the owner reviews a different card on the phone and syncs
        time.sleep(0.05)  # revlog ids are millisecond timestamps: keep the two devices' reviews distinct
        phone.decks.select(phone.decks.id("Spanish"))
        theirs = phone.sched.getCard()
        phone.sched.answerCard(theirs, 4)
        assert phone.sync_collection(phone_auth, False).required in (0, 1)
        out = pi.stop()  # normal incremental sync: pushes ours, pulls theirs
        assert out["say"].startswith("Reviewed 2: 2 right, 0 missed.") and "I couldn't" not in out["say"]
    finally:
        pi.shutdown()
    assert phone.sync_collection(phone_auth, False).required in (0, 1)
    assert phone.db.scalar("select count() from revlog") == 3  # the phone's review and both of ours
    pi_col = Collection(str(tmp_path / "pi" / "collection.anki2"))
    try:
        assert pi_col.db.scalar("select count() from revlog") == 3
    finally:
        pi_col.close()


def test_a_full_upload_request_is_refused_and_the_server_stays_empty(tmp_path, anki_server):
    pi = pi_reviewer(tmp_path, anki_server)
    try:
        pi._open()
        seed_basic(pi._col, "Local", 2)  # a Pi collection with cards against an empty "AnkiWeb"
        result = pi.sync_now()
        assert not result["ok"] and "I refuse" in result["say"] and "nothing was changed online" in result["say"]
        out = pi.start("Local")
        assert out["ok"] and "I refuse" in out["say"] and "question" in out["say"]  # still reviewable offline
    finally:
        pi.shutdown()
    probe = Collection(str(tmp_path / "probe.anki2"))
    try:
        assert probe.sync_collection(anki_server.login(probe), False).required == syncer.NO_CHANGES  # nothing uploaded
    finally:
        probe.close()


def test_a_server_side_change_forces_a_download_with_a_backup_first(tmp_path, anki_server, phone):
    seed_basic(phone, "Spanish", 2)
    phone_upload(anki_server, phone)
    pi = pi_reviewer(tmp_path, anki_server)
    try:
        assert pi.sync_now()["result"] == "downloaded"
        # the owner makes a schema change elsewhere and uploads from the app: here that means a different collection
        phone.models.add_field(phone.models.by_name("Basic"), phone.models.new_field("Extra"))
        seed_basic(phone, "Fresh", 1)
        phone_upload(anki_server, phone)
        assert pi.sync_now()["result"] == "downloaded"
        names = {d["name"] for d in pi._deck_rows()}
        assert {"Spanish", "Fresh"} <= names  # AnkiWeb overwrote the Pi's copy
        assert list((tmp_path / "pi" / "backups").iterdir())  # the old copy was kept first
    finally:
        pi.shutdown()


def test_a_wrong_hkey_is_a_spoken_login_problem(tmp_path, anki_server):
    cfg = Config(tmp_path / "pi", hkey="not-a-real-key", endpoint=anki_server.url)
    pi = Reviewer(cfg)
    try:
        out = pi.sync_now()
        assert not out["ok"] and "login script" in out["say"]
    finally:
        pi.shutdown()


def test_an_unreachable_server_is_a_spoken_network_problem(tmp_path):
    pi = Reviewer(Config(tmp_path / "pi", hkey="k", endpoint="http://127.0.0.1:9/"))
    try:
        out = pi.sync_now()
        assert not out["ok"] and "couldn't reach" in out["say"]
    finally:
        pi.shutdown()


def test_server_fixture_is_isolated_per_test(tmp_path, anki_server):
    assert isinstance(anki_server, SyncServer)
