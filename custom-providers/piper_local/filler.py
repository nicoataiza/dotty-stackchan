"""Thinking filler: a pre-rendered "Hmm..." the robot says when the reply is slow to start.

Voice turns on the Pi spend ~1.5-2 s in the LLM before the first reply chunk, then ~0.45 s in Piper.
``ThinkingFiller`` closes that silence: ``arm()`` starts a one-shot timer when the user's words are
handed to the LLM; if no reply text has reached the TTS by ``delay_s`` it queues one short clip that
was rendered ahead of time, so it plays at once. A fast reply never hears it.

Contract (runtime interface is just ``arm()`` and ``cancel()``):

* One shot per ``arm()``: a fired, cancelled or superseded timer never fires again.
* ``cancel()`` and the timer's firing share a lock, and the timer queues the whole clip while holding
  it, so a reply that starts at the same moment is always ordered after a complete filler, never
  interleaved with half of one.
* If the turn was aborted (barge-in), or that cannot be determined, the filler stays silent.
* Nothing here raises into a voice turn; every failure is logged and the turn goes on without a filler.

This module is pure (no xiaozhi, Piper or numpy imports) so it can be tested outside the image;
``piper_local.py`` supplies the rendering and the queueing. AI-drafted (Claude Sonnet 5.5); human
review pending.
"""
from __future__ import annotations

import math
import random
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

DEFAULT_PHRASES = ("Hmm, let me think...",)   # one longer phrase: a short "Hmm..." could be cut off
DEFAULT_DELAY_MS = 600.0
MAX_DELAY_MS = 5000.0
MAX_PHRASES = 16
MAX_PHRASE_CHARS = 60
# Longest a fired filler mutes barge-in while the reply is awaited (slowest reply seen: ~10 s). After it the
# mic counts again, so a hung brain never leaves the user unable to speak.
HOLD_MAX_S = 15.0
_FALSE_WORDS = frozenset({"false", "0", "no", "off"})
_TRUE_WORDS = frozenset({"true", "1", "yes", "on"})


def _quiet(_message: str) -> None:
    return None


@dataclass(frozen=True)
class FillerConfig:
    enabled: bool
    delay_s: float
    phrases: tuple[str, ...]


def _parse_enabled(value: Any, log: Callable[[str], None]) -> bool:
    if isinstance(value, bool):
        return value
    word = str(value).strip().lower()
    if word in _FALSE_WORDS:
        return False
    if word not in _TRUE_WORDS:
        log(f"filler: enabled={value!r} not understood; filler stays on")
    return True


def _parse_delay_ms(value: Any, log: Callable[[str], None]) -> float:
    try:
        if isinstance(value, bool):
            raise ValueError
        ms = float(value)
        if not math.isfinite(ms):
            raise ValueError
    except (TypeError, ValueError):
        log(f"filler: delay_ms={value!r} not understood; using {DEFAULT_DELAY_MS:.0f}")
        return DEFAULT_DELAY_MS
    return min(max(ms, 0.0), MAX_DELAY_MS)


def _clean_phrases(value: Any, log: Callable[[str], None]) -> tuple[str, ...]:
    """ASCII-only (nothing emoji is ever spoken), one line, short, unique; defaults if none survive."""
    items = value if isinstance(value, (list, tuple)) else []
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        phrase = " ".join(re.sub(r"[^\x20-\x7e]", "", item).split())
        if phrase and len(phrase) <= MAX_PHRASE_CHARS and phrase not in out:
            out.append(phrase)
    if not out:
        if value is not None:
            log("filler: no usable phrases configured; using the defaults")
        return DEFAULT_PHRASES
    return tuple(out[:MAX_PHRASES])


def parse_config(raw: Any, log: Callable[[str], None] = _quiet) -> FillerConfig:
    """``TTS.<name>.filler`` -> a validated config. Absent or malformed values fall back to defaults
    (``filler: false`` turns it off); this never raises, because it runs in TTS init."""
    if isinstance(raw, bool):
        raw = {"enabled": raw}
    if not isinstance(raw, dict):
        raw = {}
    return FillerConfig(
        enabled=_parse_enabled(raw.get("enabled", True), log),
        delay_s=_parse_delay_ms(raw.get("delay_ms", DEFAULT_DELAY_MS), log) / 1000.0,
        phrases=_clean_phrases(raw.get("phrases"), log),
    )


class FillerClips:
    """The rendered phrases, shared by every connection and rendered once, off the calling thread.

    ``render(phrase)`` returns the opus packets (it may be slow: Piper synthesis). A phrase that fails
    to render is skipped; until at least one is ready ``pick()`` returns None.
    """

    def __init__(self, phrases: Sequence[str], render: Callable[[str], Sequence[bytes]],
                 log: Callable[[str], None] = _quiet) -> None:
        self._phrases, self._render, self._log = tuple(phrases), render, log
        self._clips: list = []
        self._lock = threading.Lock()
        self._started = False

    def start(self) -> None:
        """Begin rendering in a daemon thread; calling it again does nothing."""
        with self._lock:
            if self._started:
                return
            self._started = True
        threading.Thread(target=self._render_all, name="piper-filler-render", daemon=True).start()

    def _render_all(self) -> None:
        for phrase in self._phrases:
            try:
                packets = [bytes(p) for p in self._render(phrase)]
            except Exception as exc:  # noqa: BLE001 - a clip that will not render must not take TTS down
                self._log(f"filler: could not render {phrase!r}: {type(exc).__name__}: {exc}")
                continue
            if packets:
                self._clips.append((phrase, packets))
        self._log(f"filler: {len(self._clips)}/{len(self._phrases)} phrases rendered")

    def pick(self, choose: Callable[[list], Any] = random.choice):
        """One ready ``(phrase, packets)`` or None."""
        ready = list(self._clips)
        return choose(ready) if ready else None


_SHARED: dict = {}
_SHARED_LOCK = threading.Lock()


def shared_clips(key: Any, phrases: Sequence[str], render: Callable[[str], Sequence[bytes]],
                 log: Callable[[str], None] = _quiet) -> FillerClips:
    """The process-wide ``FillerClips`` for ``key`` (voice, rate, phrases), started on first request."""
    with _SHARED_LOCK:
        clips = _SHARED.get(key)
        if clips is None:
            clips = _SHARED[key] = FillerClips(phrases, render, log)
    clips.start()
    return clips


class ThinkingFiller:
    def __init__(self, *, delay_s: float, clips: FillerClips, emit: Callable[[str, list], None],
                 is_aborted: Callable[[], bool], log: Callable[[str], None] = _quiet,
                 timer_factory: Callable[..., Any] = threading.Timer,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._delay_s, self._clips, self._emit = delay_s, clips, emit
        self._is_aborted, self._log, self._timer_factory = is_aborted, log, timer_factory
        self._clock = clock
        self._lock = threading.Lock()
        self._gen = 0          # bumped by every arm, cancel and firing: a timer fires only for its own gen
        self._timer: Any = None
        self._hold_until = 0.0  # while clock() < this, a filler is out and the reply is not: see holding()

    def holding(self) -> bool:
        """True from the moment a filler is queued until the reply's text (or the end of the turn) arrives,
        for at most HOLD_MAX_S. While it holds, the server treats the robot as speaking, so any sound on her
        mic would count as a barge-in and abort the turn, discarding the real reply (seen 2026-12-08:
        "What do you see" -> "One sec..." -> VAD abort -> the photo answer was dropped). The audio handler
        ignores mic audio while this is true. Lock-free read: one float, written under the lock."""
        return self._clock() < self._hold_until

    def arm(self) -> None:
        """Start this turn's one-shot timer (replacing any pending one)."""
        with self._lock:
            self._drop_timer()
            self._timer = self._timer_factory(self._delay_s, self._fire, args=(self._gen,))
            self._timer.daemon = True
            self._timer.start()

    def cancel(self) -> None:
        """The reply (or the end of the turn) is here: no filler from now on. Idempotent; waits for a
        filler that is mid-queue so the reply lands after it."""
        with self._lock:
            self._drop_timer()

    def _drop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._gen += 1
        self._hold_until = 0.0

    def _fire(self, gen: int) -> None:
        with self._lock:
            if gen != self._gen:
                return                       # cancelled or superseded while the timer thread woke up
            self._timer = None
            self._gen += 1                   # spent: this arm can never fire again
            try:
                aborted = bool(self._is_aborted())
            except Exception:  # noqa: BLE001 - cannot tell whether the user barged in: stay quiet
                aborted = True
            if aborted:
                self._log("filler: turn aborted before the filler was due; skipped")
                return
            clip = self._clips.pick()
            if clip is None:
                self._log("filler: no clip rendered yet; skipped")
                return
            try:
                self._emit(*clip)
            except Exception as exc:  # noqa: BLE001 - a filler must never break a voice turn
                self._log(f"filler: queueing {clip[0]!r} failed: {type(exc).__name__}: {exc}")
                return
            self._hold_until = self._clock() + HOLD_MAX_S
            self._log(f"filler: played {clip[0]!r}")
