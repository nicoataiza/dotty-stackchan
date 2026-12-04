"""Hermes memory manager for the Pi dashboard: view, edit, delete, compress and restore.

One deep class, ``HermesMemory``, owns everything about the Hermes memory files so the dashboard
only has to call five verbs (``list``, ``edit``, ``delete``, ``compress``, ``restore``) plus
``backups``:

* **Format and locking** follow Hermes (``tools/memory_tool_store.py``): entries joined by
  ``"\\n§\\n"``, an exclusive ``flock`` on ``<file>.lock``, atomic replace, mode 600. Hermes and this
  module can therefore write the same file safely. ``tests/test_hermes_memory_admin.py`` pins the
  format against ``stackchan_voice.tools`` so the two cannot drift.
* **Compare-and-swap**: every read returns a ``hash`` (sha256 of the raw file bytes). A write
  carries the hash it was based on and is refused (``conflict``) when the file changed since, which
  is how a change made by Hermes between page load and click is caught. The comparison happens
  under the lock.
* **Compress** snapshots the file, asks Hermes (its API server) to consolidate with its own memory
  tool, and reports before/after plus a diff. A Hermes failure that left the file untouched leaves
  no backup behind. The lock cannot be held while Hermes works (its memory tool takes the same lock),
  so a fact that the voice tools or Hermes itself write meanwhile lands in the file. For that reason
  a result that grew is never rolled back by overwriting the file with the snapshot (that would drop
  such a fact): it is kept, flagged ``grew``, and the backup stays one Restore click away.
* **Threat rules** are Hermes's own: an entry that ``scan_for_threats(scope="strict")`` flags is
  refused, because Hermes would replace it with ``[BLOCKED: ...]`` when it loads memory.
* **Backups** are mode-600 copies of the raw bytes in ``backup_dir``; only the newest ``keep`` stay.

The files stay owned by whoever created them, so run this as the Hermes user (uid 1000 on the Pi):
a root-owned replacement would make the file unreadable by Hermes.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import difflib
import fcntl
import hashlib
import os
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator

import requests

from bridge.hermes_threat_patterns import scan_for_threats

ENTRY_DELIMITER = "\n§\n"  # Hermes memory_tool_store.ENTRY_DELIMITER

# dashboard target -> (file, default cap in chars, env var that overrides the cap)
TARGETS: dict[str, tuple[str, int, str]] = {
    "MEMORY": ("MEMORY.md", 6000, "STACKCHAN_MEMORY_CHAR_LIMIT"),
    "USER": ("USER.md", 1375, "STACKCHAN_USER_CHAR_LIMIT"),
    "PEOPLE": ("PEOPLE.md", 20000, "STACKCHAN_PEOPLE_CHAR_LIMIT"),
}
# Only these are Hermes's own memory (PEOPLE.md is written by the voice tools; Hermes cannot edit it).
HERMES_TARGET = {"MEMORY": "memory", "USER": "user"}

DEFAULT_KEEP_BACKUPS = 20
DEFAULT_HERMES_URL = "http://127.0.0.1:8650/v1"
_BACKUP_ID = re.compile(r"\d{8}T\d{6}(?:\d{6})?Z-(?:MEMORY|USER|PEOPLE)-(?:compress|restore)(?:-\d+)?")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

_COMPRESS_PROMPT = (
    "Housekeeping request from the dashboard owner. Consolidate your {name} memory using the memory "
    "tool: merge duplicate or overlapping entries, tighten wording, and keep every distinct fact "
    "that is still true. Do not invent anything and do not drop a fact just to save space. Use as "
    "few memory tool calls as you can (replace / remove). When finished, reply with the single word done."
)


class MemoryAdminError(Exception):
    """A refused or failed operation. ``kind`` is one of ``conflict`` (the file changed under the
    caller), ``rejected`` (bad input), ``not_found``, ``hermes`` (the compress call failed) or ``io``."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class MemoryView:
    target: str
    entries: list[str]
    used: int   # characters, as Hermes counts them (entries joined by the delimiter)
    cap: int
    hash: str   # pass back to edit/delete as ``expected_hash``
    exists: bool

    def as_dict(self) -> dict:
        return asdict(self)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


def _parse(raw: bytes) -> list[str]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise MemoryAdminError("io", "the memory file is not valid UTF-8") from None
    return [e for e in (x.strip() for x in text.split(ENTRY_DELIMITER)) if e]


def _join(entries: list[str]) -> str:
    return ENTRY_DELIMITER.join(entries)


class HermesMemory:
    def __init__(self, memory_dir: Path | str, backup_dir: Path | str, *,
                 hermes_url: str = DEFAULT_HERMES_URL, api_key: str = "",
                 caps: dict[str, int] | None = None, keep_backups: int = DEFAULT_KEEP_BACKUPS,
                 timeout_s: float = 120.0, environ: dict[str, str] | None = None) -> None:
        env = os.environ if environ is None else environ
        self.memory_dir, self.backup_dir = Path(memory_dir), Path(backup_dir)
        self.hermes_url, self.api_key = hermes_url.rstrip("/"), api_key
        self.keep, self.timeout_s = max(1, keep_backups), timeout_s
        self.caps = {name: self._cap(name, env, caps) for name in TARGETS}

    @staticmethod
    def _cap(name: str, env: dict[str, str], caps: dict[str, int] | None) -> int:
        if caps and name in caps:
            return caps[name]
        try:
            return max(1, int(env.get(TARGETS[name][2], "")))
        except ValueError:
            return TARGETS[name][1]

    # --- public verbs -------------------------------------------------------------------
    def list(self, target: str) -> MemoryView:
        """Entries, usage against the cap and the content hash. An absent file is an empty list."""
        path = self._path(target)
        return self._view(target, self._read_raw(path))

    def edit(self, target: str, index: int, text: str, expected_hash: str) -> MemoryView:
        """Replace one entry. Refused when the file changed since ``expected_hash``, when the text
        holds ``§`` or control characters, duplicates another entry, or would push the file past its
        cap (an edit that does not grow an over-cap file is allowed so it can be pruned)."""
        clean = self._clean(text)
        with self._locked(target) as path:
            raw, entries = self._checked(path, expected_hash)
            i = self._index(entries, index)
            if clean in entries[:i] + entries[i + 1:]:
                raise MemoryAdminError("rejected", "another entry already says that")
            new = [*entries[:i], clean, *entries[i + 1:]]
            self._guard_cap(target, len(_join(new)), len(_join(entries)))
            self._write(path, _join(new))
            return self._view(target, self._read_raw(path))

    def delete(self, target: str, index: int, expected_hash: str) -> MemoryView:
        with self._locked(target) as path:
            raw, entries = self._checked(path, expected_hash)
            i = self._index(entries, index)
            self._write(path, _join([*entries[:i], *entries[i + 1:]]))
            return self._view(target, self._read_raw(path))

    def compress(self, target: str) -> dict:
        """Back up, have Hermes consolidate, return ``{backup, before, after, diff, used_before,
        used_after, cap, grew}``. Hermes failing leaves the file as it was (and drops the pointless
        backup). A result larger than the original is kept and flagged ``grew``: the file may hold a
        fact written while Hermes worked, and putting the snapshot back would erase it."""
        if target not in HERMES_TARGET:
            raise MemoryAdminError("rejected", f"{target} is not Hermes memory, so Hermes cannot compress it")
        with self._locked(target) as path:
            before = self._view(target, self._read_raw(path))
            backup = self._backup(target, path, "compress")
        try:
            self._ask_hermes(target)
        except MemoryAdminError:
            if self.list(target).hash == before.hash:
                (self.backup_dir / f"{backup}.bak").unlink(missing_ok=True)
            raise
        after = self.list(target)
        diff = "".join(difflib.unified_diff(
            [e + "\n" for e in before.entries], [e + "\n" for e in after.entries],
            "before", "after", n=1))
        return {"backup": backup, "before": before.entries, "after": after.entries, "diff": diff,
                "used_before": before.used, "used_after": after.used, "cap": after.cap,
                "grew": after.used > before.used}

    def restore(self, backup_id: str) -> dict:
        """Put a backup's bytes back exactly; the current file is backed up first."""
        if not isinstance(backup_id, str) or not _BACKUP_ID.fullmatch(backup_id):
            raise MemoryAdminError("rejected", "not a backup id")
        source = self.backup_dir / f"{backup_id}.bak"
        try:
            raw = source.read_bytes()
        except FileNotFoundError:
            raise MemoryAdminError("not_found", "that backup no longer exists") from None
        except OSError as exc:
            raise MemoryAdminError("io", f"cannot read the backup ({type(exc).__name__})") from None
        _parse(raw)  # refuse a corrupt backup before touching the live file
        target = backup_id.split("-")[1]
        with self._locked(target) as path:
            safety = self._backup(target, path, "restore")
            self._write_bytes(path, raw)
        return {"restored": backup_id, "safety_backup": safety, "target": target}

    def backups(self) -> list[dict]:
        """Newest first: ``{id, target, reason, size}``."""
        names = sorted((p.stem for p in self.backup_dir.glob("*.bak")), reverse=True)  # a missing dir is just empty
        out = []
        for stem in names:
            if _BACKUP_ID.fullmatch(stem):
                _, target, reason = stem.split("-")[:3]
                out.append({"id": stem, "target": target, "reason": reason,
                            "size": (self.backup_dir / f"{stem}.bak").stat().st_size})
        return out

    # --- internals (the lock is held unless stated) ----------------------------------------
    def _path(self, target: str) -> Path:
        if target not in TARGETS:
            raise MemoryAdminError("rejected", f"unknown memory file {target!r}")
        return self.memory_dir / TARGETS[target][0]

    @contextmanager
    def _locked(self, target: str) -> Iterator[Path]:
        path = self._path(target)
        try:
            self.memory_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(path.with_name(path.name + ".lock"),
                         os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as exc:
            raise MemoryAdminError("io", f"cannot lock the memory file ({type(exc).__name__})") from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield path
        finally:
            os.close(fd)  # closing releases the flock

    @staticmethod
    def _read_raw(path: Path) -> bytes:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return b""
        except OSError as exc:
            raise MemoryAdminError("io", f"cannot read the memory file ({type(exc).__name__})") from None

    def _view(self, target: str, raw: bytes) -> MemoryView:
        entries = _parse(raw)
        return MemoryView(target, entries, len(_join(entries)), self.caps[target], _digest(raw), bool(raw))

    def _checked(self, path: Path, expected_hash: str) -> tuple[bytes, list[str]]:
        raw = self._read_raw(path)
        if _digest(raw) != expected_hash:
            raise MemoryAdminError("conflict", "the memory changed since you loaded it; reloaded")
        return raw, _parse(raw)

    @staticmethod
    def _index(entries: list[str], index: object) -> int:
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(entries):
            raise MemoryAdminError("not_found", "there is no such entry")
        return index

    def _clean(self, text: object) -> str:
        if not isinstance(text, str) or not text.strip():
            raise MemoryAdminError("rejected", "an entry cannot be empty (use delete to remove it)")
        if "§" in text:
            raise MemoryAdminError("rejected", "an entry cannot contain the § separator")
        if _CONTROL.search(text):
            raise MemoryAdminError("rejected", "an entry cannot contain control characters")
        clean = text.strip()
        # Hermes marks a flagged entry [BLOCKED] in its prompt (it never reads it), so refuse it here.
        if findings := scan_for_threats(clean, scope="strict"):
            raise MemoryAdminError(
                "rejected", f"Hermes would block that entry ({', '.join(findings)}): it reads like an instruction "
                            "or a secret, and Hermes would never use it")
        return clean

    def _guard_cap(self, target: str, new_used: int, old_used: int) -> None:
        cap = self.caps[target]
        if new_used > cap and new_used > old_used:
            raise MemoryAdminError("rejected", f"that would use {new_used} of {cap} characters; shorten it")

    def _write(self, path: Path, text: str) -> None:
        self._write_bytes(path, text.encode("utf-8"))

    @staticmethod
    def _write_bytes(path: Path, data: bytes) -> None:
        try:
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".mem_")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, 0o600)
                os.replace(tmp, path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise MemoryAdminError("io", f"cannot write the memory file ({type(exc).__name__})") from None

    def _backup(self, target: str, path: Path, reason: str) -> str:
        """Copy the file's raw bytes to a new mode-600 backup, then prune. Returns the backup id."""
        raw = self._read_raw(path)
        now = time.time()  # microseconds in the id keep same-second backups in creation order
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now)) + f"{int(now % 1 * 1e6):06d}Z"
        try:
            self.backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            n = 0
            while True:
                backup_id = f"{stamp}-{target}-{reason}" + (f"-{n:02d}" if n else "")
                try:
                    fd = os.open(self.backup_dir / f"{backup_id}.bak", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    break
                except FileExistsError:
                    n += 1
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            for old in self.backups()[self.keep:]:
                (self.backup_dir / f"{old['id']}.bak").unlink(missing_ok=True)
        except OSError as exc:
            raise MemoryAdminError("io", f"cannot write a backup ({type(exc).__name__}); nothing was changed") from None
        return backup_id

    def _ask_hermes(self, target: str) -> None:
        body = {
            "model": "stackchan", "stream": False,
            "messages": [{"role": "user", "content": _COMPRESS_PROMPT.format(name=HERMES_TARGET[target])}],
        }
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "X-Hermes-Session-Id": f"stackchan-memory-compress-{int(time.time())}"}
        try:
            resp = requests.post(f"{self.hermes_url}/chat/completions", json=body, headers=headers,
                                 timeout=self.timeout_s)
        except requests.Timeout:
            raise MemoryAdminError("hermes", "Hermes took too long to answer") from None
        except requests.RequestException:
            raise MemoryAdminError("hermes", "Hermes is not reachable") from None
        if resp.status_code != 200:
            raise MemoryAdminError("hermes", f"Hermes answered HTTP {resp.status_code}")
