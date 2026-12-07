"""The review session: one local collection, one card at a time, graded with Anki's own scheduler.

``Reviewer`` is the only owner of the open collection. Every public method is serialised behind one
process-wide mutex (Hermes may call tools concurrently) and returns ``{"ok", "say", ...}``; ``say`` is
speakable, extra keys (``compare``, ``left``, ...) are for the model.

Flow: ``start`` (syncs first when the last sync is over 5 minutes old) -> ``check(answer)`` (reveals the back
and returns a comparison aid; the model judges) -> ``grade(ease)`` (records it with the real scheduler and
returns the next front) ... ``stop`` (syncs, summarises). ``regrade_last`` replaces the last grade with
Anki's undo, never doubling it. ``skip`` buries the card until tomorrow (Anki's own skip).

Syncs: before the first use, when the last one is over 5 minutes old at ``start``, every 10 graded cards or
5 minutes during a session (done just before a grade is recorded, so the previous card's undo is not needed
any more), and at ``stop``. A failed sync never stops the review; the reviews stay local until the next one.
Sync rules (download-only full syncs) live in ``syncer``. The collection closes after 30 idle minutes.

Deck picker: whenever the collection is open and the decks are read (``decks``, ``start``, ``stop``, ``select_deck``,
and ``refresh_snapshot`` every 30 minutes from ``tools``) the names and due counts are written to the state file shared
with the dashboard and the robot. ``start`` with no deck uses the deck the owner picked there, when it still exists.

Sync button: every sync attempt, whatever started it (a review, the 30-minute refresh, the owner), writes its outcome to
that state file. The dashboard's and the robot's Sync buttons leave a request in it instead (they cannot open the
collection); ``serve_sync_request`` answers it from the refresher's poll, and ``sync_flashcards`` is the voice tool. The
rules are the same for all three: at most one real sync per ``SYNC_MIN_GAP_S`` (a request inside that window is answered
with the sync that just happened), duplicates coalesce in the state file, a request made while a review runs waits for
that review's own next sync (every 5 minutes or 10 cards, or its end) instead of risking the review's place, and only
the voice tool, spoken by the person in the review, syncs in the middle of one. All go through ``syncer.sync``: a full
sync is download-only, never an upload.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from functools import wraps
from typing import Any, Callable

from . import syncer
from .cardtext import CardText, render_card
from .compare import compare
from .config import Config
from .deckmatch import find_deck
from .store import CollectionBusy, CollectionLock, open_collection, read_state, write_state
from .studylink import open_study

log = logging.getLogger("stackchan_anki")

EASES = {"again": 1, "hard": 2, "good": 3, "easy": 4}
SYNC_STALE_S = 300
SYNC_EVERY_CARDS = 10
SYNC_EVERY_S = 300
SYNC_RETRY_S = 120   # after a failed sync, wait this long before trying again
IDLE_CLOSE_S = 1800
MUTEX_WAIT_S = 30
IO_TIMEOUT_S = 30
MAX_DECKS_SPOKEN = 8
SYNC_MIN_GAP_S = 30  # no two real sync attempts closer than this, whoever asks


class Busy(Exception):
    """Another tool call (or process) holds the collection."""


def _serial(fn: Callable) -> Callable:
    @wraps(fn)
    def inner(self: "Reviewer", *args: Any, **kw: Any) -> dict:
        if not self._mutex.acquire(timeout=MUTEX_WAIT_S):
            raise Busy("Anki is busy with another request.")
        try:
            self._expire_if_idle()
            try:
                return fn(self, *args, **kw)
            finally:
                self._touch()
        finally:
            self._mutex.release()
    return inner


def _n(count: int, noun: str = "card") -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def make_auth(cfg: Config) -> Any:
    from anki.sync import SyncAuth

    return SyncAuth(hkey=cfg.hkey, endpoint=cfg.endpoint or None, io_timeout_secs=IO_TIMEOUT_S)


class Reviewer:
    def __init__(self, cfg: Config, *, clock: Callable[[], float] = time.time,
                 auth_factory: Callable[[Config], Any] = make_auth,
                 opener: Callable[[Config, CollectionLock], Any] = open_collection,
                 study: Any = None) -> None:
        """``study``: the deck picker state (``AnkiStudy``); by default the one ``cfg.study_file`` names, if any."""
        self.cfg, self._clock, self._auth_factory, self._opener = cfg, clock, auth_factory, opener
        self._study = study if study is not None else open_study(cfg)
        self._mutex = threading.Lock()
        self._flock = CollectionLock(cfg.lock_path)
        self._col: Any = None
        self._auth: Any = None
        self._reaper: threading.Timer | None = None
        self._state = read_state(cfg)
        self._last_active = clock()
        self._retry_at = 0.0
        self._last_sync_attempt: tuple[float, str] | None = None   # (when, result code) of the last real sync attempt here
        self._reset_session()

    # -- session state -----------------------------------------------------------------------
    def _reset_session(self) -> None:
        self.active = False
        self._deck_id = 0
        self._deck_name = ""
        self._card: Any = None
        self._text: CardText | None = None
        self._checked = False
        self._attempt: dict = {}
        self._skipped = 0
        self._results: list[tuple[int, int]] = []   # (card id, ease) for each graded card, last grade wins
        self._since_sync = 0
        self._last_graded: tuple[int, int] | None = None
        self._last_attempt: dict = {}
        self._answer_step = -1   # Anki's undo step right after our last answer: regrade only while it is still the last

    @property
    def _last_sync(self) -> float:
        return float(self._state.get("last_sync", 0) or 0)

    # -- opening, idling ---------------------------------------------------------------------
    def _open(self) -> Any:
        if self._col is None:
            try:
                self._col = self._opener(self.cfg, self._flock)
            except CollectionBusy as exc:
                raise Busy("Anki is open in another program on the Pi.") from exc
        return self._col

    def _close(self) -> None:
        if self._col is not None:
            try:
                self._col.close()
            finally:
                self._col = None
                self._flock.release()

    def _touch(self) -> None:
        self._last_active = self._clock()
        if self._reaper:
            self._reaper.cancel()
        self._reaper = None
        if self._col is not None:
            self._reaper = threading.Timer(IDLE_CLOSE_S + 1, self._reap)
            self._reaper.daemon = True
            self._reaper.start()

    def _expire_if_idle(self) -> None:
        if self._col is not None and self._clock() - self._last_active > IDLE_CLOSE_S:
            self._finish_quietly()

    def _finish_quietly(self) -> None:
        """Sync what was reviewed, then release the collection (idle expiry)."""
        try:
            if self._results or self._since_sync:
                self._sync()
        except syncer.SyncRefused:
            log.warning("idle sync skipped")
        finally:
            self._close()
            self._reset_session()

    def _reap(self) -> None:
        if self._mutex.acquire(blocking=False):
            try:
                if self._col is not None and self._clock() - self._last_active > IDLE_CLOSE_S:
                    self._finish_quietly()
            finally:
                self._mutex.release()

    # -- sync --------------------------------------------------------------------------------
    def _sync(self, by: str = "") -> str:
        """Sync now and record the outcome for the dashboard and the robot (``by``: who asked, "" for the review's own
        syncs). Returns "synced" or "downloaded"; raises ``syncer.SyncRefused`` (speakable) or ``Busy`` (the collection is
        open in another program: nothing was tried, so nothing is recorded; a caller that was asked says so itself)."""
        started = self._clock()
        try:
            result = self._do_sync()
        except syncer.SyncRefused as exc:
            self._note_attempt(started, exc.code, by)
            raise
        except Busy:
            raise
        except Exception:
            self._note_attempt(started, "failed", by)   # any other failure still counts: the 30 s debounce stops a retry storm
            raise
        self._note_attempt(started, "ok", by)
        return result

    def _note_attempt(self, started: float, code: str, by: str) -> None:
        self._last_sync_attempt = (self._clock(), code)
        if self._study is None:
            return
        try:
            self._study.record_sync(code, by, started)
        except Exception as exc:  # noqa: BLE001 - the status file is a convenience, never a reason to fail a sync
            log.warning("sync status not written (%s)", type(exc).__name__)

    def _recent_attempt(self) -> str:
        """The result code of a sync attempt made less than ``SYNC_MIN_GAP_S`` ago in this process, else ""."""
        at = self._last_sync_attempt
        return at[1] if at and 0 <= self._clock() - at[0] < SYNC_MIN_GAP_S else ""

    def _do_sync(self) -> str:
        col = self._open()
        if self._auth is None:
            self._auth = self._auth_factory(self.cfg)
            learned = self._state.get("endpoint")
            if learned and not self.cfg.endpoint:
                self._auth.endpoint = learned
        result, endpoint = syncer.sync(col, self._auth, backup_dir=self.cfg.backup_dir)
        self._state["last_sync"] = self._clock()
        if endpoint and not self.cfg.endpoint:
            self._state["endpoint"] = endpoint
        write_state(self.cfg, self._state)
        self._since_sync = 0
        if result == "downloaded":
            self._reset_session()  # the cards we held are gone: the place in the queue is lost
        return result

    def _try_sync(self) -> str:
        """Sync; return "" on success or a sentence saying it did not (the review carries on)."""
        if self._clock() < self._retry_at:
            return ""
        try:
            return "I refreshed my copy from AnkiWeb." if self._sync() == "downloaded" else ""
        except syncer.SyncRefused as exc:
            self._retry_at = self._clock() + SYNC_RETRY_S
            return f"{exc} I'll carry on with what's on the Pi."

    @_serial
    def sync_now(self) -> dict:
        """Sync immediately (the login script's first sync). Download-only for full syncs, like every sync."""
        try:
            result = self._sync()
        except syncer.SyncRefused as exc:
            return {"ok": False, "say": str(exc)}
        self._publish(self._deck_rows())
        return {"ok": True, "result": result, "say": "Synced."}

    @_serial
    def sync_flashcards(self) -> dict:
        """The voice tool: "sync my flashcards". Syncs now in this process (it owns the collection), even in the middle
        of a review (the owner asked, and ``grade`` already syncs between cards), unless a sync was attempted a moment
        ago. Says the result in one short sentence with the study deck's due count."""
        was_active = self.active
        recent = self._recent_attempt()
        if recent:
            self._answer_pending()
            if recent != "ok":
                return {"ok": False, "say": "I tried a moment ago and it didn't work. Give it half a minute and ask again."}
            return {"ok": True, "result": "recent", "say": f"Already synced a moment ago. {self._due_line(self._deck_rows())}"}
        try:
            result = self._sync("voice")
        except syncer.SyncRefused as exc:
            return {"ok": False, "say": str(exc)}
        rows = self._deck_rows()
        self._publish(rows)
        lead = "Synced."
        if result == "downloaded":
            lead = "Synced. I refreshed my copy from AnkiWeb" + (", so say start to carry on the review." if was_active else ".")
        return {"ok": True, "result": result, "say": f"{lead} {self._due_line(rows)}"}

    def _answer_pending(self) -> None:
        """A request from the dashboard or robot is covered by the sync that just happened: mark it answered."""
        if self._study is not None:
            try:
                self._study.serve_sync()
            except Exception as exc:  # noqa: BLE001
                log.warning("sync status not written (%s)", type(exc).__name__)

    def _due_line(self, all_rows: list[dict]) -> str:
        """"N due in <study deck>." or, with none picked, the total over the top-level decks (a parent's count already
        includes its children, so nested rows are not added again)."""
        rows = [r for r in all_rows if r["name"] != "Default" or r["due"]]
        picked = self._selected_row(rows)
        if picked:
            return f"{picked['due']} due in {picked['name'].replace('::', ' then ')}."
        total = sum(r["due"] for r in rows if "::" not in r["name"])
        return f"{_n(total)} due." if total else "Nothing is due."

    def serve_sync_request(self) -> bool:
        """Answer a sync requested through the state file (the dashboard's or the robot's Sync button). Called from the
        refresher's poll; it never waits: a tool call in progress or the collection open in another program means "not
        now". Returns True while a request is still unanswered, so the poll keeps asking."""
        if self._study is None or not self.cfg.enabled:
            return False
        if not self._mutex.acquire(blocking=False):
            return True   # a tool call is running: ask again at the next poll
        try:
            view = self._study.status()
            if view["sync_state"] == "idle":
                return False
            if self._recent_attempt():
                self._answer_pending()       # covered by the sync a moment ago (also coalesces a double tap)
                return False
            if self.active:
                self._study.hold_sync()      # the review's own next sync (or its end) answers it
                return True
            by, started = view["sync_requested_by"], self._clock()
            try:
                self._sync(by)
                self._publish(self._deck_rows())
            except syncer.SyncRefused:
                pass                         # recorded by _sync: the phone and the robot show why
            except Busy:
                self._note_attempt(started, "busy", by)
            return False
        finally:
            if not self.active:
                self._close()   # the owner's own Anki app can have the collection between syncs
                self._touch()
            self._mutex.release()

    # -- decks -------------------------------------------------------------------------------
    def _deck_rows(self) -> list[dict]:
        col, rows = self._open(), []

        def walk(node: Any, prefix: str) -> None:
            for child in node.children:
                name = f"{prefix}{child.name}"
                due = child.new_count + child.learn_count + child.review_count
                rows.append({"id": child.deck_id, "name": name, "due": due, "new": child.new_count,
                             "learning": child.learn_count, "review": child.review_count})
                walk(child, name + "::")

        walk(col.sched.deck_due_tree(), "")
        return rows

    # -- the deck picker -----------------------------------------------------------------------
    def _publish(self, rows: list[dict]) -> None:
        """Write the deck snapshot for the dashboard and the robot. Best effort: a review never fails over it."""
        if self._study is None:
            return
        try:
            self._study.update_decks([r for r in rows if r["name"] != "Default" or r["due"]])
        except Exception as exc:  # noqa: BLE001 - the state file is a convenience, not the review
            log.warning("deck snapshot not written (%s)", type(exc).__name__)

    def _selected_row(self, rows: list[dict]) -> dict | None:
        """The row of the deck the owner picked on the dashboard or robot, if it is still in the collection."""
        if self._study is None:
            return None
        name = self._study.status()["selected_deck"]
        return next((r for r in rows if r["name"] == name), None) if name else None

    @_serial
    def decks(self) -> dict:
        note = "" if self._last_sync else self._try_sync()
        all_rows = self._deck_rows()
        self._publish(all_rows)
        rows = [r for r in all_rows if r["name"] != "Default" or r["due"]]
        picked = self._selected_row(rows)
        due = [r for r in rows if r["due"]]
        if not due:
            say = "Nothing is due in any deck." if rows else "There are no decks yet."
        else:
            shown = [f"{r['name'].replace('::', ' then ')} has {r['due']}" for r in due[:MAX_DECKS_SPOKEN]]
            more = len(due) - len(shown)
            say = "; ".join(shown) + (f"; and {_n(more, 'more deck')} with cards due" if more > 0 else "") + "."
        if picked:
            say += f" Your study deck is {picked['name'].replace('::', ' then ')}."
        return {"ok": True, "say": f"{note} {say}".strip(), "decks": rows, "selected": picked["name"] if picked else None}

    # -- the review --------------------------------------------------------------------------
    def _queue(self) -> Any:
        return self._open().sched.get_queued_cards(fetch_limit=1)

    def _left(self, queued: Any) -> int:
        return queued.new_count + queued.learning_count + queued.review_count

    def _next_card(self) -> tuple[Any, int]:
        """Load the next due card (``None`` when finished) and the count still due."""
        col, queued = self._open(), self._queue()
        self._card, self._text, self._checked, self._attempt = None, None, False, {}
        if queued.cards:
            self._card = col.get_card(queued.cards[0].card.id)
            self._card.start_timer()
            self._text = render_card(self._card)
        return self._card, self._left(queued)

    def _present(self, lead: str = "") -> dict:
        card, left = self._next_card()
        if card is None:
            return {"ok": True, "done": True, "left": left, "say": f"{lead} {self._finished_line()}".strip()}
        text = self._text
        say = f"{lead} {text.front}".strip()
        return {"ok": True, "done": False, "left": left, "say": say, "type_in": text.type_in,
                "cloze": bool(text.cloze)}

    def _finished_line(self) -> str:
        skipped = f" {_n(self._skipped)} skipped until tomorrow." if self._skipped else ""
        return f"That's everything due in {self._deck_name}.{skipped}"

    def _tally(self) -> tuple[int, int, int]:
        missed = sum(e == 1 for _, e in self._results)
        return len(self._results), len(self._results) - missed, missed

    @_serial
    def start(self, deck: str | None = None) -> dict:
        if not self.cfg.enabled:
            return {"ok": False, "say": "Anki is not set up yet. The owner needs to run the Anki login script."}
        if self.active and not deck:
            return self._present("Carrying on.")
        stale = self._clock() - self._last_sync > SYNC_STALE_S
        note = self._try_sync() if stale else ""
        rows = self._deck_rows()
        self._publish(rows)
        chosen = None
        if deck:
            chosen, problem = find_deck(deck, rows)
            if chosen is None:
                return {"ok": False, "say": f"{note} {problem}".strip()}
        else:  # no deck named: the one the owner picked (dashboard or robot), else whichever has the most due
            chosen = self._selected_row(rows)
            deck = chosen["name"] if chosen else None
            chosen = chosen or max(rows, key=lambda r: r["due"], default=None)
        if chosen is None or not chosen["due"]:
            where = f"in {chosen['name'].replace('::', ' then ')}" if deck and chosen else "in any deck"
            return {"ok": True, "done": True, "say": f"{note} Nothing is due {where}.".strip()}
        self._open().decks.select(chosen["id"])
        keep = self._results if self.active else []
        self._reset_session()
        self._results, self.active = keep, True
        self._deck_id, self._deck_name = chosen["id"], chosen["name"]
        self._since_sync = 0
        out = self._present(f"{note} {_n(chosen['due'])} due in {chosen['name'].replace('::', ' then ')}.".strip())
        return out

    @_serial
    def check(self, user_answer: str = "") -> dict:
        if self._card is None:
            return {"ok": False, "say": "There's no card showing. Say start to begin a review."}
        text = self._text
        facts = compare(str(user_answer or ""), text.answers)
        self._checked, self._attempt = True, {"hint": facts["hint"], "similarity": facts["similarity"]}
        return {"ok": True, "say": text.back, "compare": facts, "cloze": list(text.cloze),
                "type_in": text.type_in}

    def _record(self, card_id: int, ease: str, via: str, attempt: dict | None = None) -> None:
        """Append one grade decision to the session log: ids and numbers only, never card text."""
        entry = {"ts": round(self._clock()), "card": card_id, "ease": ease, "via": via,
                 **(self._attempt if attempt is None else attempt)}
        try:
            fd = os.open(self.cfg.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        except OSError as exc:  # logging must never break a review
            log.warning("session log not written (%s)", type(exc).__name__)

    def shutdown(self) -> None:
        """Release the collection now (server exit, tests); unsynced reviews stay local for the next sync."""
        with self._mutex:
            if self._reaper:
                self._reaper.cancel()
            self._close()

    def _due_for_sync(self) -> bool:
        return self._since_sync >= SYNC_EVERY_CARDS or self._clock() - self._last_sync >= SYNC_EVERY_S

    @_serial
    def grade(self, ease: str) -> dict:
        name = str(ease).strip().lower()
        level = EASES.get(name)
        if level is None:
            return {"ok": False, "say": "The grade must be again, hard, good or easy."}
        if self._card is None:
            return {"ok": False, "say": "There's no card to grade. Say start to begin a review."}
        if not self._checked:
            return {"ok": False, "say": "Check the answer first, so the user hears the right answer."}
        note = ""
        if self._due_for_sync():
            note = self._try_sync()
            if not self.active:  # a full download replaced the collection under us
                return {"ok": False, "say": f"{note} I lost my place, so that grade was not recorded. Say start to carry on."}
        card = self._card
        col = self._open()
        col.sched.answerCard(card, level)
        self._answer_step = col.undo_status().last_step
        self._record(card.id, name, "grade")
        self._results.append((card.id, level))
        self._last_graded, self._last_attempt = (card.id, level), self._attempt
        self._since_sync += 1
        return self._present(f"{note} Marked {name}.".strip())

    @_serial
    def regrade_last(self, ease: str) -> dict:
        name = str(ease).strip().lower()
        level = EASES.get(name)
        if level is None:
            return {"ok": False, "say": "The grade must be again, hard, good or easy."}
        status = self._col.undo_status() if self._col is not None else None
        if self._last_graded is None or not status or not status.undo or status.last_step != self._answer_step:
            return {"ok": False, "say": "I can't change that one any more."}  # a sync, a skip or an undo came since
        card_id, _ = self._last_graded
        self._col.undo()
        card = self._col.get_card(card_id)
        card.start_timer()
        self._col.sched.answerCard(card, level)
        self._answer_step = self._col.undo_status().last_step
        self._results[-1] = (card_id, level)
        self._last_graded = (card_id, level)
        self._record(card_id, name, "regrade", self._last_attempt)
        return {"ok": True, "say": f"Changed to {name}."}

    @_serial
    def skip(self) -> dict:
        if self._card is None:
            return {"ok": False, "say": "There's no card showing."}
        self._open().sched.bury_cards([self._card.id])  # Anki's own "skip": hidden until tomorrow, on every device
        self._skipped += 1
        return self._present("Skipping that one until tomorrow.")

    @_serial
    def status(self) -> dict:
        if not self.active:
            age = self._last_sync
            when = "never" if not age else f"{max(1, round((self._clock() - age) / 60))} minutes ago"
            return {"ok": True, "active": False, "say": f"No review is running. Last sync: {when}."}
        reviewed, right, missed = self._tally()
        left = self._left(self._queue())
        return {"ok": True, "active": True, "reviewed": reviewed, "right": right, "missed": missed, "left": left,
                "say": f"Reviewing {self._deck_name}: {reviewed} done, {right} right, {missed} missed, {left} left."}

    @_serial
    def stop(self) -> dict:
        if self._col is None:
            return {"ok": True, "say": "No review is running."}
        reviewed, right, missed = self._tally()
        left = self._left(self._queue()) if self.active else 0
        note = self._try_sync() if (reviewed or self._since_sync) else ""
        self._publish(self._deck_rows())  # the counts changed with this review
        say = (f"Reviewed {reviewed}: {right} right, {missed} missed. {left} left in {self._deck_name}."
               if reviewed else "No cards were reviewed.")
        self._close()
        self._reset_session()
        return {"ok": True, "reviewed": reviewed, "right": right, "missed": missed, "left": left,
                "say": f"{say} {note}".strip()}

    @_serial
    def select_deck(self, name: str) -> dict:
        """The owner said which deck to study: remember it for ``start`` with no deck (also shown on the dashboard
        and the robot). Matched like a spoken deck name; an unclear name asks which one."""
        if self._study is None:
            return {"ok": False, "say": "The deck picker isn't set up on this Pi."}
        rows = self._deck_rows()
        self._publish(rows)
        chosen, problem = find_deck(name, rows)
        if chosen is None:
            return {"ok": False, "say": problem or "Which deck did you mean?"}
        try:
            self._study.select(chosen["name"], "voice")
        except Exception as exc:  # noqa: BLE001 - the refusal carries a speakable sentence
            return {"ok": False, "say": getattr(exc, "say", "I couldn't save that choice.")}
        spoken = chosen["name"].replace("::", " then ")
        return {"ok": True, "deck": chosen["name"], "due": chosen["due"],
                "say": f"Okay, {spoken} is your study deck, with {_n(chosen['due'])} due."}

    def refresh_snapshot(self) -> bool:
        """Periodic housekeeping (every 30 minutes, from ``tools``): sync, write the deck snapshot, close the
        collection. Returns True when a snapshot was written. It never waits: a tool call in progress, a review
        running, or the collection open in another program (the flock) all mean "not now", and nothing is touched."""
        if self._study is None or not self.cfg.enabled or not self._mutex.acquire(blocking=False):
            return False
        try:
            if self.active:
                return False  # start and stop of that review keep the snapshot fresh
            if self._since_sync or self._clock() - self._last_sync > SYNC_STALE_S:
                self._try_sync()
            self._publish(self._deck_rows())
            return True
        except Busy:
            log.info("snapshot refresh skipped: the collection is in use")
            return False
        finally:
            if not self.active:
                self._close()   # the owner's own Anki app (or the login script) can have it between refreshes
                self._touch()   # no collection open: cancels the idle reaper
            self._mutex.release()
