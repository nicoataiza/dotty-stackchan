"""The flashcard deck picker's state: which Anki deck Jenny studies when the owner does not name one, and a
snapshot of the decks (names and due counts) so the dashboard and the robot can offer a list without opening
the collection.

Three writers share one JSON file, ``STACKCHAN_ANKI_STUDY_FILE``, in the state directory the dashboard
container, the xiaozhi container and the Hermes host share (``deploy/pi/data/state``):

* the Anki MCP server (Hermes host) writes the **snapshot** whenever it has the collection open, and the
  selection when the owner says "study my C plus plus references deck";
* the dashboard's Flashcards card (uid of the host user) writes the selection from the phone;
* xiaozhi (root) writes the selection for the robot's Settings > Flashcards page, with ``adopt_dir_owner``.

Every read-modify-write holds an ``flock`` on a sibling ``.lock`` file and replaces the file atomically (temp
file, fsync, ``os.replace``), exactly the focus timer's rules. The file is on a shared volume, so it is input,
not trusted state: every field is re-validated when it is read, and a bad file reads as "nothing selected, no
decks".

Deck names are the owner's data. They are kept verbatim (a selection must match a snapshot name exactly) but
bounded: at most ``MAX_DECKS`` decks, ``NAME_MAX_BYTES`` UTF-8 bytes each, no control characters. A deck that
does not fit is left out of the snapshot (it can still be named by voice). ``rev`` changes only when the
selection, the deck list or the sync status changes, never on a refresh that found the same thing, so a polling phone
does not redraw for nothing.

Sync button (dashboard, robot, voice): the phone and the robot cannot open the collection (the Anki server owns it), so
they leave a **request** in this file (``request_sync``: ``sync_requested_at`` / ``sync_requested_by``) and the Anki
server, which polls the file, runs the normal incremental sync and writes the **result** (``record_sync``:
``last_sync_at`` / ``last_sync_result`` / ``last_sync_by``). A request is pending while ``sync_served_at`` differs
from ``sync_requested_at``; asking again while one is pending changes nothing (duplicates coalesce). ``sync_wait``
says the server is holding the request until a running review's own sync. Nothing here ever syncs. Stdlib only. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import stat
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

log = logging.getLogger("stackchan_apps.anki_study")

ENV_FILE = "STACKCHAN_ANKI_STUDY_FILE"
MAX_DECKS = 120
NAME_MAX_BYTES = 160
MAX_DUE = 1_000_000
MAX_FILE_BYTES = 64 * 1024
LOCK_WAIT_S = 5.0
SOURCES = ("", "phone", "robot", "voice")
SYNC_RESULTS = ("", "ok", "network", "auth", "refused", "failed", "busy")   # "" = never synced
SYNC_WAITS = ("", "review")
SYNC_STALL_S = 90.0         # a request nobody has answered for this long: the Anki server is not running or is stuck
SYNC_WAIT_STALL_S = 3600.0  # a request held for a review: the review's idle expiry is 30 minutes, so this is long gone


class StudyError(Exception):
    """A refused request. ``say`` is plain and speakable; ``code`` is for machines and tests."""

    def __init__(self, code: str, say: str) -> None:
        super().__init__(say)
        self.code, self.say = code, say


def valid_name(value: Any) -> bool:
    """A deck name the snapshot can carry: a non-empty string of printable characters within the byte budget."""
    return (isinstance(value, str) and bool(value.strip()) and len(value.encode("utf-8", "surrogatepass")) <= NAME_MAX_BYTES
            and not any(unicodedata.category(ch)[0] == "C" for ch in value)
            and not any("\ud800" <= ch <= "\udfff" for ch in value))


def clean_decks(raw: Any) -> list[dict[str, Any]]:
    """The snapshot rows (``{"name", "due"}``) that are well formed, first occurrence of a name only, at most
    ``MAX_DECKS``. Rows may carry more keys (the reviewer's rows do); only these two are kept."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in raw if isinstance(raw, list) else []:
        if len(out) >= MAX_DECKS:
            break
        if not isinstance(row, dict):
            continue
        name, due = row.get("name"), row.get("due")
        if not valid_name(name) or name in seen or isinstance(due, bool) or not isinstance(due, int) or not 0 <= due <= MAX_DUE:
            continue
        seen.add(name)
        out.append({"name": name, "due": due})
    return out


def _num(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return 0.0
    return float(value)


def _coerce(raw: Any) -> dict[str, Any]:
    """A stored record checked field by field; anything odd is the empty record."""
    rec: dict[str, Any] = {"selected_deck": None, "selected_by": "", "selected_at": 0.0, "decks": [],
                           "decks_updated_at": 0.0, "rev": 0, "sync_requested_at": 0.0, "sync_requested_by": "",
                           "sync_served_at": 0.0, "sync_wait": "", "last_sync_at": 0.0, "last_sync_result": "",
                           "last_sync_by": ""}
    if not isinstance(raw, dict):
        return rec
    rev = raw.get("rev")
    rec["rev"] = rev if isinstance(rev, int) and not isinstance(rev, bool) and 0 <= rev < 2**31 else 0
    rec["decks"] = clean_decks(raw.get("decks"))
    rec["decks_updated_at"] = _num(raw.get("decks_updated_at"))
    if valid_name(raw.get("selected_deck")):
        rec["selected_deck"] = raw["selected_deck"]
        rec["selected_at"] = _num(raw.get("selected_at"))
        rec["selected_by"] = raw.get("selected_by") if raw.get("selected_by") in SOURCES else ""
    rec["sync_requested_at"] = _num(raw.get("sync_requested_at"))
    rec["sync_served_at"] = _num(raw.get("sync_served_at"))
    if rec["sync_requested_at"]:
        rec["sync_requested_by"] = raw.get("sync_requested_by") if raw.get("sync_requested_by") in SOURCES else ""
        rec["sync_wait"] = raw.get("sync_wait") if raw.get("sync_wait") in SYNC_WAITS else ""
    rec["last_sync_at"] = _num(raw.get("last_sync_at"))
    if rec["last_sync_at"]:
        rec["last_sync_result"] = raw.get("last_sync_result") if raw.get("last_sync_result") in SYNC_RESULTS else "failed"
        rec["last_sync_by"] = raw.get("last_sync_by") if raw.get("last_sync_by") in SOURCES else ""
    return rec


def sync_pending(rec: dict[str, Any]) -> bool:
    """A sync was requested and the Anki server has not answered that request yet."""
    return bool(rec["sync_requested_at"]) and rec["sync_requested_at"] != rec["sync_served_at"]


def sync_state(rec: dict[str, Any], now: float) -> str:
    """``idle`` | ``pending`` (asked, answer expected within seconds) | ``waiting`` (held until the running review
    syncs) | ``stalled`` (asked long ago, nobody answered: the Anki server is down or stuck)."""
    if not sync_pending(rec):
        return "idle"
    waited = now - rec["sync_requested_at"]
    if rec["sync_wait"]:
        return "stalled" if waited > SYNC_WAIT_STALL_S else "waiting"
    return "stalled" if waited > SYNC_STALL_S else "pending"


def view(rec: dict[str, Any], now: float) -> dict[str, Any]:
    """The public picture of a record: adds ``selected_exists`` / ``selected_due`` (looked up in the snapshot),
    ``age_s`` (whole seconds since the snapshot was taken, None when there is none), ``now`` and the sync picture:
    ``sync_state`` (see ``sync_state``) and ``sync_age_s`` (whole seconds since the last sync attempt, None for never)."""
    due = {d["name"]: d["due"] for d in rec["decks"]}
    chosen = rec["selected_deck"]
    out = dict(rec)
    out["selected_exists"] = chosen in due
    out["selected_due"] = due.get(chosen) if chosen else None
    out["age_s"] = int(max(0.0, now - rec["decks_updated_at"])) if rec["decks_updated_at"] else None
    out["now"] = now
    out["sync_state"] = sync_state(rec, now)
    out["sync_age_s"] = int(max(0.0, now - rec["last_sync_at"])) if rec["last_sync_at"] else None
    return out


class AnkiStudy:
    """The picker state behind one file. Cheap to construct; holds no open handles between calls."""

    def __init__(self, path: str | os.PathLike[str], clock: Callable[[], float] = time.time,
                 adopt_dir_owner: bool = False) -> None:
        """``adopt_dir_owner``: for a writer that runs as root (the xiaozhi container) over a state directory owned
        by the host user. Files it creates or replaces are handed to the directory's owner, mode 0600, so the
        dashboard and Hermes can still lock and replace them. A no-op unless the process really is root."""
        self.path = Path(path)
        self._lock_path = self.path.with_name(self.path.name + ".lock")
        self._clock = clock
        self._adopt = adopt_dir_owner

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None, **kwargs: Any) -> "AnkiStudy | None":
        """The study state named by ``STACKCHAN_ANKI_STUDY_FILE``, or None when it is not set (the feature is off)."""
        value = (environ if environ is not None else os.environ).get(ENV_FILE, "").strip()
        return cls(value, **kwargs) if value else None

    def _hand_to_dir_owner(self, fd: int) -> None:
        if not self._adopt or os.geteuid() != 0:
            return
        owner = self.path.parent.stat()
        if owner.st_uid == 0:
            return
        os.fchown(fd, owner.st_uid, owner.st_gid)
        os.fchmod(fd, 0o600)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Exclusive lock on the sibling lock file, bounded: a stuck holder fails us, it never hangs us."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = os.fdopen(os.open(self._lock_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600), "a")
            try:
                self._hand_to_dir_owner(handle.fileno())
            except OSError:
                handle.close()
                raise
        except OSError:
            log.exception("anki study: state directory unusable")
            raise StudyError("storage", "I can't reach the flashcard settings right now.") from None
        with handle:
            deadline = time.monotonic() + LOCK_WAIT_S
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise StudyError("busy", "The flashcard settings are busy, please try again.") from None
                    time.sleep(0.005)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def peek(self) -> dict[str, Any]:
        """The stored record without taking the lock (the file is replaced atomically, so a read is always whole).
        A missing, unreadable, oversized, non-regular or odd file is the empty record."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return _coerce(None)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return _coerce(None)
            raw = os.read(fd, MAX_FILE_BYTES + 1)
        except OSError:
            return _coerce(None)
        finally:
            os.close(fd)
        try:
            return _coerce(json.loads(raw)) if len(raw) <= MAX_FILE_BYTES else _coerce(None)
        except ValueError:
            log.warning("anki study: %s unreadable; treating it as empty", self.path.name)
            return _coerce(None)

    def _save(self, rec: dict[str, Any]) -> None:
        try:
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".anki-study-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    self._hand_to_dir_owner(fd)   # before the replace: the owner never sees a file it cannot replace
                    json.dump(rec, out, separators=(",", ":"), ensure_ascii=False)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            log.exception("anki study: could not save")
            raise StudyError("storage", "I couldn't save the flashcard settings.") from None

    def _transact(self, change: Callable[[dict[str, Any], float], bool]) -> dict[str, Any]:
        """Lock, load, apply ``change(rec, now)``; it returns True when the selection or deck list changed (rev
        goes up and the file is saved) and may also edit timestamps in place (saved without a rev bump)."""
        with self._locked():
            now = self._clock()
            rec = self.peek()
            before = json.dumps(rec, sort_keys=True)
            if change(rec, now):
                rec["rev"] = (rec["rev"] + 1) % 2**31
            if json.dumps(rec, sort_keys=True) != before:
                self._save(rec)
            return view(rec, now)

    # --- the operations ---------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return view(self.peek(), self._clock())

    def update_decks(self, decks: Any) -> dict[str, Any]:
        """Store a fresh snapshot (rows with ``name`` and ``due``). The selection is left alone even if its deck is
        gone; ``selected_exists`` says so and every user of the selection checks it."""
        rows = clean_decks(decks)

        def change(rec: dict[str, Any], now: float) -> bool:
            changed = rows != rec["decks"]
            rec["decks"], rec["decks_updated_at"] = rows, now
            return changed

        return self._transact(change)

    def select(self, name: Any, source: str = "") -> dict[str, Any]:
        """Make ``name`` the deck to study. It must be a deck in the snapshot, spelled exactly."""
        if not valid_name(name):
            raise StudyError("bad_deck", "I can't use that deck name.")

        def change(rec: dict[str, Any], now: float) -> bool:
            if not any(d["name"] == name for d in rec["decks"]):
                raise StudyError("unknown_deck", "I don't know that deck. The list may have changed, try again.")
            if rec["selected_deck"] == name:
                return False
            rec.update(selected_deck=name, selected_by=source if source in SOURCES else "", selected_at=now)
            return True

        return self._transact(change)

    # --- the sync button ---------------------------------------------------------------------
    def request_sync(self, source: str = "") -> dict[str, Any]:
        """Ask the Anki server for a sync now. A request already pending (and not stalled) is left as it is, so a
        double tap or two devices asking at once make one sync. Never syncs by itself."""
        def change(rec: dict[str, Any], now: float) -> bool:
            if sync_state(rec, now) in ("pending", "waiting"):
                return False
            # a clock that has not moved since the last answer must still make a request that differs from it
            stamp = math.nextafter(now, math.inf) if now <= rec["sync_served_at"] else now
            rec.update(sync_requested_at=stamp, sync_requested_by=source if source in SOURCES else "", sync_wait="")
            return True

        return self._transact(change)

    def hold_sync(self) -> bool:
        """The Anki server cannot sync now (a review is running): note that the request waits for the review's own
        sync. True when that changed anything (a pending request that was not already marked)."""
        out = {"changed": False}

        def change(rec: dict[str, Any], now: float) -> bool:
            out["changed"] = sync_pending(rec) and rec["sync_wait"] != "review"
            if out["changed"]:
                rec["sync_wait"] = "review"
            return out["changed"]

        self._transact(change)
        return out["changed"]

    def serve_sync(self) -> dict[str, Any]:
        """Mark the pending request answered without a new result (a sync a moment ago already covers it)."""
        def change(rec: dict[str, Any], now: float) -> bool:
            if not sync_pending(rec):
                return False
            rec.update(sync_served_at=rec["sync_requested_at"], sync_wait="")
            return True

        return self._transact(change)

    def record_sync(self, result: str, by: str = "", started: float | None = None) -> dict[str, Any]:
        """A sync attempt finished, for whatever reason (a request, a review, the 30-minute refresh): store its outcome
        (``result`` is one of ``SYNC_RESULTS``; anything else is ``failed``). A pending request made no later than
        ``started`` (any, when ``started`` is None) is answered by it, and its requester is who the sync is credited to."""
        result = result if result in SYNC_RESULTS[1:] else "failed"

        def change(rec: dict[str, Any], now: float) -> bool:
            who = by if by in SOURCES else ""
            if sync_pending(rec) and (started is None or rec["sync_requested_at"] <= started):
                rec.update(sync_served_at=rec["sync_requested_at"], sync_wait="")
                who = who or rec["sync_requested_by"]
            rec.update(last_sync_at=now, last_sync_result=result, last_sync_by=who)
            return True

        return self._transact(change)

    def clear(self, source: str = "") -> dict[str, Any]:
        """Back to asking each time. Nothing selected: unchanged."""
        def change(rec: dict[str, Any], now: float) -> bool:
            if rec["selected_deck"] is None:
                return False
            rec.update(selected_deck=None, selected_by="", selected_at=0.0)
            return True

        return self._transact(change)
