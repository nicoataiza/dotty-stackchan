"""The focus timer: one persisted state that the phone (dashboard), the robot (Hermes tools) and the
expiry watcher all read and change.

Single source of truth
    One JSON file, ``STACKCHAN_FOCUS_TIMER_FILE``, in the state directory the dashboard container and the
    Pi host share (``deploy/pi/data/state``). Every read-modify-write holds an ``flock`` on a sibling
    ``.lock`` file and replaces the file atomically (temp file, fsync, ``os.replace``), so a phone tap
    and a spoken command at the same moment are applied one after the other, never interleaved, and a
    crash leaves the old or the new file, never half of one. The timer is wall-clock (``ends_at`` is an
    epoch), so it survives a restart of any process.

States: ``idle`` (nothing set), ``running``, ``stopped`` (stopped by the user, time left kept) and
``finished`` (ran out). ``running`` past ``ends_at`` becomes ``finished`` the first time anyone touches
the file (``_settle``), so a reader never sees a timer that is over but still "running".

Expiry fires once
    ``claim_expiry`` flips ``announce`` from ``pending`` to ``claimed`` under the lock and returns the
    timer only to the caller that made that flip. The watcher then speaks and records the outcome with
    ``record_announce``. Claiming before speaking makes the announcement at-most-once: a crash between the
    two loses it rather than repeating it. A restart finds the same file, so it cannot fire twice either.

Bounds: 1 to 180 minutes, a label of at most 40 printable characters. Input is untrusted (it comes from
model output and from a form), so every public method validates and raises ``TimerError`` whose ``say`` is
fit to be spoken. Stdlib only. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import re
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

log = logging.getLogger("stackchan_apps.focus_timer")

MIN_MINUTES, MAX_MINUTES = 1, 180
LABEL_MAX = 40
LOCK_WAIT_S = 5.0
STALE_ANNOUNCE_S = 600.0  # a timer that ran out this long ago (the Pi was off) is shown, not spoken
STATES = ("idle", "running", "stopped", "finished")
# announce: none (nothing to announce) | pending (finished, not yet claimed) | claimed (watcher is speaking)
# | spoken | robot_offline | stale | error (the outcome the watcher recorded)
ANNOUNCE_OUTCOMES = ("spoken", "robot_offline", "stale", "error")
ENV_FILE = "STACKCHAN_FOCUS_TIMER_FILE"

_IDLE: dict[str, Any] = {
    "state": "idle", "duration_s": 0, "started_at": 0.0, "ends_at": 0.0, "remaining_s": 0.0,
    "label": "", "finished_at": 0.0, "announce": "none", "source": "", "rev": 0, "updated_at": 0.0,
}


class TimerError(Exception):
    """A refused request. ``say`` is plain and speakable; ``code`` is for machines and tests."""

    def __init__(self, code: str, say: str) -> None:
        super().__init__(say)
        self.code, self.say = code, say


def parse_minutes(value: Any) -> int:
    """Whole minutes from an int, an integral float or a digit string; refuse anything else or out of range."""
    if isinstance(value, bool):
        raise TimerError("bad_minutes", "I didn't catch how many minutes.")
    if isinstance(value, float) and math.isfinite(value) and value == int(value):
        value = int(value)
    elif isinstance(value, str) and re.fullmatch(r"\s*\d{1,6}\s*", value):
        value = int(value)
    if not isinstance(value, int):
        raise TimerError("bad_minutes", "I didn't catch how many minutes.")
    if not MIN_MINUTES <= value <= MAX_MINUTES:
        raise TimerError("minutes_out_of_range",
                         f"A focus timer can run from {MIN_MINUTES} to {MAX_MINUTES} minutes.")
    return value


def clean_label(value: Any) -> str:
    """Single-line, control-free label of at most ``LABEL_MAX`` characters; ``""`` when absent."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TimerError("bad_label", "I didn't understand the timer's name.")
    kept = "".join(" " if ch.isspace() else ch for ch in value
                   if ch.isspace() or unicodedata.category(ch)[0] != "C")
    text = " ".join(kept.split())
    if len(text) > LABEL_MAX:
        raise TimerError("label_too_long", f"Please keep the timer's name under {LABEL_MAX} characters.")
    return text


def _num(raw: dict, key: str) -> float:
    value = raw.get(key, 0.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(key)
    return float(value)


def _coerce(raw: Any) -> dict[str, Any]:
    """A stored record checked field by field; anything odd (hand-edited, truncated, wrong types) is an
    idle timer. The file is on a shared volume, so it is input, not trusted state."""
    try:
        if not isinstance(raw, dict) or raw.get("state") not in STATES:
            raise ValueError("state")
        rec = dict(_IDLE)
        rec["state"] = raw["state"]
        for key in ("started_at", "ends_at", "remaining_s", "finished_at", "updated_at"):
            rec[key] = _num(raw, key)
        duration = _num(raw, "duration_s")
        rec["duration_s"] = int(duration)
        rec["rev"] = int(_num(raw, "rev"))
        rec["label"] = clean_label(raw.get("label", ""))
        rec["source"] = str(raw.get("source", ""))[:20]
        announce = raw.get("announce", "none")
        if announce not in ("none", "pending", "claimed", *ANNOUNCE_OUTCOMES):
            raise ValueError("announce")
        rec["announce"] = announce
        if rec["state"] != "idle" and not 0 < rec["duration_s"] <= MAX_MINUTES * 60:
            raise ValueError("duration_s")
        if rec["state"] == "running" and rec["ends_at"] <= 0:
            raise ValueError("ends_at")
        return rec
    except (ValueError, TimerError, OverflowError):
        return dict(_IDLE, rev=_safe_rev(raw))


def _safe_rev(raw: Any) -> int:
    rev = raw.get("rev") if isinstance(raw, dict) else None
    return rev if isinstance(rev, int) and not isinstance(rev, bool) and rev >= 0 else 0


def view(rec: dict[str, Any], now: float) -> dict[str, Any]:
    """The public picture of a record: ``remaining_s`` (whole seconds, rounded up so 0 means over) and ``now``."""
    left = rec["remaining_s"]
    if rec["state"] == "running":
        left = max(0.0, rec["ends_at"] - now)
    elif rec["state"] in ("idle", "finished"):
        left = 0.0
    out = dict(rec)
    out["remaining_s"] = math.ceil(left)
    out["now"] = now
    return out


class FocusTimer:
    """The focus-timer state behind one file. Cheap to construct; holds no open handles between calls."""

    def __init__(self, path: str | os.PathLike[str], clock: Callable[[], float] = time.time,
                 adopt_dir_owner: bool = False) -> None:
        """``adopt_dir_owner``: for a writer that runs as root (the xiaozhi container) over a state directory owned
        by the host user. Every file it creates or replaces (the lock, the state file) is handed to the directory's
        owner, mode 0600, so the dashboard and Hermes (the owner's uid) can still lock and replace it. A no-op unless
        the process really is root and the directory is not root's."""
        self.path = Path(path)
        self._lock_path = self.path.with_name(self.path.name + ".lock")
        self._clock = clock
        self._adopt = adopt_dir_owner

    def _hand_to_dir_owner(self, fd: int) -> None:
        """fchown ``fd`` to the state directory's owner (and 0600) when adopting as root. Works on the descriptor,
        never a path, so a symlink swapped in after the open cannot redirect it."""
        if not self._adopt or os.geteuid() != 0:
            return
        owner = self.path.parent.stat()
        if owner.st_uid == 0:
            return
        os.fchown(fd, owner.st_uid, owner.st_gid)
        os.fchmod(fd, 0o600)

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> "FocusTimer":
        value = (environ if environ is not None else os.environ).get(ENV_FILE, "").strip()
        if not value:
            raise TimerError("not_configured", "The focus timer isn't set up.")
        return cls(value)

    # --- storage -------------------------------------------------------------------------
    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Exclusive lock on the sibling lock file, bounded: a stuck holder fails us, it never hangs us."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # O_NOFOLLOW: the lock is never a symlink (a root writer must not be steered by one). New locks are 0600.
            handle = os.fdopen(os.open(self._lock_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600), "a")
            try:
                self._hand_to_dir_owner(handle.fileno())
            except OSError:
                handle.close()
                raise
        except OSError:
            log.exception("focus timer: state directory unusable")
            raise TimerError("storage", "I can't reach the timer's storage right now.") from None
        with handle:
            deadline = time.monotonic() + LOCK_WAIT_S
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimerError("busy", "The timer is busy, please try again.") from None
                    time.sleep(0.005)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def _load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return dict(_IDLE)
        except (OSError, ValueError):
            log.warning("focus timer: %s unreadable; treating the timer as idle", self.path.name)
            return dict(_IDLE)
        return _coerce(raw)

    def _save(self, rec: dict[str, Any], now: float) -> None:
        rec["rev"] += 1
        rec["updated_at"] = now
        try:
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".focus-timer-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    self._hand_to_dir_owner(fd)   # before the replace: the owner never sees a file it cannot replace
                    json.dump(rec, out, separators=(",", ":"))
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            log.exception("focus timer: could not save")
            raise TimerError("storage", "I couldn't save the timer.") from None

    @staticmethod
    def _settle(rec: dict[str, Any], now: float) -> None:
        """running past its end -> finished, announcement pending (done under the lock by whoever looks first).
        A claim older than ``STALE_ANNOUNCE_S`` is a crashed claimer: it becomes ``stale``."""
        if rec["state"] == "running" and now >= rec["ends_at"]:
            rec.update(state="finished", finished_at=rec["ends_at"], remaining_s=0.0, announce="pending")
        elif rec["state"] == "finished" and rec["announce"] == "claimed" and now - rec["finished_at"] > STALE_ANNOUNCE_S:
            rec["announce"] = "stale"  # the claimer died between claiming and recording; do not show "telling the robot" forever

    def _transact(self, change: Callable[[dict[str, Any], float], Any]) -> tuple[Any, dict[str, Any]]:
        """Lock, load, settle, apply ``change(rec, now)``, save when anything changed. A refusal from
        ``change`` still saves what settling did. Returns (change's result, the resulting view)."""
        with self._locked():
            now = self._clock()
            rec = self._load()
            before = dict(rec)
            self._settle(rec, now)
            refusal: TimerError | None = None
            result = None
            try:
                result = change(rec, now)
            except TimerError as exc:
                refusal = exc
            if rec != before:
                self._save(rec, now)
            if refusal:
                raise refusal
            return result, view(rec, now)

    # --- the operations ---------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return self._transact(lambda rec, now: None)[1]

    def start(self, minutes: Any, label: Any = None, source: str = "") -> dict[str, Any]:
        """Start (or restart) a timer; the result has ``replaced`` true when one was already counting."""
        mins, name = parse_minutes(minutes), clean_label(label)

        def change(rec: dict[str, Any], now: float) -> bool:
            replaced = rec["state"] == "running"
            rec.update(state="running", duration_s=mins * 60, started_at=now, ends_at=now + mins * 60,
                       remaining_s=0.0, label=name, finished_at=0.0, announce="none", source=source[:20])
            return replaced

        replaced, out = self._transact(change)
        return dict(out, replaced=replaced)

    def stop(self, source: str = "") -> dict[str, Any]:
        """Stop a running timer, keeping the time left. Nothing running: unchanged, ``changed`` false."""
        def change(rec: dict[str, Any], now: float) -> bool:
            if rec["state"] != "running":
                return False
            rec.update(state="stopped", remaining_s=max(0.0, rec["ends_at"] - now), source=source[:20])
            return True

        changed, out = self._transact(change)
        return dict(out, changed=changed)

    def extend(self, minutes: Any, source: str = "") -> dict[str, Any]:
        """Add minutes to the running timer; the time left may not pass the 180 minute ceiling."""
        mins = parse_minutes(minutes)

        def change(rec: dict[str, Any], now: float) -> None:
            if rec["state"] != "running":
                raise TimerError("not_running", "There's no timer running to add time to.")
            if rec["ends_at"] - now + mins * 60 > MAX_MINUTES * 60:
                raise TimerError("minutes_out_of_range",
                                 f"A focus timer can't have more than {MAX_MINUTES} minutes left.")
            ends = rec["ends_at"] + mins * 60
            # duration_s is the length the progress bar divides by. Repeated extensions would grow it without
            # bound (each +N is allowed while the time LEFT is under the ceiling), and _coerce refuses a record
            # past the ceiling, so cap it, but never below the time left.
            total = min(rec["duration_s"] + mins * 60, MAX_MINUTES * 60)
            rec.update(ends_at=ends, duration_s=max(total, math.ceil(ends - now)), source=source[:20])

        return self._transact(change)[1]

    # --- expiry ---------------------------------------------------------------------------
    def claim_expiry(self) -> dict[str, Any] | None:
        """The finished timer, once: to the single caller that turns ``pending`` into ``claimed``; else None.

        A lock-free peek keeps the watcher's every-second check from taking the lock when nothing is due."""
        peek = self._load()
        if not (peek["announce"] == "pending" or (peek["state"] == "running" and self._clock() >= peek["ends_at"])):
            return None

        def change(rec: dict[str, Any], now: float) -> bool:
            if rec["state"] == "finished" and rec["announce"] == "pending":
                rec["announce"] = "claimed"
                return True
            return False

        won, out = self._transact(change)
        return out if won else None

    def record_announce(self, finished_at: float, outcome: str) -> None:
        """Record what became of the claimed announcement; ignored when that timer is no longer the current one."""
        if outcome not in ANNOUNCE_OUTCOMES:
            raise ValueError(f"unknown announce outcome {outcome!r}")

        def change(rec: dict[str, Any], now: float) -> None:
            if rec["state"] == "finished" and rec["announce"] == "claimed" and rec["finished_at"] == finished_at:
                rec["announce"] = outcome

        self._transact(change)
