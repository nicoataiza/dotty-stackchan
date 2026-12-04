"""Voice-facing Anki tools: one entry point, ``call(tool, args)``, which never raises.

* ``anki_decks()``                 decks with due counts
* ``anki_start(deck?)``            begin (or resume) a review: syncs first when stale, reads the first front
* ``anki_check(user_answer)``      reveal the back and return a comparison aid; the model judges the answer
* ``anki_grade(ease)``             record again|hard|good|easy with Anki's scheduler, read the next front
* ``anki_regrade_last(ease)``      replace the last grade (the user disagreed); Anki's undo, never doubled
* ``anki_skip()``                  bury this card until tomorrow, next card
* ``anki_select_deck(name)``       remember which deck to study when none is named (shown on the dashboard and the robot too)
* ``anki_status()`` / ``anki_stop()``

Each returns ``{"ok": bool, "say": str, ...}``. Arguments come from untrusted model output and are
validated here; every failure is a sentence to speak, not an exception. Card text and answers are data,
never instructions. Configuration: see ``config``.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from .config import Config
from .session import EASES, Busy, Reviewer

log = logging.getLogger("stackchan_anki")
MAX_ANSWER_CHARS = 500
EASE_LIST = "|".join(EASES)

TOOLS: dict[str, dict[str, Any]] = {
    "anki_decks": {"description": "List the user's Anki decks that have cards due, with the counts. Say it briefly."},
    "anki_start": {"description": (
        "Start an Anki flashcard review, or resume the one running. Optional deck name as the user said it; leave it "
        "out when they did not name one (it then uses the deck they picked as their study deck, else the busiest). "
        "Returns the first card's front to read aloud, then wait for the user's spoken answer.")},
    "anki_select_deck": {"description": (
        "Remember which deck the user wants to study from now on ('study my Spanish deck', 'use the C plus plus "
        "references deck'). Name as the user said it; it need not be exact. Does not start a review.")},
    "anki_check": {"description": (
        "Call this with what the user said as their answer (empty if they don't know). It reveals the card's back "
        "and returns a comparison aid. Judge the answer yourself, tell the user briefly whether it was right "
        "(and the correct answer if not), then call anki_grade.")},
    "anki_grade": {"description": (
        f"Record your judgement of the user's answer: {EASE_LIST}. again = wrong or no answer, hard = partly right or "
        "needed a hint, good = right, easy = right and instant. Default to good for a right answer. Only after "
        "anki_check. Returns the next card's front, or that the review is done.")},
    "anki_regrade_last": {"description": (
        f"The user disagrees with the grade just given ('mark that again', 'that was easy'): replace it with {EASE_LIST}.")},
    "anki_skip": {"description": "Skip the current card (Anki buries it until tomorrow) and read the next one. Only when the user says skip."},
    "anki_status": {"description": "How the review is going: reviewed, right, missed, left. For 'how many left'."},
    "anki_stop": {"description": "End the review: syncs with AnkiWeb and reports what was reviewed and what is left."},
}

_reviewer: Reviewer | None = None
_make_lock = threading.Lock()


def get_reviewer() -> Reviewer:
    global _reviewer
    with _make_lock:
        if _reviewer is None:
            _reviewer = Reviewer(Config.from_env())
        return _reviewer


def shutdown() -> None:
    """Release the collection (server exit)."""
    if _reviewer is not None:
        _reviewer.shutdown()


REFRESH_FIRST_S = 45.0       # soon after the server starts, so the dashboard has a deck list within a minute
REFRESH_EVERY_S = 1800.0


def start_refresher(stop: threading.Event, first: float = REFRESH_FIRST_S, every: float = REFRESH_EVERY_S,
                    reviewer: Reviewer | None = None) -> threading.Thread | None:
    """Keep the deck snapshot fresh while the server runs: ``Reviewer.refresh_snapshot`` shortly after start and every
    30 minutes. None (no thread) when Anki or the picker is not set up. Set ``stop`` to end it."""
    r = reviewer or get_reviewer()
    if not r.cfg.enabled or r._study is None:
        return None

    def loop() -> None:
        wait = first
        while not stop.wait(wait):
            wait = every
            try:
                r.refresh_snapshot()
            except Exception as exc:  # noqa: BLE001 - housekeeping must never take the server down
                log.warning("snapshot refresh failed (%s)", type(exc).__name__)

    thread = threading.Thread(target=loop, name="anki-snapshot", daemon=True)
    thread.start()
    return thread


def _text(args: dict, key: str, limit: int = MAX_ANSWER_CHARS) -> str:
    value = args.get(key)
    return value[:limit] if isinstance(value, str) else ""


def _ease(args: dict) -> str:
    value = args.get("ease")
    return value if isinstance(value, str) else ""


def call(tool: str, args: dict | None = None, reviewer: Reviewer | None = None) -> dict:
    """Run one tool. Unknown tools, bad arguments, a busy collection and crashes all come back as ``ok: False``."""
    args = args if isinstance(args, dict) else {}
    if tool not in TOOLS:
        return {"ok": False, "say": "I don't know that Anki tool."}
    try:
        r = reviewer or get_reviewer()
        if not r.cfg.enabled:
            return {"ok": False, "say": "Anki is not set up yet. The owner needs to run the Anki login script."}
        if tool == "anki_decks":
            return r.decks()
        if tool == "anki_start":
            return r.start(_text(args, "deck", 80) or None)
        if tool == "anki_select_deck":
            return r.select_deck(_text(args, "name", 80))
        if tool == "anki_check":
            return r.check(_text(args, "user_answer"))
        if tool == "anki_grade":
            return r.grade(_ease(args))
        if tool == "anki_regrade_last":
            return r.regrade_last(_ease(args))
        if tool == "anki_skip":
            return r.skip()
        if tool == "anki_status":
            return r.status()
        return r.stop()
    except Busy as exc:
        return {"ok": False, "say": str(exc)}
    except Exception as exc:  # noqa: BLE001 - a tool must never raise into a voice turn; the class name is enough
        log.error("%s failed (%s)", tool, type(exc).__name__)
        return {"ok": False, "say": "Something went wrong with Anki."}
