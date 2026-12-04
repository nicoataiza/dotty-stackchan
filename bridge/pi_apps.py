"""The Pi dashboard's Apps pane: the focus timer's routes and its expiry watcher.

The state itself is ``stackchan_apps.focus_timer`` (``hermes-mcp/apps``), one JSON file in the state
directory shared with the Hermes host, so a tap on the phone and "stop the timer" to the robot change the
same timer. This module only renders it and lets the phone change it.

* Phone sync: the panel polls ``GET /ui/pi/apps/focus-timer?rev=N`` every second. The server answers 204
  while the stored revision is still N, so the page is only re-swapped when something changed (a tap, a
  spoken command, the end of the countdown) and the countdown itself ticks in the browser from the time left
  the server sent. Polling beat SSE here: htmx has no built-in SSE reconnect for this, the state lives in a
  file (a server stream would poll it anyway), and a 204 per second is a few hundred bytes on the LAN.
* Expiry: ``watch_focus_timer`` runs as one task in this process (started from ``bridge.py``'s lifespan on
  the Pi profile). It claims the finished timer once (``FocusTimer.claim_expiry``), has the robot say so over
  the admin ``say`` route, and records the outcome. The phone shows the same moment from the same state, so
  the two cannot disagree. The robot can only be told while it is in a conversation: xiaozhi's WebSocket
  opens on the wake word and closes afterwards, and ``say`` answers 503 with no connection; the outcome is
  then ``robot_offline`` and the phone says so.

Everything sits behind the dashboard's Basic auth, and every POST behind its CSRF check. Blocking work (file
lock, HTTP) runs on a thread. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Callable

import requests
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response

from bridge import dashboard as dash
from bridge import pi_dashboard

log = logging.getLogger("pi-apps")

ft = pi_dashboard._import_tools("apps", "stackchan_apps.focus_timer")

PRESETS = (5, 15, 25, 50)
EXTEND_MINUTES = 5
WATCH_TICK_S = 1.0
FRESH_FINISH_S = 120.0  # a finished timer older than this does not make a phone beep when the page opens
SAY_TIMEOUT_S = 5.0

router = APIRouter(prefix="/ui/pi/apps", tags=["dashboard-pi-apps"], dependencies=[Depends(dash._verify_dashboard_auth)])

timer = ft.FocusTimer(os.environ.get(ft.ENV_FILE, "/data/state/focus-timer.json"))

# What the phone says about the robot's part in a finished timer, by recorded outcome.
ANNOUNCE_TEXT = {
    "pending": "Telling the robot...", "claimed": "Telling the robot...",
    "spoken": "The robot said it out loud.",
    "robot_offline": "The robot is asleep, so it could not say it. Wake it to talk to it.",
    "stale": "It ended while the dashboard was off, so the robot was not told.",
    "error": "The robot could not be reached.",
    "none": "",
}


def spoken_line(view: dict[str, Any]) -> str:
    """What the robot says when the timer runs out."""
    if view["label"]:
        return f"Your focus timer for {view['label']} is done."
    return f"Your {view['duration_s'] // 60} minute focus timer is done."


def announce_expiry(view: dict[str, Any]) -> str:
    """Have the robot say the timer is done; returns the outcome ``record_announce`` stores. Blocking."""
    if view["now"] - view["finished_at"] > ft.STALE_ANNOUNCE_S:
        return "stale"
    url, headers = pi_dashboard._admin()
    if not url:
        return "error"
    try:
        resp = requests.post(f"{url}/xiaozhi/admin/say", json={"text": spoken_line(view)},
                             headers=headers, timeout=SAY_TIMEOUT_S)
    except requests.RequestException:
        return "error"
    if resp.status_code == 503:  # no device connected: the robot is idle, its socket is closed
        return "robot_offline"
    try:
        return "spoken" if resp.status_code == 200 and resp.json().get("ok") is True else "error"
    except ValueError:
        return "error"


async def expire_once(announce: Callable[[dict], str] = announce_expiry) -> bool:
    """Claim and announce a finished timer if one is due. True when this call announced it."""
    claimed = await asyncio.to_thread(timer.claim_expiry)
    if claimed is None:
        return False
    try:
        outcome = await asyncio.to_thread(announce, claimed)
    except Exception:  # noqa: BLE001 - the outcome is recorded, the watcher keeps running
        log.exception("focus timer announcement failed")
        outcome = "error"
    await asyncio.to_thread(timer.record_announce, claimed["finished_at"], outcome)
    log.info("focus timer finished (%s)", outcome)
    return True


async def watch_focus_timer(tick: float = WATCH_TICK_S) -> None:
    """Run forever (cancelled at shutdown): the one place a timer's end is detected and announced."""
    while True:
        try:
            await expire_once()
        except ft.TimerError:
            log.warning("focus timer storage unavailable; retrying")
        except Exception:  # noqa: BLE001
            log.exception("focus timer watcher error")
        await asyncio.sleep(tick)


# --- the panel ------------------------------------------------------------------------------------
def _panel(request: Request, view: dict[str, Any] | None, error: str = "") -> HTMLResponse:
    ctx: dict[str, Any] = {"v": view, "error": error, "presets": PRESETS, "extend": EXTEND_MINUTES,
                           "max_minutes": ft.MAX_MINUTES, "label_max": ft.LABEL_MAX}
    if view is not None:
        ctx["fresh"] = view["state"] == "finished" and view["now"] - view["finished_at"] <= FRESH_FINISH_S
        ctx["announce_text"] = ANNOUNCE_TEXT.get(view["announce"], "")
        ctx["repeat_minutes"] = view["duration_s"] // 60
    return dash.templates.TemplateResponse(request, "pi/focus_timer.html", ctx, headers={"Cache-Control": "no-store"})


async def _run(request: Request, op: Callable[[], dict[str, Any]]) -> HTMLResponse:
    """Run one timer operation on a thread and render the panel; a refusal shows as a message on the panel."""
    try:
        return _panel(request, await asyncio.to_thread(op))
    except ft.TimerError as exc:
        try:
            return _panel(request, await asyncio.to_thread(timer.status), error=exc.say)
        except ft.TimerError:
            return _panel(request, None, error=exc.say)


@router.get("/focus-timer", response_class=HTMLResponse, include_in_schema=False)
async def focus_timer_panel(request: Request, rev: int | None = None) -> Any:
    try:
        view = await asyncio.to_thread(timer.status)
    except ft.TimerError as exc:
        return _panel(request, None, error=exc.say)
    if rev is not None and rev == view["rev"]:
        return Response(status_code=204)  # unchanged: htmx leaves the panel (and a half-typed form) alone
    return _panel(request, view)


@router.post("/focus-timer/start", response_class=HTMLResponse, include_in_schema=False)
async def focus_timer_start(request: Request, minutes: str = Form(""), label: str = Form("")) -> Any:
    return await _run(request, lambda: timer.start(minutes, label, "phone"))


@router.post("/focus-timer/stop", response_class=HTMLResponse, include_in_schema=False)
async def focus_timer_stop(request: Request) -> Any:
    return await _run(request, lambda: timer.stop("phone"))


@router.post("/focus-timer/extend", response_class=HTMLResponse, include_in_schema=False)
async def focus_timer_extend(request: Request, minutes: str = Form(str(EXTEND_MINUTES))) -> Any:
    return await _run(request, lambda: timer.extend(minutes, "phone"))
