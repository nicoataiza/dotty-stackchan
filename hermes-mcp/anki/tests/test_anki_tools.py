"""Tool dispatch, argument hygiene, config, locking and the MCP server. AI-drafted (Claude Sonnet 5.5); human review pending."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import threading
from types import SimpleNamespace

import pytest
from anki_testkit import seed_basic

from anki.collection import Collection
from stackchan_anki import config, server, session, store, tools

try:
    import mcp  # noqa: F401
    HAVE_MCP = True
except ImportError:  # pragma: no cover
    HAVE_MCP = False

NAMES = {"anki_decks", "anki_start", "anki_select_deck", "anki_check", "anki_grade", "anki_regrade_last", "anki_skip", "anki_status",
         "anki_stop", "anki_sync"}


class Recorder:
    """A Reviewer stand-in that records the call."""
    cfg = SimpleNamespace(enabled=True)

    def __init__(self):
        self.seen = []

    def __getattr__(self, name):
        def method(*args):
            self.seen.append((name, args))
            return {"ok": True, "say": name}
        return method


# ---- dispatch -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("tool,args,expect", [
    ("anki_decks", {}, ("decks", ())),
    ("anki_start", {}, ("start", (None,))),
    ("anki_start", {"deck": "  Spanish "}, ("start", ("  Spanish ",))),
    ("anki_start", {"deck": 5}, ("start", (None,))),
    ("anki_check", {"user_answer": "el perro"}, ("check", ("el perro",))),
    ("anki_check", {}, ("check", ("",))),
    ("anki_check", {"user_answer": "x" * 900}, ("check", ("x" * tools.MAX_ANSWER_CHARS,))),
    ("anki_grade", {"ease": "good"}, ("grade", ("good",))),
    ("anki_grade", {"ease": 3}, ("grade", ("",))),
    ("anki_regrade_last", {"ease": "again"}, ("regrade_last", ("again",))),
    ("anki_skip", {}, ("skip", ())),
    ("anki_sync", {"junk": 1}, ("sync_flashcards", ())),
    ("anki_status", {}, ("status", ())),
    ("anki_stop", {}, ("stop", ())),
])
def test_each_tool_reaches_its_method_with_clean_arguments(tool, args, expect):
    rec = Recorder()
    assert tools.call(tool, args, rec)["ok"]
    assert rec.seen == [expect]


def test_every_tool_has_a_description_and_the_set_is_complete():
    assert set(tools.TOOLS) == NAMES
    assert all(len(spec["description"]) > 30 for spec in tools.TOOLS.values())
    assert "again|hard|good|easy" in tools.TOOLS["anki_grade"]["description"]


def test_unknown_tool_non_dict_args_and_disabled_feature_are_spoken_refusals():
    rec = Recorder()
    assert not tools.call("anki_delete_everything", {}, rec)["ok"] and rec.seen == []
    assert tools.call("anki_status", "junk", rec)["ok"]
    off = Recorder()
    off.cfg = SimpleNamespace(enabled=False)
    out = tools.call("anki_start", {}, off)
    assert not out["ok"] and "login script" in out["say"] and off.seen == []


def test_busy_and_crashes_never_raise(caplog):
    class Busy(Recorder):
        def status(self):
            raise session.Busy("Anki is busy with another request.")

    class Crash(Recorder):
        def status(self):
            raise RuntimeError("secret-path /srv/x")

    assert tools.call("anki_status", {}, Busy()) == {"ok": False, "say": "Anki is busy with another request."}
    with caplog.at_level("ERROR"):
        out = tools.call("anki_status", {}, Crash())
    assert out == {"ok": False, "say": "Something went wrong with Anki."}
    assert "RuntimeError" in caplog.text and "secret-path" not in caplog.text


def test_default_reviewer_is_built_once_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(tools, "_reviewer", None)
    monkeypatch.setenv("STACKCHAN_ANKI_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("STACKCHAN_ANKI_HKEY", "")
    a = tools.get_reviewer()
    assert a is tools.get_reviewer() and a.cfg.data_dir == tmp_path / "d"
    out = tools.call("anki_start", {})  # no key: feature off
    assert not out["ok"] and "login script" in out["say"]
    tools.shutdown()
    monkeypatch.setattr(tools, "_reviewer", None)
    tools.shutdown()  # nothing to release


def test_a_real_review_through_the_tool_entry_point(tmp_path, monkeypatch):
    monkeypatch.setattr(session.syncer, "sync", lambda col, auth, backup_dir=None: ("synced", ""))
    cfg = config.Config(tmp_path / "d", hkey="k")
    cfg.data_dir.mkdir()
    col = Collection(str(cfg.collection_path))
    seed_basic(col, "Spanish", 1)
    col.close()
    r = session.Reviewer(cfg, auth_factory=lambda c: SimpleNamespace(endpoint=""))
    try:
        assert "question 0" in tools.call("anki_start", {"deck": "spanish"}, r)["say"]
        got = tools.call("anki_check", {"user_answer": "answer 0"}, r)
        assert got["say"] == "answer 0" and got["compare"]["exact"]
        assert tools.call("anki_grade", {"ease": "easy"}, r)["done"]
        assert "Reviewed 1: 1 right" in tools.call("anki_stop", {}, r)["say"]
    finally:
        r.shutdown()


# ---- config -------------------------------------------------------------------------------------------

def test_config_from_env_hides_the_key_and_ignores_placeholders():
    cfg = config.Config.from_env({"STACKCHAN_ANKI_HKEY": ' "abc123" ', "STACKCHAN_ANKI_ENDPOINT": "${STACKCHAN_ANKI_ENDPOINT}",
                                  "STACKCHAN_ANKI_DIR": "~/somewhere"})
    assert cfg.hkey == "abc123" and cfg.enabled and cfg.endpoint == ""
    assert "abc123" not in repr(cfg) and str(cfg.data_dir).endswith("/somewhere") and "~" not in str(cfg.data_dir)
    off = config.Config.from_env({"STACKCHAN_ANKI_HKEY": "<paste>"})
    assert not off.enabled and str(off.data_dir).endswith(".local/share/stackchan-anki")
    assert config.Config.from_env({}).hkey == "" or os.environ.get("STACKCHAN_ANKI_HKEY")
    paths = config.Config(off.data_dir)
    assert paths.collection_path.name == "collection.anki2" and paths.lock_path.parent == off.data_dir


# ---- store: private directory, flock, state -------------------------------------------------------------

def test_lock_is_exclusive_non_blocking_and_released(tmp_path):
    a, b = store.CollectionLock(tmp_path / "d" / "x.lock"), store.CollectionLock(tmp_path / "d" / "x.lock")
    a.acquire()
    a.acquire()  # re-acquiring your own lock is a no-op
    assert stat.S_IMODE(os.stat(tmp_path / "d").st_mode) == 0o700
    with pytest.raises(store.CollectionBusy):
        b.acquire()
    a.release()
    a.release()
    b.acquire()
    b.release()


def test_open_collection_creates_a_private_dir_and_drops_the_lock_when_the_open_fails(tmp_path, monkeypatch):
    cfg = config.Config(tmp_path / "profile", hkey="k")
    lock = store.CollectionLock(cfg.lock_path)
    col = store.open_collection(cfg, lock)
    assert cfg.collection_path.exists() and stat.S_IMODE(os.stat(cfg.data_dir).st_mode) == 0o700
    other = store.CollectionLock(cfg.lock_path)
    with pytest.raises(store.CollectionBusy):
        store.open_collection(cfg, other)  # a second open is refused before touching the file
    col.close()
    lock.release()
    bad = config.Config(tmp_path / "profile" / "collection.anki2" / "nope", hkey="k")  # a file where a dir is needed
    with pytest.raises(OSError):
        store.open_collection(bad, store.CollectionLock(bad.lock_path))


def test_failed_open_releases_the_flock(tmp_path, monkeypatch):
    cfg = config.Config(tmp_path / "p", hkey="k")
    lock = store.CollectionLock(cfg.lock_path)
    import anki.collection as ac

    monkeypatch.setattr(ac, "Collection", lambda path: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        store.open_collection(cfg, lock)
    probe = store.CollectionLock(cfg.lock_path)
    probe.acquire()  # free again
    probe.release()


def test_state_roundtrip_mode_and_corruption(tmp_path):
    cfg = config.Config(tmp_path / "s", hkey="k")
    assert store.read_state(cfg) == {}
    store.write_state(cfg, {"last_sync": 5})
    assert store.read_state(cfg) == {"last_sync": 5}
    assert stat.S_IMODE(os.stat(cfg.state_path).st_mode) == 0o600
    cfg.state_path.write_text("{not json")
    assert store.read_state(cfg) == {}
    cfg.state_path.write_text("[1, 2]")
    assert store.read_state(cfg) == {}


# ---- the MCP server ---------------------------------------------------------------------------------------

@pytest.mark.skipif(not HAVE_MCP, reason="mcp package not installed")
def test_server_lists_exactly_the_anki_tools_with_the_right_inputs():
    listed = {t.name: t for t in asyncio.run(server.build_server().list_tools())}
    assert set(listed) == NAMES
    assert set(listed["anki_grade"].inputSchema["properties"]) == {"ease"}
    assert listed["anki_grade"].inputSchema["required"] == ["ease"]
    assert set(listed["anki_check"].inputSchema["properties"]) == {"user_answer"}
    assert not listed["anki_check"].inputSchema.get("required")
    assert set(listed["anki_start"].inputSchema["properties"]) == {"deck"}
    assert listed["anki_status"].inputSchema.get("properties", {}) == {}


@pytest.mark.skipif(not HAVE_MCP, reason="mcp package not installed")
def test_every_server_tool_calls_through_to_tools_call(monkeypatch):
    seen = []
    monkeypatch.setattr(tools, "call", lambda tool, args, reviewer=None: seen.append((tool, args)) or {"ok": True, "say": tool})
    app = server.build_server()
    calls = {"anki_decks": {}, "anki_start": {"deck": "x"}, "anki_select_deck": {"name": "z"}, "anki_check": {"user_answer": "y"}, "anki_grade": {"ease": "good"},
             "anki_regrade_last": {"ease": "again"}, "anki_skip": {}, "anki_sync": {}, "anki_status": {}, "anki_stop": {}}
    for name, args in calls.items():
        out = asyncio.run(app.call_tool(name, args))
        content = out[0] if isinstance(out, tuple) else out
        assert json.loads(content[0].text) == {"ok": True, "say": name}
    assert [t for t, _ in seen] == list(calls)
    assert dict(seen)["anki_grade"] == {"ease": "good"}


def test_main_runs_the_server_and_releases_the_collection(monkeypatch):
    ran = []
    monkeypatch.setattr(server, "build_server", lambda: SimpleNamespace(run=lambda: ran.append("run")))
    monkeypatch.setattr(tools, "shutdown", lambda: ran.append("shutdown"))
    assert server.main() == 0 and ran == ["run", "shutdown"]


def test_a_server_process_cannot_open_a_collection_another_holds(tmp_path):
    """Two Reviewers (two processes' worth of state) on one profile: the second is refused, not interleaved."""
    cfg = config.Config(tmp_path / "d", hkey="k")
    one = session.Reviewer(cfg, auth_factory=lambda c: None)
    two = session.Reviewer(cfg, auth_factory=lambda c: None)
    results = []

    def go(r):
        try:
            r._open()
            results.append("opened")
        except session.Busy:
            results.append("busy")

    threads = [threading.Thread(target=go, args=(r,)) for r in (one, two)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["busy", "opened"]
    one.shutdown()
    two.shutdown()
