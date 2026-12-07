"""Shared helpers for the stackchan-anki tests: real local collections and a throwaway sync server.

The "phone" in the end-to-end tests is a second ordinary collection. Seeding the throwaway server with
``phone_upload`` is test code talking to a local server on 127.0.0.1; the production package has no upload.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ANKI_DIR = Path(__file__).resolve().parents[1]
if str(ANKI_DIR) not in sys.path:
    sys.path.insert(0, str(ANKI_DIR))

USER, PASSWORD = "test@example.invalid", "throwaway-password-1"


def add_note(col, model: str, deck: str, **fields):
    note = col.new_note(col.models.by_name(model))
    for key, value in fields.items():
        note[key.replace("_", " ")] = value
    col.add_note(note, col.decks.id(deck))
    return note


def seed_basic(col, deck: str = "Spanish", n: int = 3) -> None:
    for i in range(n):
        add_note(col, "Basic", deck, Front=f"question {i}", Back=f"answer {i}")


class FakeClock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class SyncServer:
    """``python -m anki.syncserver`` with one throwaway user, on a free loopback port."""

    def __init__(self, base: Path) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        env = dict(os.environ, SYNC_USER1=f"{USER}:{PASSWORD}", SYNC_BASE=str(base),
                   SYNC_HOST="127.0.0.1", SYNC_PORT=str(self.port))
        self.proc = subprocess.Popen([sys.executable, "-m", "anki.syncserver"], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError("local sync server did not start")

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=10)

    def login(self, col):
        return col.sync_login(USER, PASSWORD, self.url)


def phone_upload(server: SyncServer, col) -> object:
    """Test only: make the throwaway server hold ``col`` (the owner's 'AnkiWeb' collection)."""
    auth = server.login(col)
    col.sync_collection(auth, False)
    col.close_for_full_sync()
    col.full_upload_or_download(auth=auth, server_usn=None, upload=True)
    col.reopen(after_full_sync=True)
    return auth
