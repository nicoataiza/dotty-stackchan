"""Live captions: show on the robot's screen what the Pi is hearing while the user is still talking.

SenseVoice is an offline (whole-utterance) model, so this re-decodes everything heard so far at most
once per ``interval`` while the VAD says the user is speaking, and sends the text as an ordinary ``stt``
frame ending in " ...". The firmware already shows every ``stt`` frame in the subtitle bar (each one
replaces the last), so no flash is needed. When the user stops, the normal final transcript replaces
the last caption.

Why: when she "can't hear" it was impossible to tell a mic that picks nothing up from audio lost on the
WiFi. Words appearing as you speak means the audio is reaching the Pi; nothing appearing while you talk
means it is not (or the VAD hears no speech).

Rules: at most one caption decode per connection at a time; none while she is speaking (a barge-in must
not overwrite her reply's subtitle); a caption that finishes after the utterance ended is dropped, so it
can never land after the final transcript. Pure module (no xiaozhi imports) so it is unit-tested alone.
AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
from typing import Any, Callable, Optional

DEFAULT_INTERVAL_S = 0.7
MIN_INTERVAL_S = 0.3
MAX_INTERVAL_S = 5.0
MIN_FRAMES = 8          # ~0.5 s of 60 ms frames before the first caption: a cough is not worth a decode
MAX_CHARS = 90          # the subtitle bar is small: keep the newest words
SUFFIX = " ..."
_OFF_WORDS = {"false", "off", "no", "0", "disabled"}


def parse_config(raw: Any, log: Callable[[str], None] = lambda _m: None) -> Optional[float]:
    """The caption interval in seconds, or None when captions are off. Absent means on (default 0.7 s).
    Accepts ``false``/``"off"``, ``true``, or ``{enabled: .., interval_ms: ..}``."""
    if raw is None or raw is True:
        return DEFAULT_INTERVAL_S
    if raw is False or (isinstance(raw, str) and raw.strip().lower() in _OFF_WORDS):
        return None
    if not isinstance(raw, dict):
        log(f"live_captions: value {raw!r} not understood; using the default")
        return DEFAULT_INTERVAL_S
    enabled = raw.get("enabled", True)
    if enabled is False or (isinstance(enabled, str) and enabled.strip().lower() in _OFF_WORDS):
        return None
    ms = raw.get("interval_ms")
    if ms is None:
        return DEFAULT_INTERVAL_S
    try:
        if isinstance(ms, bool):
            raise ValueError
        seconds = float(ms) / 1000.0
        if not math.isfinite(seconds):
            raise ValueError
    except (TypeError, ValueError):
        log(f"live_captions: interval_ms {ms!r} not understood; using {DEFAULT_INTERVAL_S * 1000:.0f}")
        return DEFAULT_INTERVAL_S
    return min(max(seconds, MIN_INTERVAL_S), MAX_INTERVAL_S)


def caption_text(text: str) -> str:
    """The text as shown: whitespace collapsed, only the newest MAX_CHARS kept, " ..." appended."""
    flat = " ".join((text or "").split())
    if len(flat) > MAX_CHARS:
        tail = flat[-MAX_CHARS:]
        cut = tail.find(" ")
        flat = "..." + (tail[cut + 1:] if 0 <= cut < 20 else tail)
    return flat + SUFFIX


class _State:
    __slots__ = ("busy", "last", "first", "text")

    def __init__(self) -> None:
        self.busy = False
        self.last = float("-inf")
        self.first: Any = None
        self.text = ""


class LiveCaptions:
    def __init__(self, *, interval_s: float, decode: Callable[[list], str],
                 log: Callable[[str], None] = lambda _m: None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._interval, self._decode, self._log, self._clock = interval_s, decode, log, clock
        self._tasks: set = set()

    @staticmethod
    def _speaking_user(conn: Any) -> bool:
        return bool(getattr(conn, "client_have_voice", False)) and not getattr(conn, "client_is_speaking", False)

    def on_audio(self, conn: Any) -> None:
        """Call after each mic frame was handed to the ASR (inside the event loop). Never blocks."""
        if not self._speaking_user(conn):
            return
        frames = getattr(conn, "asr_audio", None)
        if not frames or len(frames) < MIN_FRAMES:
            return
        state = getattr(conn, "_dotty_live_caption", None)
        if state is None:
            state = _State()
            conn._dotty_live_caption = state
        first = frames[0]
        if state.first is not first:          # a new utterance: its buffer starts with a different frame
            state.first, state.text, state.last = first, "", float("-inf")
        now = self._clock()
        if state.busy or now - state.last < self._interval:
            return
        state.busy, state.last = True, now
        task = asyncio.get_running_loop().create_task(self._caption(conn, state, first, list(frames)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _caption(self, conn: Any, state: _State, first: Any, snapshot: list) -> None:
        try:
            text = " ".join((await asyncio.to_thread(self._decode, snapshot) or "").split())
            if not text or text == state.text:
                return
            frames = getattr(conn, "asr_audio", None)
            if not (self._speaking_user(conn) and frames and frames[0] is first):
                return                        # the utterance ended: the final transcript owns the screen
            state.text = text
            await conn.websocket.send(json.dumps(
                {"type": "stt", "text": caption_text(text), "session_id": getattr(conn, "session_id", "")}))
        except Exception as exc:  # noqa: BLE001 - a caption must never break a voice turn
            self._log(f"live caption failed: {type(exc).__name__}: {exc}")
        finally:
            state.busy = False


FRAME_S = 0.06          # the robot sends one 60 ms Opus frame at a time
METER_WINDOW_S = 10.0


class MicMeter:
    """Every METER_WINDOW_S of listening, one line on how the robot's mic audio is arriving:
    "mic 10.0s: 121/167 frames, 34 speech, longest gap 1.84s, in speech: yes".

    The robot sends no mic audio while she is speaking, so a sampler watches ``client_is_speaking`` every
    SAMPLE_S: her speaking time is left out of the expected count, and a gap she spoke during is not a gap.
    Few frames or long gaps = the audio is stalling on the way (WiFi). Full frame count but the VAD
    "in speech" the whole time = background noise keeps the utterance from ever ending. Full count,
    no speech = she is sending silence (mic or distance). Per-connection state lives on the connection.
    """

    SAMPLE_S = 0.1

    def __init__(self, *, log: Callable[[str], None], clock: Callable[[], float] = time.monotonic,
                 window_s: float = METER_WINDOW_S) -> None:
        self._log, self._clock, self._window = log, clock, window_s
        self._tasks: set = set()

    def _new_state(self, now: float) -> dict:
        return {"start": now, "last": now, "frames": 0, "speech": 0, "gap": 0.0,
                "spoke_s": 0.0, "spoke": False}

    def note_speaking(self, conn: Any, seconds: float) -> None:
        """She spoke for ``seconds`` (the sampler, or a test): no mic audio is expected meanwhile."""
        st = getattr(conn, "_dotty_mic_meter", None)
        if st is not None:
            st["spoke_s"] += seconds
            st["spoke"] = True

    def _start_sampler(self, conn: Any) -> None:
        if getattr(conn, "_dotty_mic_sampler", None) is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return                              # no loop (unit tests): speaking time is not tracked

        async def sample() -> None:
            while not getattr(conn, "is_exiting", False):
                await asyncio.sleep(self.SAMPLE_S)
                if getattr(conn, "client_is_speaking", False):
                    self.note_speaking(conn, self.SAMPLE_S)

        task = loop.create_task(sample())
        conn._dotty_mic_sampler = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def on_frame(self, conn: Any, have_voice: bool) -> None:
        now = self._clock()
        self._start_sampler(conn)
        st = getattr(conn, "_dotty_mic_meter", None)
        if st is None or now - st["last"] > 3 * self._window:   # first frame, or a new listening session
            st = self._new_state(now)
            conn._dotty_mic_meter = st
        if not st["spoke"]:                     # a gap she spoke through is not a stall
            st["gap"] = max(st["gap"], now - st["last"])
        st["spoke"] = False
        st["last"] = now
        st["frames"] += 1
        st["speech"] += 1 if have_voice else 0
        span = now - st["start"]
        if span < self._window:
            return
        listening = max(span - st["spoke_s"], 0.0)
        expect = int(round(listening / FRAME_S))
        in_speech = "yes" if getattr(conn, "client_have_voice", False) else "no"
        spoke = f", she spoke {st['spoke_s']:.1f}s" if st["spoke_s"] >= self.SAMPLE_S else ""
        self._log(f"mic {span:.1f}s: {st['frames']}/{expect} frames, {st['speech']} speech, "
                  f"longest gap {st['gap']:.2f}s, in speech: {in_speech}{spoke}")
        st.update(self._new_state(now))
