"""The Pi dashboard's Apps pane: the focus timer's routes and its expiry watcher, and the Flashcards deck picker.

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

Flashcards: ``stackchan_apps.anki_study`` (the same state file the Anki MCP server and the robot's Settings page use)
holds which deck Jenny studies when the owner names none, and a snapshot of the decks with due counts. The card shows
the selection, the snapshot's age and the decks as a collapsible, searchable tree; a tap selects (POST, auth + CSRF),
"Ask each time" clears. The card polls with the stored revision (204 while nothing changed), so a pick made on the
robot or by voice appears here without redrawing a half-typed search. Its Sync button (POST, auth + CSRF) only leaves a
request in the state file: the Anki server owns the collection, runs the sync within a few seconds and writes the result,
and the card shows "Syncing…" (polling every second) and then "Synced Xs ago" or a short reason. Deck names are the owner's own words: they are
only ever rendered through Jinja autoescape.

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
st = pi_dashboard._import_tools("apps", "stackchan_apps.anki_study")

PRESETS = (5, 15, 25, 50)
EXTEND_MINUTES = 5
WATCH_TICK_S = 1.0
STALE_SNAPSHOT_S = 2 * 3600  # the Anki server refreshes the deck list every 30 minutes; older than this is worth a word
FRESH_FINISH_S = 120.0  # a finished timer older than this does not make a phone beep when the page opens
SAY_TIMEOUT_S = 5.0

router = APIRouter(prefix="/ui/pi/apps", tags=["dashboard-pi-apps"], dependencies=[Depends(dash._verify_dashboard_auth)])

timer = ft.FocusTimer(os.environ.get(ft.ENV_FILE, "/data/state/focus-timer.json"))
study = st.AnkiStudy(os.environ.get(st.ENV_FILE, "/data/state/anki-study.json"))

# The card's sync line by the last sync's result class (anki_study.SYNC_RESULTS), when no request is waiting.
SYNC_ERRORS = {
    "network": "Couldn't reach AnkiWeb. Tried ",
    "auth": "AnkiWeb did not accept the saved login. Run the Anki login script on the Pi. Tried ",
    "refused": "AnkiWeb wants a full upload, which Jenny refuses. Sync once in the Anki app, then try again. Tried ",
    "failed": "The sync did not work. Tried ",
    "busy": "Anki is open in another program on the Pi. Tried ",
}
SYNC_WAITING = {
    "pending": "Syncing…",
    "waiting": "A review is running. It syncs at the review's next sync.",
    "stalled": "Anki on the Pi isn't answering. Is the Hermes gateway running?",
}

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


# --- flashcards: the deck picker ----------------------------------------------------------------------------
def _label(segment: str) -> str:
    """A deck name part as the owner reads it (Anki shows an escaped colon as a colon)."""
    return segment.replace("\\:", ":") or "(unnamed)"


def deck_tree(decks: list[dict[str, Any]], selected: str | None) -> list[dict[str, Any]]:
    """The flat snapshot (``::``-nested names, parents before children) as a tree for the card. Each node has
    ``label``, ``key`` (the lower-cased path, what the search box matches), ``name`` (the full deck name, None for a parent the snapshot lacks, which then cannot be picked),
    ``due``, ``children``, ``selected`` and ``open`` (the picked deck is inside it, so it starts expanded)."""
    top: list[dict[str, Any]] = []
    index: dict[str, dict[str, Any]] = {}
    for deck in decks:
        parts = deck["name"].split("::")
        for depth in range(len(parts)):
            path = "::".join(parts[:depth + 1])
            if path not in index:
                node = {"label": _label(parts[depth]), "key": path.lower(), "name": None, "due": None,
                        "children": [], "selected": False, "open": False}
                index[path] = node
                (index["::".join(parts[:depth])]["children"] if depth else top).append(node)
        node = index[deck["name"]]
        node["name"], node["due"] = deck["name"], deck["due"]
        if deck["name"] == selected:
            node["selected"] = True
            for depth in range(len(parts) - 1):
                index["::".join(parts[:depth + 1])]["open"] = True
    return top


def _selected_parts(name: str) -> tuple[str, str]:
    """(leaf, parent path) of a deck name, for the header line."""
    *parents, leaf = [_label(p) for p in name.split("::")]
    return leaf, " / ".join(parents)


def sync_line(view: dict[str, Any]) -> dict[str, Any]:
    """The Sync control's status: ``kind`` (syncing | ok | error | idle), the words ``before`` an age and ``after`` it,
    and ``age_s`` (whole seconds since the last attempt, None when the line has no age). The page ticks the age."""
    state = view["sync_state"]
    if state in SYNC_WAITING:
        # waiting and stalled show no age: how long ago the last attempt was is not the news
        return {"kind": "syncing" if state == "pending" else "error" if state == "stalled" else "idle",
                "before": SYNC_WAITING[state], "age_s": None, "after": ""}
    age, result = view["sync_age_s"], view["last_sync_result"]
    if age is None:
        return {"kind": "idle", "before": "Not synced yet.", "age_s": None, "after": ""}
    if result == "ok":
        return {"kind": "ok", "before": "Synced ", "age_s": age, "after": ""}
    return {"kind": "error", "before": SYNC_ERRORS.get(result, SYNC_ERRORS["failed"]), "age_s": age, "after": "."}


def _flash_panel(request: Request, view: dict[str, Any], error: str = "") -> HTMLResponse:
    chosen = view["selected_deck"]
    leaf, parents = _selected_parts(chosen) if chosen else ("", "")
    ctx: dict[str, Any] = {"v": view, "error": error, "leaf": leaf, "parents": parents, "sync": sync_line(view),
                           "tree": deck_tree(view["decks"], chosen if view["selected_exists"] else None),
                           "stale_s": STALE_SNAPSHOT_S}
    return dash.templates.TemplateResponse(request, "pi/flashcards.html", ctx, headers={"Cache-Control": "no-store"})


async def _flash_run(request: Request, op: Callable[[], dict[str, Any]]) -> HTMLResponse:
    """Run one picker operation on a thread and render the card; a refusal shows as a message on it."""
    try:
        return _flash_panel(request, await asyncio.to_thread(op))
    except st.StudyError as exc:  # status() is a plain read: it cannot fail the way a write does
        return _flash_panel(request, await asyncio.to_thread(study.status), error=exc.say)


@router.get("/flashcards", response_class=HTMLResponse, include_in_schema=False)
async def flashcards_panel(request: Request, rev: int | None = None, at: int | None = None) -> Any:
    view = await asyncio.to_thread(study.status)
    # 204 only while BOTH the revision and the snapshot time are what the page already shows: a refresh that found the
    # same decks keeps `rev` but moves the time, and the page's "updated N ago" must follow it.
    if rev is not None and rev == view["rev"] and at == int(view["decks_updated_at"]):
        return Response(status_code=204)  # unchanged: the search box and the open groups stay as they are
    return _flash_panel(request, view)


@router.post("/flashcards/select", response_class=HTMLResponse, include_in_schema=False)
async def flashcards_select(request: Request, deck: str = Form("")) -> Any:
    return await _flash_run(request, lambda: study.select(deck, "phone"))


@router.post("/flashcards/sync", response_class=HTMLResponse, include_in_schema=False)
async def flashcards_sync(request: Request) -> Any:
    """The Sync button: ask the Anki server (which owns the collection) for a sync. Answers at once with the card in
    its "Syncing…" state; the card's poll shows the result. A second press while one is waiting is the same request."""
    return await _flash_run(request, lambda: study.request_sync("phone"))


@router.post("/flashcards/clear", response_class=HTMLResponse, include_in_schema=False)
async def flashcards_clear(request: Request) -> Any:
    return await _flash_run(request, lambda: study.clear("phone"))
