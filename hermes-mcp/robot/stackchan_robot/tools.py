"""StackChan robot-control tools: one deep entry point, ``call(tool, args, timeout_s)``.

Three allow-listed tools, each built only on a command in the robot's own tool list and reached through
xiaozhi's ``/xiaozhi/admin/*`` routes. ``STACKCHAN_FIRMWARE`` (``stock``, the default, or ``nous-girl``) picks
the profile in ``profiles.py`` that names the device commands (stock: ``docs/stock-firmware-tools.json``;
nous-girl: ``docs/nous-girl-firmware-tools.json``):

* ``robot_lights``  -> ``mcp-call`` (stock ``self.robot.set_led_color``; nous-girl ``self.led.*``)
* ``robot_look``    -> stock ``set-head-angles`` (``self.robot.set_head_angles``); nous-girl ``mcp-call``
  ``self.servo.set_angles``
* ``robot_what_do_you_see`` -> ``take-photo`` (``self.camera.take_photo``, on both), then the photo is
  described by DeepSeek directly (owner decision #14)
* ``robot_camera`` -> nous-girl only: ``mcp-call`` ``self.camera.stream`` arms or stops the live camera
  stream (Jenny ``camera-stream.patch``; plan 2026-12-07). The robot pushes frames to the Pi's sink
  (``/mcp/vision/stream``); the owner watches them on the dashboard. The admin route cannot say whether
  the robot agreed, so "on" succeeds only once the first frame has arrived. ``camera_stream`` is the
  public seam the dashboard uses (it does not end the conversation).

There is no generic pass-through: arguments are validated and clamped here, and nothing the model
says can name a device tool. Every tool returns ``{"ok": bool, "say": str}``. ``ok`` means the
command was *delivered* to the robot: the admin routes are fire-and-forget and the device's own
reply is never returned. ``call`` never raises (arguments come from untrusted model output).

``set_led`` is public and reusable (Phase 7's tool-use indicator).

Dependencies: stdlib + ``requests``, no ``mcp``. Configuration is environment only; see
``hermes-mcp/robot/README.md``. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import base64
import logging
import math
import os
import re
import sys
import threading
import time
import unicodedata
from typing import Any, Callable
from urllib.parse import urlsplit

import requests

from . import profiles

log = logging.getLogger("stackchan_robot")

# --- limits -----------------------------------------------------------------------------
YAW_MIN, YAW_MAX = -90, 90  # manifest allows -128..128; stay well inside
PITCH_MIN, PITCH_MAX = 3, 85  # manifest allows 0..90
LOOK_SPEED = profiles.LOOK_SPEED  # stock manifest: "150 is natural"
LED_MAX = 168  # manifest: safe range 0-168 per channel
BRIGHTNESS_MAX = 80
BRIGHTNESS_DEFAULT = 40
QUESTION_MAX = 300
REPLY_MAX = 300
PHOTO_MIN_GAP_S = 5.0
PHOTO_POLL_S = 1.0
IMAGE_MAX_BYTES = 4 * 1024 * 1024
DEFAULT_QUESTION = "Describe what you can see in one or two short sentences."
STREAM_MINUTES_DEFAULT = 5
STREAM_MINUTES_MAX = 10
STREAM_FIRST_FRAME_S = 8.0  # firmware: tool reply, connect, first capture + encode
STREAM_WAKE_FIRST_FRAME_S = 16.0  # idle robot: up to ~5 s until her next focus-timer poll, then the same

# Plain-English colour names -> RGB (0-255); scaled to the LED range by brightness.
COLORS: dict[str, tuple[int, int, int]] = {
    "red": (255, 0, 0), "orange": (255, 100, 0), "yellow": (255, 200, 0), "green": (0, 255, 0),
    "cyan": (0, 255, 255), "blue": (0, 0, 255), "purple": (140, 0, 255), "pink": (255, 60, 140),
    "magenta": (255, 0, 255), "white": (255, 255, 255), "warm white": (255, 190, 110),
}
_HEX = re.compile(r"#?([0-9a-f]{6})")

# Specs the MCP wrapper registers; the schema lives here once.
TOOLS: dict[str, dict[str, Any]] = {
    "robot_lights": {
        "description": (
            "Set the robot's own onboard LED (not room lights). Give a colour name "
            f"({', '.join(sorted(COLORS))}) or #rrggbb, an optional brightness 0-{BRIGHTNESS_MAX}, "
            "or off=true to switch it off."
        ),
    },
    "robot_look": {
        "description": (
            f"Turn the robot's head. yaw {YAW_MIN}..{YAW_MAX} degrees (negative is the robot's left, 0 "
            f"is straight ahead), pitch {PITCH_MIN}..{PITCH_MAX} (higher looks up). Out-of-range values are clamped."
        ),
    },
    "robot_what_do_you_see": {
        "description": (
            "Take a photo with the robot's camera right now and answer a question about it. Use it when "
            "asked what the robot can see or about the room. Do not guess: call this first. At most one "
            "photo every few seconds."
        ),
    },
    "robot_camera": {
        "description": (
            "Turn the robot's live camera stream on (on=true) or off (on=false), for the owner to watch on "
            f"the dashboard. It stops by itself after `minutes` (1-{STREAM_MINUTES_MAX}, default "
            f"{STREAM_MINUTES_DEFAULT}). Only when the user asks for the camera or the live view. Turning it "
            "on ends the conversation after your reply; read the tool's sentence out as it is."
        ),
    },
}

_VISION_SYSTEM = (
    "You are the eyes of a small talking robot. Answer the question about the photo in one or two "
    "short plain sentences that sound natural when spoken aloud. Describe only what is visible."
)


class _ToolError(Exception):
    """A refusal or failure. ``say`` is spoken; ``data`` explains for machines."""

    def __init__(self, say: str, **data: Any) -> None:
        super().__init__(say)
        self.say, self.data = say, data


def _ok(say: str, **data: Any) -> dict[str, Any]:
    return {"ok": True, "say": say, "data": data}


def _fail(say: str, **data: Any) -> dict[str, Any]:
    return {"ok": False, "say": say, "data": data}


# --- input cleaning (the barricade) -----------------------------------------------------
def _clean(value: Any, label: str, max_len: int) -> str:
    """Untrusted text -> single-line, control-free text; ``""`` when absent."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _ToolError(f"I didn't understand the {label}.", error="bad_argument", argument=label)
    kept = "".join(" " if ch.isspace() else ch for ch in value if unicodedata.category(ch)[0] != "C" or ch.isspace())
    text = " ".join(kept.split())
    if len(text) > max_len:
        raise _ToolError(
            f"That {label} is too long for me; please keep it under {max_len} characters.",
            error="too_long", argument=label, limit=max_len,
        )
    return text


def _to_int(value: Any, label: str) -> int:
    """An integer from an int, a finite float or digit string; anything else is refused."""
    if isinstance(value, bool):
        pass
    elif isinstance(value, int):
        return value
    elif isinstance(value, float) and math.isfinite(value):
        return round(value)
    elif isinstance(value, str) and re.fullmatch(r"\s*-?\d{1,6}\s*", value):
        return int(value)
    raise _ToolError(f"I didn't understand the {label} number.", error="bad_argument", argument=label)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


# --- admin transport --------------------------------------------------------------------
class _Deadline:
    """One time budget shared by every HTTP step of a single tool call."""

    def __init__(self, timeout_s: float) -> None:
        self.end = time.monotonic() + max(0.1, timeout_s)

    def remaining(self) -> float:
        left = self.end - time.monotonic()
        if left <= 0:
            raise requests.Timeout("deadline exhausted")
        return left


def _admin_url() -> str:
    url = os.environ.get("DOTTY_ADMIN_URL", "").strip().rstrip("/")
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
        raise _ToolError("I can't reach my body controls.", error="admin_not_configured")
    return url


def _admin_post(path: str, body: dict[str, Any], deadline: _Deadline) -> None:
    """POST one command to an admin route. Returns when the robot accepted it, else raises.

    Maps every failure to a spoken ``_ToolError``; the route is fire-and-forget, so success
    means "delivered to the robot", not "executed".
    """
    headers = {}
    token = os.environ.get("DOTTY_ADMIN_TOKEN", "").strip()
    if token:
        headers["X-Admin-Token"] = token
    try:
        resp = requests.post(_admin_url() + path, json=body, headers=headers, timeout=deadline.remaining())
    except requests.Timeout:
        raise _ToolError("That took too long, please try again in a moment.", error="timeout") from None
    except requests.RequestException:
        raise _ToolError("I can't reach my body controls right now.", error="admin_unreachable") from None
    status = resp.status_code
    if status == 401:
        raise _ToolError("I'm not allowed to do that right now.", error="unauthorized")
    if status == 503:
        raise _ToolError("I'm not connected to my body right now, so I can't do that.", error="robot_offline")
    if status == 400:
        raise _ToolError("My body didn't accept that.", error="rejected")
    if status == 409:  # the device's own tool list lacks this command: wrong STACKCHAN_FIRMWARE for this robot
        raise _ToolError("My body can't do that.", error="unsupported_by_device")
    if status != 200:
        raise _ToolError("I couldn't do that.", error=f"http_{status}")
    try:
        accepted = resp.json().get("ok") is True
    except (ValueError, AttributeError):
        accepted = False
    if not accepted:
        raise _ToolError("I couldn't do that.", error="device_error")


# --- robot_lights / set_led -------------------------------------------------------------
def _profile() -> profiles.Profile:
    """The firmware profile; an unknown STACKCHAN_FIRMWARE is refused, never guessed."""
    try:
        return profiles.active()
    except profiles.UnknownProfile:
        raise _ToolError("I'm not sure which body I have.", error="bad_firmware") from None


def _send_led(red: int, green: int, blue: int, deadline: _Deadline, off: bool = False) -> None:
    path, body = _profile().led((red, green, blue), off)
    _admin_post(path, body, deadline)


def set_led(red: int, green: int, blue: int, timeout_s: float = 3.0) -> dict[str, Any]:
    """Set the onboard LED to raw channel values (each clamped to 0..168). Never raises.

    The small reusable seam for other code (Phase 7's tool-use indicator); ``robot_lights``
    builds on it. Returns the usual ``{"ok", "say", "data"}``.
    """
    try:
        channels = [_clamp(_to_int(v, "colour"), 0, LED_MAX) for v in (red, green, blue)]
        _send_led(*channels, _Deadline(float(timeout_s)))
    except _ToolError as exc:
        return _fail(exc.say, **exc.data)
    except Exception as exc:  # noqa: BLE001 - an indicator must never break its caller
        print(f"[stackchan_robot] set_led crashed: {type(exc).__name__}", file=sys.stderr)
        return _fail("Something went wrong with that.", error="internal")
    return _ok("Done.", rgb=channels)


def _parse_color(color: str) -> tuple[str, tuple[int, int, int]]:
    name = color.lower()
    if name in COLORS:
        return name, COLORS[name]
    match = _HEX.fullmatch(name)
    if match:
        raw = match.group(1)
        return f"#{raw}", tuple(int(raw[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    raise _ToolError(
        f"I don't know the colour {color!r}. I can do {', '.join(sorted(COLORS))}, or a #rrggbb code.",
        error="unknown_color", color=color,
    )


def _robot_lights(args: dict[str, Any], deadline: _Deadline) -> dict[str, Any]:
    off = args.get("off", False)
    if off is None:
        off = False
    if not isinstance(off, bool):
        raise _ToolError("I didn't understand whether to turn the light off.", error="bad_argument", argument="off")
    color = _clean(args.get("color"), "colour", 40)
    bright = args.get("brightness")
    level = BRIGHTNESS_DEFAULT if bright is None else _clamp(_to_int(bright, "brightness"), 0, BRIGHTNESS_MAX)
    if off or level == 0:
        _send_led(0, 0, 0, deadline, off=True)
        return _ok("Light off.", rgb=[0, 0, 0])
    if bright is None and not color:
        raise _ToolError("Which colour should I make my light?", error="missing_color")
    name, rgb = _parse_color(color or "white")
    peak = round(LED_MAX * level / BRIGHTNESS_MAX)
    channels = [round(c * peak / 255) for c in rgb]
    _send_led(*channels, deadline)
    return _ok(f"My light is {name}.", rgb=channels, brightness=level, clamped=bright is not None and level != bright)


# --- robot_look -------------------------------------------------------------------------
def _robot_look(args: dict[str, Any], deadline: _Deadline) -> dict[str, Any]:
    if args.get("yaw") is None or args.get("pitch") is None:
        raise _ToolError("Tell me both how far to turn and how high to look.", error="missing_argument")
    yaw_in, pitch_in = _to_int(args["yaw"], "yaw"), _to_int(args["pitch"], "pitch")
    yaw, pitch = _clamp(yaw_in, YAW_MIN, YAW_MAX), _clamp(pitch_in, PITCH_MIN, PITCH_MAX)
    path, body = _profile().look(yaw, pitch)
    _admin_post(path, body, deadline)
    clamped = (yaw, pitch) != (yaw_in, pitch_in)
    say = "I can only turn that far, but I looked as far as I can." if clamped else "Okay, looking there."
    return _ok(say, yaw=yaw, pitch=pitch, clamped=clamped)


# --- robot_what_do_you_see --------------------------------------------------------------
_last_photo_at: list[float] = [float("-inf")]
# The MCP server runs each call in a worker thread, so two photo requests can arrive together: the
# rate-limit check and the set that follows it must be one step, or both would take a photo.
_photo_lock = threading.Lock()


def _reset_state() -> None:
    """Forget the photo rate limit (tests, selftest)."""
    _last_photo_at[0] = float("-inf")


def _fetch_latest_photo(vision_url: str, since: float, deadline: _Deadline) -> tuple[bytes, str] | str:
    """Poll the photo sink until something newer than ``since`` appears.

    Returns ``(image_bytes, mime)`` or, for a sink that already describes the photo (Dotty's
    ``{"description": ...}`` shape), the description text.
    """
    while True:
        try:
            got = requests.get(vision_url, params={"since": f"{since:.3f}"}, timeout=deadline.remaining())
        except requests.Timeout:
            raise _ToolError("I can't see anything fresh right now.", error="timeout") from None
        except requests.RequestException:
            raise _ToolError("I can't see anything right now.", error="vision_unreachable") from None
        if got.status_code in (204, 404):
            # nothing newer yet: the device is still taking/uploading the photo
            time.sleep(min(PHOTO_POLL_S, max(0.0, deadline.end - time.monotonic())))
            continue
        if got.status_code != 200:
            raise _ToolError("I can't see anything fresh right now.", error=f"http_{got.status_code}")
        kind = got.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if kind in ("image/jpeg", "image/png"):
            if len(got.content) > IMAGE_MAX_BYTES:
                raise _ToolError("That photo was too big for me to look at.", error="image_too_large")
            return got.content, kind
        try:
            return _clean(got.json().get("description"), "description", 10**6)
        except (ValueError, AttributeError, _ToolError):
            raise _ToolError("I can't see anything fresh right now.", error="bad_photo") from None


def _describe(image: bytes, mime: str, question: str, key: str, deadline: _Deadline) -> str:
    """Ask DeepSeek about the photo. The image lives only in this request, never stored or logged."""
    base = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    data_url = f"data:{mime};base64,{base64.b64encode(image).decode()}"
    body = {
        "model": os.environ.get("STACKCHAN_VISION_MODEL", "deepseek-flash"),
        "messages": [
            {"role": "system", "content": _VISION_SYSTEM},
            {"role": "user", "content": [
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]},
        ],
        "max_tokens": 200,
        "stream": False,
    }
    try:
        resp = requests.post(base + "/chat/completions", json=body, timeout=deadline.remaining(),
                             headers={"Authorization": f"Bearer {key}"})
    except requests.Timeout:
        raise _ToolError("I'm slow today, try again in a moment.", error="timeout") from None
    except requests.RequestException:
        raise _ToolError("I couldn't make out the picture.", error="vision_model_unreachable") from None
    if resp.status_code != 200:
        log.warning("vision: provider HTTP %s", resp.status_code)
        raise _ToolError("I couldn't make out the picture.", error=f"vision_model_http_{resp.status_code}")
    try:
        return _clean(resp.json()["choices"][0]["message"]["content"], "answer", 10**6)
    except (ValueError, KeyError, IndexError, TypeError, _ToolError):
        return ""


def _robot_what_do_you_see(args: dict[str, Any], deadline: _Deadline) -> dict[str, Any]:
    question = _clean(args.get("question"), "question", QUESTION_MAX) or DEFAULT_QUESTION
    vision = os.environ.get("DOTTY_VISION_LATEST_URL", "").strip()
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not vision or not key:
        return _fail("I can't see properly right now.", error="vision_not_configured")
    _admin_url()  # fail fast when unconfigured, before burning the rate-limit slot
    now = time.monotonic()
    with _photo_lock:
        wait = PHOTO_MIN_GAP_S - (now - _last_photo_at[0])
        if wait > 0:
            return _fail("Give me a few seconds before another photo.", error="rate_limited", retry_after_s=round(wait, 1))
        previous, _last_photo_at[0] = _last_photo_at[0], now
    since = time.time() - 1.0
    try:
        _admin_post("/xiaozhi/admin/take-photo", {"question": question}, deadline)
    except _ToolError:
        with _photo_lock:
            if _last_photo_at[0] == now:  # still our slot: no photo was taken, so don't make the retry wait
                _last_photo_at[0] = previous
        raise
    seen = _fetch_latest_photo(vision, since, deadline)
    text = seen if isinstance(seen, str) else _describe(seen[0], seen[1], question, key, deadline)
    text = text[:REPLY_MAX]
    if not text:
        return _fail("I can't see anything fresh right now.", error="empty_description")
    return _ok(text)


# --- robot_camera / camera_stream -------------------------------------------------------
def _stream_base() -> str:
    """The sink's stream routes, next to the photo route (``.../mcp/vision/latest`` -> ``.../mcp/vision/stream``)."""
    latest = os.environ.get("DOTTY_VISION_LATEST_URL", "").strip().rstrip("/")
    if not latest.endswith("/latest") or urlsplit(latest).scheme not in ("http", "https"):
        raise _ToolError("I can't reach my camera right now.", error="vision_not_configured")
    return latest[: -len("/latest")] + "/stream"


def _stream_status(base: str, deadline: _Deadline) -> dict[str, Any]:
    try:
        got = requests.get(base + "/status", timeout=deadline.remaining())
        status = got.json() if got.status_code == 200 else None
    except requests.Timeout:
        raise _ToolError("That took too long, please try again in a moment.", error="timeout") from None
    except (requests.RequestException, ValueError):
        status = None
    if not isinstance(status, dict):
        raise _ToolError("I can't reach my camera right now.", error="stream_sink_unreachable")
    return status


def _wait_first_frame(base: str, after: int, deadline: _Deadline) -> bool:
    """True once the sink holds a frame newer than ``after`` (long-polls the loopback route)."""
    while True:
        left = deadline.end - time.monotonic()
        if left <= 0.2:
            return False
        wait = min(left - 0.2, 4.0)
        try:
            got = requests.get(base + "/latest", params={"after": after, "wait": f"{wait:.1f}"},
                               timeout=wait + 1.0)
        except requests.RequestException:
            return False
        if got.status_code == 200:
            return True
        if got.status_code != 204:
            return False


def _tell_robot(command, on: bool, seconds: int, end_chat: bool, deadline: _Deadline) -> bool:
    """Send self.camera.stream over her WebSocket when she has one (mid-conversation). False when she is idle (no
    WebSocket): then the sink's wake request (on) or upload close (off) reaches her instead."""
    try:
        _admin_post(*command(on, seconds, end_chat), deadline)
    except _ToolError as exc:
        if exc.data.get("error") == "robot_offline":
            return False
        raise
    return True


def _post_sink(base: str, route: str, deadline: _Deadline, body: dict[str, Any] | None = None) -> requests.Response | None:
    try:
        return requests.post(base + route, json=body or {}, timeout=max(0.5, min(3.0, deadline.end - time.monotonic())))
    except requests.RequestException:
        return None


def _camera(on: bool, minutes: int, end_chat: bool, deadline: _Deadline, wait: bool = True) -> dict[str, Any]:
    """One pipeline for voice, Hermes and the dashboard. On: a wake request in the sink (the idle robot picks it up
    from her next focus-timer poll, ~5 s) plus, when she is mid-conversation, the MCP command right away. Off: the
    sink closes her upload (she stops at once) and the MCP command when she is connected."""
    command = _profile().camera_stream
    if command is None:
        raise _ToolError("My camera can't do a live view.", error="unsupported_by_firmware")
    base = _stream_base()
    if not on:
        try:
            _tell_robot(command, False, 0, end_chat, deadline)
        finally:  # the sink also closes the upload and drops a pending wake, so it ends even when she did not hear us
            if _post_sink(base, "/stop", deadline) is None:
                log.warning("camera: could not reach the stream sink to stop it")
        return _ok("The camera is off.", on=False)
    status = _stream_status(base, deadline)
    if status.get("kid_mode") is True:
        raise _ToolError("The camera stays off in Kid Mode.", error="kid_mode")
    if status.get("active") is True:
        return _ok("The camera is already on. Watch it on the dashboard.", on=True, already=True)
    seq = status.get("seq") if isinstance(status.get("seq"), int) else 0
    woke = _post_sink(base, "/wake", deadline, {"seconds": minutes * 60})
    if woke is not None and woke.status_code == 403:
        raise _ToolError("The camera stays off in Kid Mode.", error="kid_mode")
    if woke is None or woke.status_code != 200:
        raise _ToolError("I can't reach my camera right now.", error="stream_sink_unreachable")
    connected = _tell_robot(command, True, minutes * 60, end_chat, deadline)
    unit = "minute" if minutes == 1 else "minutes"
    if connected and end_chat:
        # The camera and a conversation never run together: she starts streaming only after this reply ends the
        # conversation, so there is no first frame to wait for yet. (Refusals show in her log and on the dashboard.)
        return _ok(f"Turning on the camera for {minutes} {unit}. Watch it on the dashboard, and say stop the camera "
                   "to turn it off.", on=True, minutes=minutes, starting=True)
    if not wait:
        return _ok(f"Waking up the camera for {minutes} {unit}.", on=True, minutes=minutes, waking=True,
                   connected=connected)
    limit = STREAM_FIRST_FRAME_S if connected else STREAM_WAKE_FIRST_FRAME_S
    first = _Deadline(min(limit, deadline.end - time.monotonic()))
    if not _wait_first_frame(base, seq, first):
        _post_sink(base, "/stop", deadline)   # drop the wake request: a late start nobody is waiting for is worse
        raise _ToolError("My camera didn't start. Try again in a little while.", error="no_first_frame")
    return _ok(f"The camera is on for {minutes} {unit}. Watch it on the dashboard, and say stop the camera "
               "to turn it off.", on=True, minutes=minutes)


def _robot_camera(args: dict[str, Any], deadline: _Deadline) -> dict[str, Any]:
    on = args.get("on", True)
    if on is None:
        on = True
    if not isinstance(on, bool):
        raise _ToolError("I didn't understand whether to turn the camera on or off.", error="bad_argument", argument="on")
    raw = args.get("minutes")
    minutes = STREAM_MINUTES_DEFAULT if raw is None else _clamp(_to_int(raw, "minutes"), 1, STREAM_MINUTES_MAX)
    return _camera(on, minutes, end_chat=True, deadline=deadline)


def camera_stream(on: bool, minutes: int = STREAM_MINUTES_DEFAULT, timeout_s: float = 12.0,
                  wait: bool = True) -> dict[str, Any]:
    """Arm or stop the live camera stream from outside a conversation (the dashboard). wait=False returns as soon as
    the request is placed (``data.waking``); the caller watches the sink's status. Never raises."""
    try:
        if not isinstance(on, bool):
            raise _ToolError("I didn't understand whether to turn the camera on or off.", error="bad_argument")
        minutes = _clamp(_to_int(minutes, "minutes"), 1, STREAM_MINUTES_MAX)
        return _camera(on, minutes, end_chat=False, deadline=_Deadline(float(timeout_s)), wait=wait)
    except _ToolError as exc:
        return _fail(exc.say, **exc.data)
    except Exception as exc:  # noqa: BLE001 - a dashboard button must get an answer
        print(f"[stackchan_robot] camera_stream crashed: {type(exc).__name__}", file=sys.stderr)
        return _fail("Something went wrong with that.", error="internal")


# --- public entry point -----------------------------------------------------------------
_HANDLERS: dict[str, Callable[[dict[str, Any], _Deadline], dict[str, Any]]] = {
    "robot_lights": _robot_lights,
    "robot_look": _robot_look,
    "robot_what_do_you_see": _robot_what_do_you_see,
    "robot_camera": _robot_camera,
}


def call(tool: str, args: dict[str, Any], timeout_s: float = 8.0) -> dict[str, Any]:
    """Run one robot tool. Never raises; returns ``{"ok", "say", "data"}``.

    ``timeout_s`` bounds all network work of this call together.
    """
    handler = _HANDLERS.get(tool) if isinstance(tool, str) else None
    if handler is None:
        return _fail("I don't know how to do that.", error="unknown_tool")
    if not isinstance(args, dict):
        return _fail("I didn't understand that request.", error="bad_arguments")
    try:
        return handler(args, _Deadline(float(timeout_s)))
    except _ToolError as exc:
        return _fail(exc.say, **exc.data)
    except Exception as exc:  # noqa: BLE001 - a tool failure must never silence a voice turn
        print(f"[stackchan_robot] {tool} crashed: {type(exc).__name__}", file=sys.stderr)
        return _fail("Something went wrong with that.", error="internal")
