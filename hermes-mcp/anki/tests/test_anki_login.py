"""The owner's login script: only the hkey is stored, mode 600, idempotent, first sync download-only.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from anki_testkit import PASSWORD, USER, phone_upload, seed_basic

from anki.collection import Collection
from stackchan_anki import login

HK = "KEY_VALUE-0123456789abcdef"


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def everything_under(root: Path) -> bytes:
    return b"".join(p.read_bytes() for p in root.rglob("*") if p.is_file())


# ---- store_credentials ----------------------------------------------------------------------------------

def test_store_creates_the_file_mode_600_with_only_the_key(tmp_path):
    env = tmp_path / "profile" / ".env"
    login.store_credentials(env, HK)
    assert env.read_text() == f"STACKCHAN_ANKI_HKEY={HK}\n" and mode(env) == 0o600


def test_store_is_idempotent_keeps_other_lines_and_replaces_a_rotated_key(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nDEEPSEEK_API_KEY=abc\nSTACKCHAN_ANKI_HKEY=old\nSTACKCHAN_ANKI_ENDPOINT=http://old/\nOTHER=1\n")
    os.chmod(env, 0o644)
    login.store_credentials(env, HK)
    first = env.read_text()
    login.store_credentials(env, HK)
    assert env.read_text() == first and mode(env) == 0o600
    lines = first.splitlines()
    assert lines[:3] == ["# comment", "DEEPSEEK_API_KEY=abc", "OTHER=1"]
    assert lines.count(f"STACKCHAN_ANKI_HKEY={HK}") == 1 and "ENDPOINT" not in first and "old" not in first


def test_store_writes_the_endpoint_only_when_given(tmp_path):
    env = tmp_path / ".env"
    login.store_credentials(env, HK, "http://127.0.0.1:1234/")
    assert "STACKCHAN_ANKI_ENDPOINT=http://127.0.0.1:1234/" in env.read_text()
    login.store_credentials(env, HK)
    assert "ENDPOINT" not in env.read_text()


@pytest.mark.parametrize("hkey,endpoint", [("has space", ""), ("line\nbreak", ""), ("", ""), (HK, "bad endpoint"), (HK, "a\nb")])
def test_store_refuses_values_that_could_break_the_env_file(tmp_path, hkey, endpoint):
    env = tmp_path / ".env"
    with pytest.raises(login.LoginError):
        login.store_credentials(env, hkey, endpoint)
    assert not env.exists()


# ---- the whole flow against a throwaway server ---------------------------------------------------------

def run(tmp_path, server, user=USER, password=PASSWORD, extra=()):
    env, data = tmp_path / "profile" / ".env", tmp_path / "data"
    asked = []

    def ask_user(prompt):
        asked.append(prompt)
        return user

    def ask_secret(prompt):
        asked.append(prompt)
        return password

    code = login.main(["--env-file", str(env), "--data-dir", str(data), "--endpoint", server.url, *extra],
                      ask_user=ask_user, ask_secret=ask_secret)
    return code, env, data, asked


def test_login_stores_only_the_key_never_the_password_and_does_a_download_sync(tmp_path, anki_server, capsys):
    phone = Collection(str(tmp_path / "phone.anki2"))
    seed_basic(phone, "Spanish", 3)
    phone_upload(anki_server, phone)
    phone.close()
    code, env, data, asked = run(tmp_path, anki_server)
    out = capsys.readouterr()
    assert code == 0 and "Spanish: 3 due" in out.out and "1 deck(s)" in out.out
    assert asked == ["AnkiWeb email: ", "AnkiWeb password (hidden): "]
    text = env.read_text()
    assert text.startswith("STACKCHAN_ANKI_HKEY=") and mode(env) == 0o600
    hkey = text.splitlines()[0].split("=", 1)[1]
    assert hkey and hkey != PASSWORD
    # the password is in no file the script wrote, nor in anything it printed; the key is not printed either
    blob = everything_under(tmp_path / "profile") + everything_under(data)
    assert PASSWORD.encode() not in blob and PASSWORD not in out.out + out.err
    assert hkey not in out.out + out.err
    assert mode(data) == 0o700 and (data / "collection.anki2").exists()
    # rerun: same result, still one key line, still 600
    assert run(tmp_path, anki_server)[0] == 0
    assert env.read_text().count("STACKCHAN_ANKI_HKEY=") == 1 and mode(env) == 0o600


def test_wrong_password_stores_nothing(tmp_path, anki_server, capsys):
    code, env, data, _ = run(tmp_path, anki_server, password="wrong-password")
    assert code == 1 and not env.exists() and not data.exists()
    err = capsys.readouterr().err
    assert "rejected that username or password" in err and "wrong-password" not in err


def test_unreachable_server_is_a_clear_failure(tmp_path, capsys):
    class Dead:
        url = "http://127.0.0.1:9/"

    code, env, _, _ = run(tmp_path, Dead())
    assert code == 1 and not env.exists() and "Login failed" in capsys.readouterr().err


def test_blank_username_or_password_is_refused_without_contacting_anyone(tmp_path, capsys):
    class Nowhere:
        url = "http://127.0.0.1:9/"

    assert run(tmp_path, Nowhere(), user="  ")[0] == 2
    assert run(tmp_path, Nowhere(), password="")[0] == 2
    assert not (tmp_path / "profile").exists()


def test_first_sync_failure_is_reported_after_the_key_is_saved(tmp_path, anki_server, capsys, monkeypatch):
    monkeypatch.setattr(login, "obtain_hkey", lambda u, p, e: "somekey123")  # a key the server will not accept
    code, env, _, _ = run(tmp_path, anki_server)
    out = capsys.readouterr()
    assert code == 1 and "login script" in out.out and env.exists()


def test_first_sync_reports_a_busy_collection(tmp_path, anki_server, capsys):
    from stackchan_anki.config import Config
    from stackchan_anki.session import Reviewer

    cfg = Config(tmp_path / "data", hkey="k", endpoint=anki_server.url)
    holder = Reviewer(cfg)
    holder._open()
    lines = []
    try:
        assert login.first_sync(cfg, lines.append) is False
    finally:
        holder.shutdown()
    assert lines == ["Anki is open in another program on the Pi."]


def test_the_default_env_file_is_the_stackchan_profile():
    assert login.DEFAULT_ENV_FILE == "~/.hermes/profiles/stackchan/.env"
