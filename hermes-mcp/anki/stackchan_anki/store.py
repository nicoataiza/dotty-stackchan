"""The one door to the collection file: a private directory, an exclusive lock, and the open call.

A collection must never be open twice. Inside this process ``tools`` serialises every call behind one
``threading.Lock``; across processes (the login script's first sync, a second server) ``CollectionLock``
holds a non-blocking ``flock`` for as long as the collection is open, and a second opener is refused
with ``CollectionBusy`` instead of waiting or corrupting anything.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from typing import Any

from .config import Config


class CollectionBusy(Exception):
    """Another process has the collection open."""


def ensure_private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


class CollectionLock:
    """Exclusive, non-blocking, advisory lock on ``collection.lock`` in the data directory."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        ensure_private_dir(self._path.parent)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise CollectionBusy("the Anki collection is open in another process") from exc
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)  # closing the descriptor drops the flock
            self._fd = None


def open_collection(cfg: Config, lock: CollectionLock) -> Any:
    """Lock, then open (creating an empty collection on first use). The lock is dropped if the open fails."""
    lock.acquire()
    try:
        from anki.collection import Collection  # imported late: the package is ~60 MB resident

        return Collection(str(cfg.collection_path))
    except BaseException:
        lock.release()
        raise


def read_state(cfg: Config) -> dict:
    """``state.json`` (last sync time, learned endpoint); a missing or corrupt file reads as empty."""
    try:
        data = json.loads(cfg.state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(cfg: Config, state: dict) -> None:
    ensure_private_dir(cfg.data_dir)
    tmp = cfg.state_path.with_name(cfg.state_path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(tmp, cfg.state_path)
