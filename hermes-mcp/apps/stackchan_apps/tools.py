"""Voice-facing focus-timer tools: one entry point, ``call(tool, args)``, which never raises.

Four tools over ``focus_timer.FocusTimer`` (the same state the dashboard shows):

* ``focus_timer_start(minutes, label?)``  start, or restart, a countdown of 1 to 180 minutes
* ``focus_timer_stop()``                  stop the running countdown
* ``focus_timer_status()``                what is running and how long is left
* ``focus_timer_extend(minutes)``         add minutes to the running countdown

Each returns ``{"ok": bool, "say": str, "data": dict}``. ``say`` is a plain sentence the model can speak
as it is or reword; ``data`` stays in the Python API (the MCP server shows the model ``ok`` and ``say``).
Arguments come from untrusted model output: they are validated in ``focus_timer`` and a refusal is
spoken, not raised. Configuration is one variable, ``STACKCHAN_FOCUS_TIMER_FILE``.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from . import focus_timer as ft

log = logging.getLogger("stackchan_apps")
SOURCE = "voice"

TOOLS: dict[str, dict[str, Any]] = {
    "focus_timer_start": {
        "description": (
            f"Start a focus timer (a countdown) for the given whole minutes, {ft.MIN_MINUTES} to {ft.MAX_MINUTES}, "
            "with an optional short label for what the user is working on. It replaces a timer that is "
            "already running. The user sees the same timer on their phone, and the robot says so when it ends."
        ),
    },
    "focus_timer_stop": {
        "description": "Stop the running focus timer (the user said stop, cancel or end the timer).",
    },
    "focus_timer_status": {
        "description": "Say whether a focus timer is running and how much time is left. Call it whenever the user "
                       "asks about their timer or how long is left; never guess.",
    },
    "focus_timer_extend": {
        "description": f"Add whole minutes ({ft.MIN_MINUTES} to {ft.MAX_MINUTES}) to the running focus timer.",
    },
}


def spoken_duration(seconds: float) -> str:
    """Time as a person says it: 'about 12 minutes', 'under a minute', '1 hour 5 minutes'."""
    secs = max(0, int(seconds))
    if secs < 45:
        return "under a minute"
    mins = round(secs / 60)
    if mins < 60:
        return f"{mins} minute{'s' if mins != 1 else ''}"
    hours, rest = divmod(mins, 60)
    parts = [f"{hours} hour{'s' if hours != 1 else ''}"]
    if rest:
        parts.append(f"{rest} minute{'s' if rest != 1 else ''}")
    return " ".join(parts)


def _named(v: dict[str, Any]) -> str:
    return f" for {v['label']}" if v["label"] else ""


def _start(args: dict[str, Any], timer: ft.FocusTimer) -> tuple[str, dict]:
    v = timer.start(args.get("minutes"), args.get("label"), SOURCE)
    note = " It replaced the timer that was running." if v["replaced"] else ""
    return f"Timer started{_named(v)}: {spoken_duration(v['duration_s'])}.{note}", v


def _stop(args: dict[str, Any], timer: ft.FocusTimer) -> tuple[str, dict]:
    v = timer.stop(SOURCE)
    if v["changed"]:
        return f"Timer stopped with {spoken_duration(v['remaining_s'])} left.", v
    return "There's no timer running.", v


def _status(args: dict[str, Any], timer: ft.FocusTimer) -> tuple[str, dict]:
    v = timer.status()
    state = v["state"]
    if state == "running":
        return f"The timer{_named(v)} has about {spoken_duration(v['remaining_s'])} left.", v
    if state == "stopped":
        return f"The timer{_named(v)} is stopped with {spoken_duration(v['remaining_s'])} left on it.", v
    if state == "finished":
        ago = spoken_duration(v["now"] - v["finished_at"])
        return f"The timer{_named(v)} finished, {ago} ago." if ago != "under a minute" \
            else f"The timer{_named(v)} just finished.", v
    return "There's no timer set.", v


def _extend(args: dict[str, Any], timer: ft.FocusTimer) -> tuple[str, dict]:
    v = timer.extend(args.get("minutes"), SOURCE)
    return f"Added time. About {spoken_duration(v['remaining_s'])} left.", v


_HANDLERS: dict[str, Callable[[dict[str, Any], ft.FocusTimer], tuple[str, dict]]] = {
    "focus_timer_start": _start, "focus_timer_stop": _stop,
    "focus_timer_status": _status, "focus_timer_extend": _extend,
}


def call(tool: str, args: dict[str, Any] | None = None, timer: ft.FocusTimer | None = None) -> dict[str, Any]:
    """Run one tool. ``timer`` is for tests; by default the file named by STACKCHAN_FOCUS_TIMER_FILE is used."""
    handler = _HANDLERS.get(tool)
    if handler is None:
        return {"ok": False, "say": "I don't have that timer tool.", "data": {"error": "unknown_tool"}}
    try:
        say, data = handler(args if isinstance(args, dict) else {}, timer or ft.FocusTimer.from_env())
    except ft.TimerError as exc:
        return {"ok": False, "say": exc.say, "data": {"error": exc.code}}
    except Exception:  # noqa: BLE001 - arguments are untrusted; a tool must answer, not crash the server
        log.exception("focus timer tool %s crashed", tool)
        return {"ok": False, "say": "Something went wrong with the timer.", "data": {"error": "internal"}}
    return {"ok": True, "say": say, "data": data}
