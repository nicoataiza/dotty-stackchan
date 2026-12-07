"""HermesVoiceLLM: xiaozhi LLM provider that makes Hermes the robot's brain.

One turn:

1. strip xiaozhi's ``[ROOM_VIEW]`` marker and run Dotty's deterministic router
   (``voice_intents.match_voice_intent``);
2. an explicit tool phrasing ("remember that...", "play the song called...") calls
   ``stackchan_voice.tools.call`` directly and speaks the tool's ``say``;
3. everything else streams from the Hermes API server (one Hermes conversation per xiaozhi
   connection, continued across a reconnect: see ``_Conversations``) and Hermes decides about tools itself.

Every spoken chunk, from every path, goes through ``textUtils.guard_tts_stream``: exactly one
leading face emoji, and the fail-closed blocked-words filter when Kid Mode is on. A newer
utterance in the same session supersedes an older one. Hermes is reached over HTTP only.

Hook points: ``provider.on_tool_started(session_id, tool, label)`` fires when a tool starts (a
Hermes ``hermes.tool.progress`` frame, or a direct call); ``provider.on_reply_started(session_id)``
when the first chunk of the reply is handed to TTS; ``provider.on_turn_ended(session_id)`` when the
turn is over however it ended. By default they drive ``indicator.ToolIndicator`` (LED, thinking face,
dashboard chip); reassign them to replace that. Exceptions inside them are logged and swallowed.

A tool that usually takes more than a second or two (web search, calendar) makes the robot say
"Let me check." once, before the tool's answer, unless ``tool_filler`` is off.

Configuration (``data/.config.yaml``)::

    selected_module: {LLM: HermesVoiceLLM}
    LLM:
      HermesVoiceLLM:
        type: hermes_voice
        base_url: http://127.0.0.1:8650/v1
        api_key_env: API_SERVER_KEY      # name of the env var holding the Hermes API key
        timeout_s: 60                    # first reply text, and each later read
        kid_mode_default: false          # used while the Kid Mode state file does not exist
        tool_indicator: true             # LED + thinking face + dashboard chip while a tool runs
        tool_filler: true                # say "Let me check." before slow tools (web, calendar, flashcard sync)
        tool_filler_tools: [web_, calendar_, anki_sync]   # tool-name fragments that count as slow
        continue_window_s: 180           # a robot reconnecting within this of its last turn keeps the conversation

    Environment: ``STACKCHAN_ACTIVE_TOOL_FILE`` (chip file; unset = no chip),
    ``STACKCHAN_INDICATOR_LED`` (``0`` = leave the LED alone), ``STACKCHAN_INDICATOR_RGB``
    (``r,g,b`` 0..168, default 0,40,140).

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import sys
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from .hermes_client import HermesClient, HermesError, ToolProgress, session_header_value
from .indicator import LED_ON_RGB, ToolIndicator

try:
    from config.logger import setup_logging  # type: ignore
    from core.providers.llm.base import LLMProviderBase  # type: ignore  # pragma: no cover
except ImportError:  # dev workstation and unit tests: tiny stand-ins
    class LLMProviderBase:  # type: ignore[no-redef]
        pass

    def setup_logging():  # type: ignore[no-redef]
        return logging.getLogger("hermes_voice")

_CUSTOM_PROVIDERS = Path(__file__).resolve().parents[1]
_REPO = _CUSTOM_PROVIDERS.parent


def _load_by_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module      # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


# In the container these come from bind mounts (core.utils.textUtils, and PYTHONPATH entries for
# pi_voice/ and hermes-mcp/voice/); on a workstation they are found next to this package.
try:
    from core.utils.textUtils import (  # type: ignore
        FALLBACK_EMOJI, ProviderText, build_turn_suffix, guard_tts_stream,
    )
except ImportError:
    _tu = _load_by_path("dotty_textUtils", _CUSTOM_PROVIDERS / "textUtils.py")
    FALLBACK_EMOJI, ProviderText = _tu.FALLBACK_EMOJI, _tu.ProviderText
    build_turn_suffix, guard_tts_stream = _tu.build_turn_suffix, _tu.guard_tts_stream

try:
    from voice_intents import match_voice_intent, split_room_view  # type: ignore
except ImportError:
    _vi = _load_by_path("dotty_voice_intents", _CUSTOM_PROVIDERS / "pi_voice" / "voice_intents.py")
    match_voice_intent, split_room_view = _vi.match_voice_intent, _vi.split_room_view

try:
    from stackchan_voice import tools as voice_tools  # type: ignore
except ImportError:
    sys.path.insert(0, str(_REPO / "hermes-mcp" / "voice"))
    from stackchan_voice import tools as voice_tools  # type: ignore  # noqa: E402

try:
    from stackchan_robot import tools as robot_tools  # type: ignore
except ImportError:
    sys.path.insert(0, str(_REPO / "hermes-mcp" / "robot"))
    try:
        from stackchan_robot import tools as robot_tools  # type: ignore  # noqa: E402
    except ImportError:  # pragma: no cover - the LED is cosmetic: a deploy without the robot library still talks
        robot_tools = None

TAG = __name__
logger = setup_logging()

FACE_OK = "\U0001F60A"
FACE_THINKING = "\U0001F914"
SESSION_PREFIX = "stackchan"
SAY_MAX = 600
DEFAULT_BASE_URL = "http://127.0.0.1:8650/v1"
DEFAULT_KID_STATE = "/var/lib/dotty-bridge/state/kid-mode"
MEMORY_WRITERS = frozenset({"remember", "remember_person"})

EMPTY_TURN_LINE = f"{FALLBACK_EMOJI} Sorry, I didn't catch that."
NOTHING_TO_SAY_LINE = f"{FALLBACK_EMOJI} Sorry, I have nothing to say to that."
CAMERA_OFF_LINE = f"{FALLBACK_EMOJI} My camera is switched off in Kid Mode."
TOOL_FAILED_SAY = "I couldn't do that."
FILLER_SAY = f"{FACE_THINKING} Let me check. "
# anki_sync is the one Anki tool that is only a network round trip (seconds to AnkiWeb), so silence would feel like a hang; the review
# tools stay quiet on purpose (a review has to feel instant, and anki_start's first sync is part of it).
DEFAULT_FILLER_TOOLS = ("web_", "calendar_", "anki_sync")
# What the robot says when Hermes cannot answer, by HermesError.kind.
HERMES_DOWN_LINES = {
    "unreachable": "My brain is offline right now. Try again in a moment.",
    "timeout": "Sorry, I'm thinking too slowly right now.",
    "http": "My brain ran into a problem. Try again in a moment.",
    "stream": "My brain got cut off. Try again in a moment.",
    "hermes": "Something went wrong while I was thinking. Try again in a moment.",
}

_TRUE, _FALSE = {"true", "1", "yes", "on"}, {"false", "0", "no", "off"}

_ROOM_VIEW_CONTEXT = (
    "ROOM VIEW (who your camera saw in front of you recently; mention it only if it helps):\n{view}"
)


@dataclass(frozen=True)
class _Route:
    """How a router intent maps onto a voice tool call."""

    arg: str | None          # name of the tool's one argument; None for no-argument tools
    timeout_s: float = 8.0
    preamble: str = ""       # spoken before a slow call, as a fixed ProviderText
    robot_tool: str = ""     # set: call this stackchan_robot tool with ``fixed`` instead of a voice tool
    fixed: tuple[tuple[str, object], ...] = ()


_TOOL_ROUTES = {
    "remember": _Route("fact"),
    "memory_lookup": _Route("query"),
    "recall_person": _Route("name"),
    "play_song": _Route("name", timeout_s=12.0),
    "take_photo": _Route(None, timeout_s=20.0),
    "think_hard": _Route("question", timeout_s=30.0,
                         preamble=f"{FACE_THINKING} Let me think hard about that. "),
    # The live camera stream (robot library): "on" waits for the first frame, then the robot ends the chat.
    "camera_on": _Route(None, timeout_s=14.0, robot_tool="robot_camera", fixed=(("on", True),)),
    "camera_off": _Route(None, timeout_s=6.0, robot_tool="robot_camera", fixed=(("on", False),)),
}
_CAMERA_TOOLS = frozenset({"take_photo", "camera_on"})   # refused in Kid Mode before anything is sent


def _parse_bool(value: object) -> bool | None:
    text = str(value).strip().lower()
    return True if text in _TRUE else False if text in _FALSE else None


def _read_kid_mode(default: bool) -> bool:
    """Kid Mode for this turn. No state file yet: ``default``. A state file that exists but cannot
    be read or understood: on, because the filter must fail closed."""
    path = Path(os.environ.get("DOTTY_KID_MODE_STATE", DEFAULT_KID_STATE))
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    except (OSError, UnicodeError):
        logger.warning("HermesVoiceLLM: Kid Mode state unreadable; filter on")
        return True
    parsed = _parse_bool(text)
    if parsed is None:
        logger.warning("HermesVoiceLLM: Kid Mode state not understood; filter on")
        return True
    return parsed


def _user_text(content: object) -> str:
    """The user's words from xiaozhi's content, which may be a string, a ``{"content": ...}``
    mapping, or the JSON encoding of one. Unrecognised JSON is kept verbatim."""
    if isinstance(content, dict):
        inner = content.get("content")
        return inner if isinstance(inner, str) else str(content)
    if not isinstance(content, str):
        return str(content or "")
    stripped = content.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            decoded = json.loads(stripped)
        except json.JSONDecodeError:
            return content
        if isinstance(decoded, dict) and isinstance(decoded.get("content"), str):
            return decoded["content"]
    return content


def _last_user_text(dialogue: list[dict]) -> str:
    for msg in reversed(dialogue):
        if msg.get("role") == "user":
            return _user_text(msg.get("content"))
    return ""


def _restore_memory_ownership() -> None:
    """The container runs as root, so a memory file it creates or replaces would be unreadable to
    Hermes (the Pi user, mode 600). Give every file in the memory dir its directory's owner."""
    raw = os.environ.get("STACKCHAN_MEMORY_DIR", "").strip()
    if not raw or os.geteuid() != 0:
        return
    try:
        folder = Path(raw)
        want = folder.stat()
        for entry in folder.iterdir():
            have = entry.lstat()
            if (have.st_uid, have.st_gid) != (want.st_uid, want.st_gid):
                os.chown(entry, want.st_uid, want.st_gid, follow_symlinks=False)
    except OSError as exc:
        logger.warning(f"HermesVoiceLLM: could not restore memory file ownership: {exc}")


def _send_thinking_face(session_id: object) -> None:
    """Queue the thinking emotion frame (what receiveAudioHandle sends when a turn starts) on the
    connection that owns ``session_id``. No such connection (robot offline, unit tests): nothing."""
    try:
        from core.portal_bridge import active_connections  # type: ignore
        from core.utils.device_command import send_serialized  # type: ignore
    except ImportError:
        return
    conn = next((c for c in list(active_connections.values()) if getattr(c, "session_id", None) == session_id), None)
    loop = getattr(conn, "loop", None)
    if conn is None or loop is None:
        return
    frame = json.dumps({"type": "llm", "text": FACE_THINKING, "emotion": "thinking", "session_id": session_id})
    asyncio.run_coroutine_threadsafe(send_serialized(conn, frame), loop)


def _led_rgb() -> tuple[int, int, int]:
    raw = os.environ.get("STACKCHAN_INDICATOR_RGB", "")
    try:
        r, g, b = (int(part) for part in raw.split(","))
        return r, g, b
    except ValueError:
        return LED_ON_RGB


def _default_indicator() -> ToolIndicator:
    led_enabled = _parse_bool(os.environ.get("STACKCHAN_INDICATOR_LED", "1")) is not False
    return ToolIndicator(
        led=robot_tools.set_led if led_enabled and robot_tools is not None else None,   # never raises; returns ok/say
        face=_send_thinking_face,
        chip_file=os.environ.get("STACKCHAN_ACTIVE_TOOL_FILE", "").strip() or None,
        led_on=_led_rgb(),
    )


class _Turn:
    def __init__(self, turns: "_Turns", session_id: object, seq: int) -> None:
        self._turns, self._session_id, self._seq = turns, session_id, seq

    @property
    def superseded(self) -> bool:
        return self._turns.latest(self._session_id) != self._seq


class _Turns:
    """Per-session turn order: one turn runs at a time, and a newer utterance supersedes an older
    one (a queued turn is skipped, a running one stops at its next chunk)."""

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._seq = 0
        self._latest: dict[object, int] = {}
        self._locks: dict[object, list] = {}   # session -> [lock, waiters]

    def latest(self, session_id: object) -> int | None:
        with self._mu:
            return self._latest.get(session_id)

    @contextmanager
    def turn(self, session_id: object) -> Iterator[_Turn]:
        with self._mu:
            self._seq += 1
            seq = self._seq
            self._latest[session_id] = seq
            slot = self._locks.setdefault(session_id, [threading.Lock(), 0])
            slot[1] += 1
        try:
            with slot[0]:
                yield _Turn(self, session_id, seq)
        finally:
            with self._mu:
                slot[1] -= 1
                if self._latest.get(session_id) == seq:
                    del self._latest[session_id]
                if slot[1] == 0:
                    del self._locks[session_id]


def _device_of(session_id: object) -> str | None:
    """The device id of the live connection that owns ``session_id``; None when there is none (unit tests)."""
    try:
        from core.portal_bridge import active_connections  # type: ignore
    except ImportError:
        return None
    conn = next((c for c in list(active_connections.values()) if getattr(c, "session_id", None) == session_id), None)
    device = (getattr(conn, "headers", None) or {}).get("device-id") if conn is not None else None
    return str(device) if device else None


GOODBYE_MARK = "[GOODBYE]"   # receiveAudioHandle.GOODBYE_PROMPT: the reply to it closes the conversation
DEFAULT_CONTINUE_WINDOW_S = 180.0


class _Conversations:
    """Which Hermes conversation a xiaozhi session talks to.

    xiaozhi gives every robot connection a new session id, and the robot reconnects mid-chat (a long
    pause, a re-wake), which used to start Hermes on a blank conversation: halfway through a flashcard
    review she no longer knew a card was showing. A new session from the same device within
    ``window_s`` of that device's last turn now continues its conversation. A goodbye ends it, so the
    next wake starts fresh, and an unknown device never continues anything.
    """

    MAX_SESSIONS = 64

    def __init__(self, window_s: float, device_of: Callable[[object], str | None] = _device_of,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._window, self._device_of, self._clock = window_s, device_of, clock
        self._mu = threading.Lock()
        self._keys: dict[object, str] = {}                     # session -> Hermes conversation key
        self._last: dict[str, tuple[str, float, bool]] = {}    # device -> (key, last activity, still open)

    def key_for(self, session_id: object) -> str:
        device = self._device_of(session_id)
        with self._mu:
            key = self._keys.get(session_id)
            if key is None:
                key = session_header_value(SESSION_PREFIX, session_id)
                last = self._last.get(device) if device else None
                if last is not None and last[2] and self._clock() - last[1] <= self._window:
                    key = last[0]
                    logger.info(f"HermesVoiceLLM: new robot session continues conversation {key}")
                self._keys[session_id] = key
                while len(self._keys) > self.MAX_SESSIONS:
                    del self._keys[next(iter(self._keys))]
            if device:
                self._last[device] = (key, self._clock(), True)
            return key

    def touch(self, session_id: object, *, goodbye: bool = False) -> None:
        """A turn ended: the window counts from here; after a goodbye nothing continues."""
        device = self._device_of(session_id)
        with self._mu:
            key = self._keys.get(session_id)
            last = self._last.get(device) if device else None
            if key is not None and last is not None and last[0] == key:
                self._last[device] = (key, self._clock(), not goodbye)


def _noop(*_args: object) -> None:
    return None


class LLMProvider(LLMProviderBase):
    """xiaozhi-server LLM provider backed by the Hermes API server."""

    def __init__(
        self,
        config: dict,
        *,
        client: HermesClient | None = None,
        tools_call: Callable[..., dict] | None = None,
        indicator: ToolIndicator | None = None,
        conversations: _Conversations | None = None,
    ) -> None:
        env_name = str(config.get("api_key_env") or "API_SERVER_KEY")
        api_key = os.environ.get(env_name, "").strip()
        if not api_key:
            logger.error(f"HermesVoiceLLM: env var {env_name} is empty; Hermes will refuse turns")
        self._client = client or HermesClient(
            str(config.get("base_url") or DEFAULT_BASE_URL), api_key,
            float(config.get("timeout_s", 60)),
        )
        self._call = tools_call or voice_tools.call
        default = _parse_bool(config.get("kid_mode_default", False))
        if default is None:
            logger.warning("HermesVoiceLLM: kid_mode_default not understood; filter on")
        self._kid_default = True if default is None else default
        self._params = {
            "max_tokens": int(config.get("max_tokens", 256)),
            "temperature": float(config.get("temperature", 0.7)),
        }
        self._turns = _Turns()
        self._conversations = conversations or _Conversations(
            float(config.get("continue_window_s", DEFAULT_CONTINUE_WINDOW_S)))
        self.on_tool_started: Callable[[object, str, str], None] = _noop
        self.on_reply_started: Callable[[object], None] = _noop
        self.on_turn_ended: Callable[[object], None] = _noop
        self.indicator = None
        if _parse_bool(config.get("tool_indicator", True)) is not False:
            self.indicator = indicator or _default_indicator()
            self.on_tool_started = self.indicator.on_tool_started
            self.on_reply_started = self.indicator.on_reply_started
            self.on_turn_ended = self.indicator.on_turn_ended
        self._filler = _parse_bool(config.get("tool_filler", True)) is not False
        fragments = config.get("tool_filler_tools", DEFAULT_FILLER_TOOLS)
        self._filler_tools = tuple(str(f) for f in fragments) if isinstance(fragments, (list, tuple)) else DEFAULT_FILLER_TOOLS
        logger.info(f"HermesVoiceLLM ready (kid_mode_default={self._kid_default})")

    # xiaozhi-server calls this as a sync generator; each yielded string becomes a TTS chunk.
    def response(self, session_id, dialogue, **kwargs) -> Iterator[str]:
        room_view, user_text = split_room_view(_last_user_text(dialogue))
        if not user_text.strip():
            yield EMPTY_TURN_LINE
            return
        kid_mode = _read_kid_mode(self._kid_default)
        started = time.monotonic()
        with self._turns.turn(session_id) as turn:
            if turn.superseded:
                logger.info("HermesVoiceLLM: skipping a turn superseded by a newer utterance")
                return
            reply = guard_tts_stream(
                self._respond(session_id, dialogue, user_text, room_view, kid_mode, turn),
                kid_mode, on_hit=self._on_filter_hit,
            )
            first = True
            try:
                with closing(reply):
                    for chunk in reply:
                        if turn.superseded:
                            return
                        # A fixed ProviderText (the "Let me check." filler, a tool preamble) is not the
                        # answer: the indicator stays up until the first real chunk.
                        if first and not isinstance(chunk, ProviderText):
                            first = False
                            # Latency evidence for `docker logs`: the LLM stage of the turn, from the
                            # transcript arriving to the first spoken chunk (the filter buffers in Kid Mode).
                            logger.info(f"HermesVoiceLLM: first reply chunk after {(time.monotonic() - started) * 1000:.0f} ms")
                            self._notify(self.on_reply_started, session_id)
                        yield chunk
            finally:
                self._conversations.touch(session_id, goodbye=user_text.lstrip().startswith(GOODBYE_MARK))
                self._notify(self.on_turn_ended, session_id)

    def _respond(self, session_id, dialogue, user_text, room_view, kid_mode, turn) -> Iterator[str]:
        intent = match_voice_intent(user_text)
        if intent is not None and intent.tool in _TOOL_ROUTES:
            yield from self._direct_tool(session_id, intent, kid_mode)
        else:
            yield from self._ask_hermes(session_id, dialogue, user_text, room_view, kid_mode, turn)

    # -- direct tool path -------------------------------------------------------------------

    def _direct_tool(self, session_id, intent, kid_mode: bool) -> Iterator[str]:
        route = _TOOL_ROUTES[intent.tool]
        if intent.tool in _CAMERA_TOOLS and kid_mode:
            yield CAMERA_OFF_LINE
            return
        if route.preamble:
            yield ProviderText(route.preamble)
        self._notify(self.on_tool_started, session_id, intent.tool, "")
        args = dict(route.fixed) if route.arg is None else {route.arg: intent.argument}
        ok, say = self._run_tool(route.robot_tool or intent.tool, args, route.timeout_s,
                                 robot=bool(route.robot_tool))
        yield f"{FACE_OK if ok else FALLBACK_EMOJI} {say}"

    def _run_tool(self, tool: str, args: dict, timeout_s: float, robot: bool = False) -> tuple[bool, str]:
        """``(ok, sentence to speak)``. A failure is never reported as success."""
        try:
            if robot and robot_tools is None:
                raise RuntimeError("robot library missing")
            result = robot_tools.call(tool, args, timeout_s) if robot else self._call(tool, args, timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001 - call() should not raise; a turn must still answer
            logger.error(f"HermesVoiceLLM: direct tool {tool} raised {type(exc).__name__}")
            return False, TOOL_FAILED_SAY
        finally:
            if tool in MEMORY_WRITERS:
                _restore_memory_ownership()
        if not isinstance(result, dict):
            logger.error(f"HermesVoiceLLM: direct tool {tool} returned a malformed result")
            return False, TOOL_FAILED_SAY
        say = result.get("say")
        say = " ".join(say.split())[:SAY_MAX] if isinstance(say, str) else ""
        ok = result.get("ok") is True
        logger.info(f"HermesVoiceLLM: direct tool {tool} {'ok' if ok else 'failed'}")
        return ok, say or ("Done." if ok else TOOL_FAILED_SAY)

    # -- Hermes path ------------------------------------------------------------------------

    def _messages(self, dialogue, user_text: str, room_view: str, kid_mode: bool) -> list[dict]:
        """System message = xiaozhi's prompt + the per-turn rules (+ room view); user message = the
        plain words. Hermes keeps the conversation, so nothing else is sent and the stored user
        turns stay free of the rules."""
        parts = [str(m.get("content") or "").strip() for m in dialogue if m.get("role") == "system"]
        parts.append(build_turn_suffix(kid_mode).strip())
        if room_view:
            parts.append(_ROOM_VIEW_CONTEXT.format(view=room_view))
        return [
            {"role": "system", "content": "\n\n".join(p for p in parts if p)},
            {"role": "user", "content": user_text},
        ]

    def _ask_hermes(self, session_id, dialogue, user_text, room_view, kid_mode, turn) -> Iterator[str]:
        messages = self._messages(dialogue, user_text, room_view, kid_mode)
        header = self._conversations.key_for(session_id)
        spoke = fill_said = False
        try:
            with closing(self._client.stream(messages, header, **self._params)) as events:
                for event in events:
                    if turn.superseded:
                        return
                    if isinstance(event, ToolProgress):
                        if event.status == "running":
                            self._notify(self.on_tool_started, session_id, event.tool, event.label)
                            if self._filler and not (spoke or fill_said) and self._is_slow(event.tool):
                                fill_said = True
                                yield ProviderText(FILLER_SAY)
                    else:
                        spoke = spoke or bool(event.text.strip())
                        yield event.text
        except HermesError as exc:
            logger.error(f"HermesVoiceLLM: Hermes turn failed ({exc})")
            if not spoke:
                line = HERMES_DOWN_LINES.get(exc.kind, HERMES_DOWN_LINES["hermes"])
                yield f"{FALLBACK_EMOJI} {line}"
            return
        if not spoke:
            yield NOTHING_TO_SAY_LINE

    def _is_slow(self, tool: str) -> bool:
        return any(fragment in tool for fragment in self._filler_tools)

    # -- plumbing ---------------------------------------------------------------------------

    def _notify(self, hook: Callable[..., None], *args: object) -> None:
        try:
            hook(*args)
        except Exception as exc:  # noqa: BLE001 - an indicator must never break a voice turn
            logger.warning(f"HermesVoiceLLM: hook failed: {type(exc).__name__}")

    def _on_filter_hit(self, tier: str, match) -> None:
        logger.warning(f"HermesVoiceLLM content-filter hit tier={tier}; turn replaced")
