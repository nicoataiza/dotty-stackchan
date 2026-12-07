"""The full-upload guard and sync handling, against fakes. AI-drafted (Claude Sonnet 5.5); human review pending."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from stackchan_anki import syncer

PKG = Path(syncer.__file__).resolve().parent


class FakeCol:
    path = "/nonexistent"

    def __init__(self, required=0, new_endpoint="", fail=None, backup_fails=False):
        self.required, self.new_endpoint, self.fail, self.backup_fails = required, new_endpoint, fail, backup_fails
        self.calls, self.full = [], []

    def sync_collection(self, auth, sync_media):
        self.calls.append(("sync", sync_media))
        if self.fail:
            raise self.fail
        return SimpleNamespace(required=self.required, new_endpoint=self.new_endpoint)

    def create_backup(self, **kw):
        self.calls.append(("backup", kw["force"], kw["wait_for_completion"]))
        if self.backup_fails:
            raise OSError("disk full")

    def close_for_full_sync(self):
        self.calls.append(("close",))

    def full_upload_or_download(self, **kw):
        self.full.append(kw)
        self.calls.append(("full", kw["upload"]))

    def reopen(self, after_full_sync):
        self.calls.append(("reopen", after_full_sync))


AUTH = lambda: SimpleNamespace(endpoint="")  # noqa: E731


def test_constants_match_the_installed_library():
    from anki.sync_pb2 import SyncCollectionResponse as R

    assert (syncer.NO_CHANGES, syncer.NORMAL_SYNC, syncer.FULL_SYNC, syncer.FULL_DOWNLOAD, syncer.FULL_UPLOAD) == (
        R.NO_CHANGES, R.NORMAL_SYNC, R.FULL_SYNC, R.FULL_DOWNLOAD, R.FULL_UPLOAD)


@pytest.mark.parametrize("required", [syncer.NO_CHANGES, syncer.NORMAL_SYNC])
def test_incremental_sync_is_allowed_and_never_does_a_full_sync(required):
    col = FakeCol(required)
    assert syncer.sync(col, AUTH()) == ("synced", "")
    assert col.calls == [("sync", False)] and col.full == []


@pytest.mark.parametrize("required", [syncer.FULL_SYNC, syncer.FULL_DOWNLOAD])
def test_full_sync_requests_are_answered_with_download_only(required):
    col = FakeCol(required)
    assert syncer.sync(col, AUTH()) == ("downloaded", "")
    assert [f["upload"] for f in col.full] == [False]
    assert col.calls == [("sync", False), ("close",), ("full", False), ("reopen", True)]


@pytest.mark.parametrize("required", [syncer.FULL_UPLOAD, 5, 99, -1])
def test_full_upload_and_unknown_requests_are_refused_and_send_nothing(required, tmp_path):
    col = FakeCol(required)
    with pytest.raises(syncer.FullUploadRefused) as err:
        syncer.sync(col, AUTH(), backup_dir=tmp_path / "x")
    assert col.full == [] and col.calls == [("sync", False)]  # no backup, no close, no full call of any kind
    assert "refuse" in str(err.value) and isinstance(err.value, syncer.SyncRefused)


def test_backup_is_made_before_a_download_and_a_failed_backup_aborts_it(tmp_path):
    col = FakeCol(syncer.FULL_DOWNLOAD)
    syncer.sync(col, AUTH(), backup_dir=tmp_path / "b")
    assert (tmp_path / "b").is_dir() and oct((tmp_path / "b").stat().st_mode & 0o777) == "0o700"
    assert col.calls[1] == ("backup", True, True) and col.calls[2] == ("close",)
    bad = FakeCol(syncer.FULL_DOWNLOAD, backup_fails=True)
    with pytest.raises(syncer.SyncFailed):
        syncer.sync(bad, AUTH(), backup_dir=tmp_path / "b")
    assert bad.full == []  # no overwrite without a safety copy


def test_redirect_endpoint_is_applied_and_returned():
    auth = AUTH()
    assert syncer.sync(FakeCol(0, new_endpoint="https://sync9.example.invalid/"), auth) == (
        "synced", "https://sync9.example.invalid/")
    assert auth.endpoint == "https://sync9.example.invalid/"


class AuthErr(Exception):
    kind = SimpleNamespace(name="AUTH")


class NetErr(Exception):
    pass


NetErr.__name__ = "NetworkError"


@pytest.mark.parametrize("exc,word", [(AuthErr("secret-url"), "login script"), (NetErr("x"), "couldn't reach"),
                                      (TimeoutError("t"), "couldn't reach"), (ValueError("boom"), "did not work")])
def test_failures_become_short_spoken_reasons_without_backend_text(exc, word):
    with pytest.raises(syncer.SyncFailed) as err:
        syncer.sync(FakeCol(fail=exc), AUTH())
    assert word in str(err.value) and "secret-url" not in str(err.value) and "boom" not in str(err.value)


def test_a_failure_during_the_download_is_a_sync_failure():
    col = FakeCol(syncer.FULL_DOWNLOAD)
    col.full_upload_or_download = lambda **kw: (_ for _ in ()).throw(OSError("net"))
    with pytest.raises(syncer.SyncFailed):
        syncer.sync(col, AUTH())


# ---- the guard, read from the source ------------------------------------------------------------------

def _calls(attr):
    for path in PKG.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == attr:
                yield path.name, node


def test_the_package_has_exactly_one_full_sync_call_and_it_downloads():
    calls = list(_calls("full_upload_or_download"))
    assert [name for name, _ in calls] == ["syncer.py"]
    kw = {k.arg: k.value for k in calls[0][1].keywords}
    assert isinstance(kw["upload"], ast.Constant) and kw["upload"].value is False


def test_no_code_in_the_package_can_ask_for_an_upload():
    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "upload":
                assert isinstance(node.value, ast.Constant) and node.value.value is False, path.name
    assert "upload=True" not in "".join(p.read_text() for p in PKG.glob("*.py"))
    assert not list(_calls("full_upload"))
