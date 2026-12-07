"""The Pi dashboard's Apps pane (bridge/pi_apps.py): the focus-timer panel, its routes (auth, CSRF, errors),
phone/voice sync, the expiry watcher (fires once, also across a restart) and the page's mobile contract.

Reuses the fixtures of test_dashboard_pi.py (the real app, the Pi profile, a fake xiaozhi admin).
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
import threading

import pytest
import requests

from bridge import pi_apps
from tests.test_dashboard_pi import (  # noqa: F401  (fixtures)
    AUTH, Page, bridge_app, client, dash, env, hermes, stack, tc,
)

ft = pi_apps.ft
PANEL = "/ui/pi/apps/focus-timer"


class Clock:
    def __init__(self, now: float = 2_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(env, monkeypatch):
    c = Clock()
    monkeypatch.setattr(pi_apps, "timer", ft.FocusTimer(env / "state" / "focus-timer.json", c))
    return c


@pytest.fixture
def page(client, clock):
    return Page(client)


def stored(env) -> dict:
    return json.loads((env / "state" / "focus-timer.json").read_text())


def voice(tool: str, **args) -> dict:
    """What Hermes does: the MCP tool library on the same state file (a second FocusTimer, as in another process)."""
    tools = pi_apps.pi_dashboard._import_tools("apps", "stackchan_apps.tools")
    return tools.call(tool, args, pi_apps.ft.FocusTimer(pi_apps.timer.path, pi_apps.timer._clock))


# --- auth and CSRF ---------------------------------------------------------------------------------------
def test_the_panel_and_every_action_need_the_login(env):
    anonymous = tc()
    assert anonymous.get(PANEL).status_code == 401
    for action in ("start", "stop", "extend"):
        assert anonymous.post(f"{PANEL}/{action}", data={"minutes": "5"}).status_code in (401, 403), action
    assert tc((AUTH[0], "wrong password!!")).get(PANEL).status_code == 401


def test_every_action_needs_the_csrf_token_and_a_refused_one_changes_nothing(client, page, env):
    for action in ("start", "stop", "extend"):
        r = client.post(f"{PANEL}/{action}", data={"minutes": "5"})
        assert r.status_code == 403, action
        r = client.post(f"{PANEL}/{action}", data={"minutes": "5"}, headers={"X-CSRF-Token": "forged"})
        assert r.status_code == 403, action
    assert not (env / "state" / "focus-timer.json").exists()
    assert page.post(f"{PANEL}/start", minutes="5").status_code == 200  # the right token works


# --- the page ----------------------------------------------------------------------------------------------
def test_the_page_has_an_apps_tab_holding_the_focus_timer(page):
    html = page.html
    assert re.findall(r'data-tab="(\w+)"', html) == ["robot", "camera", "apps", "memory", "system"]
    for name in ("robot", "camera", "apps", "memory", "system"):
        assert f'id="panel-{name}"' in html
    apps = html[html.index('id="panel-apps"'):html.index('id="panel-memory"')]
    assert 'hx-get="/ui/pi/apps/focus-timer"' in apps and "ft-alert-toggle" in apps
    assert 'id="timer-chip"' in html  # the header chip the panel updates out of band
    assert 'name="csrf-token"' in html and "X-CSRF-Token" in html  # htmx POSTs carry the token


def test_mobile_layout_contract_of_the_page(page):
    """What can be checked without a browser: the viewport, the 44px touch floor, the phone-first tab bar,
    no fixed-width layout that could scroll sideways at 375px, and no unsafely small form text."""
    html = page.html
    assert 'name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"' in html
    style = html[html.index("<style>"):html.index("</style>")]
    assert "min-height: 2.75rem" in style and "font-size: 1rem" in style      # 44px targets, 16px inputs
    assert ".tabbar { position: fixed" in style and "env(safe-area-inset-bottom)" in style
    assert "@media (min-width: 640px)" in style and "prefers-reduced-motion" in style
    declarations = re.sub(r"@media\s*\([^)]*\)", "", style)  # the breakpoints themselves are not widths
    for px in re.findall(r"(?<![\w-])(?:width|min-width)\s*:\s*(\d+)px", declarations):
        assert int(px) <= 375, px  # no px width that exceeds a 375px phone
    for form in ("pi/focus_timer.html", "pi/robot.html"):
        src = (bridge_app.Path(bridge_app.__file__).parent / "bridge" / "templates" / form).read_text()
        assert not re.search(r"\bw-(?:[5-9]\d|\d{3,})\b", src), form  # no fixed w-NN inputs wider than a phone column
    assert "overflow-x: hidden" in style


def test_the_panel_markup_has_phone_sized_controls(client, clock):
    idle = client.get(PANEL).text
    assert re.findall(r'name="minutes" value="(\d+)"', idle) == ["5", "15", "25", "50"]
    assert 'type="number" name="minutes" min="1" max="180"' in idle and 'inputmode="numeric"' in idle
    assert "ft-btn" in idle and "ft-input" in idle
    assert "Ready" in idle and "00:00" in idle and "start a 25 minute focus timer" in idle  # an empty state that teaches


# --- the panel and the actions -------------------------------------------------------------------------------
def test_start_from_the_phone_runs_the_shared_timer(page, env):
    r = page.post(f"{PANEL}/start", minutes="25", label="Quarterly report")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert (stored(env)["state"], stored(env)["duration_s"], stored(env)["source"]) == ("running", 1500, "phone")
    assert 'data-state="running"' in r.text and "Running" in r.text and "25:00" in r.text
    assert 'data-remaining-ms="1500000"' in r.text and "Quarterly report" in r.text
    assert "Stop" in r.text and "+5 min" in r.text
    assert 'hx-get="/ui/pi/apps/focus-timer?rev=1"' in r.text
    chip = r.text[r.text.index('id="timer-chip"'):]
    assert 'data-chip="running"' in chip and "25:00" in chip and 'hx-swap-oob="true"' in chip


def test_the_label_is_escaped(page):
    r = page.post(f"{PANEL}/start", minutes="5", label="<script>alert(1)</script>")
    assert "<script>alert(1)" not in r.text and "&lt;script&gt;alert(1)" in r.text


@pytest.mark.parametrize("minutes,fragment", [
    ("0", "1 to 180"), ("181", "1 to 180"), ("-3", "catch how many"), ("abc", "catch how many"), ("", "catch how many"),
    ("2.5", "catch how many"), ("9" * 40, "catch how many")])
def test_bad_lengths_are_refused_on_the_panel_and_change_nothing(page, env, minutes, fragment):
    r = page.post(f"{PANEL}/start", minutes=minutes)
    assert r.status_code == 200 and 'data-field="error"' in r.text and fragment in r.text
    assert 'data-state="idle"' in r.text and not (env / "state" / "focus-timer.json").exists()


def test_a_label_that_is_too_long_is_refused(page, env):
    r = page.post(f"{PANEL}/start", minutes="5", label="x" * 41)
    assert "under 40 characters" in r.text and not (env / "state" / "focus-timer.json").exists()


def test_stop_keeps_the_time_left_and_offers_to_start_again(page, env, clock):
    page.post(f"{PANEL}/start", minutes="10")
    clock.now += 150
    r = page.post(f"{PANEL}/stop")
    assert stored(env)["state"] == "stopped" and stored(env)["source"] == "phone"
    assert 'data-state="stopped"' in r.text and "Stopped" in r.text and "07:30" in r.text
    assert "Start again, 10 min" in r.text and "data-remaining-ms" not in r.text and 'data-chip' not in r.text


def test_extend_adds_minutes_and_a_refusal_keeps_the_panel(page, env, clock):
    r = page.post(f"{PANEL}/extend", minutes="5")
    assert "no timer running" in r.text and 'data-state="idle"' in r.text
    page.post(f"{PANEL}/start", minutes="10")
    r = page.post(f"{PANEL}/extend", minutes="5")
    assert stored(env)["duration_s"] == 900 and "15:00" in r.text
    assert page.post(f"{PANEL}/extend").status_code == 200 and stored(env)["duration_s"] == 1200  # default +5
    r = page.post(f"{PANEL}/extend", minutes="170")
    assert "180 minutes" in r.text and 'data-state="running"' in r.text and stored(env)["duration_s"] == 1200


def test_an_hour_or_more_shows_hours(page):
    assert "2:05:00" in page.post(f"{PANEL}/start", minutes="125").text


# --- syncing with the robot (voice) ---------------------------------------------------------------------------
def test_a_change_by_voice_changes_the_panel_and_its_revision(page, env):
    page.post(f"{PANEL}/start", minutes="25")
    rev = stored(env)["rev"]
    assert page.client.get(f"{PANEL}?rev={rev}").status_code == 204  # nothing changed: the page is left alone
    res = voice("focus_timer_stop")
    assert res["ok"] and "stopped" in res["say"]
    r = page.client.get(f"{PANEL}?rev={rev}")
    assert r.status_code == 200 and 'data-state="stopped"' in r.text and "set by voice" in r.text
    stored_rev = stored(env)["rev"]
    assert stored_rev > rev and page.client.get(f"{PANEL}?rev={stored_rev}").status_code == 204


def test_the_phone_sees_a_voice_started_timer_and_voice_sees_the_phones(page, env):
    voice("focus_timer_start", minutes=40, label="reading")
    html = page.client.get(PANEL).text
    assert 'data-state="running"' in html and "reading" in html and "40:00" in html and "set by voice" in html
    page.post(f"{PANEL}/extend", minutes="5")
    assert "about 45 minutes" in voice("focus_timer_status")["say"]


def test_phone_and_voice_acting_at_once_never_corrupt_the_state(page, env):
    page.post(f"{PANEL}/start", minutes="60")
    errors = []

    def phone():
        try:
            for _ in range(5):
                pi_apps.timer.extend(1, "phone")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def robot():
        try:
            for _ in range(5):
                voice("focus_timer_extend", minutes=1)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=f) for f in (phone, robot, phone, robot)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and stored(env)["duration_s"] == (60 + 20) * 60


# --- finished timers -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("outcome,words", [
    ("pending", "Telling the robot"), ("spoken", "said it out loud"), ("robot_offline", "asleep"),
    ("stale", "dashboard was off"), ("error", "could not be reached")])
def test_a_finished_timer_says_what_the_robot_did(page, env, clock, outcome, words):
    page.post(f"{PANEL}/start", minutes="1", label="essay")
    clock.now += 61
    if outcome != "pending":
        got = pi_apps.timer.claim_expiry()
        pi_apps.timer.record_announce(got["finished_at"], outcome)
    html = page.client.get(PANEL).text
    assert 'data-state="finished"' in html and "Time's up" in html and "00:00" in html and words in html
    assert "data-fresh" in html and "Start again, 1 min" in html
    chip = html[html.index('id="timer-chip"'):]
    assert 'data-chip="finished"' in chip and "Done" in chip


def test_an_old_finished_timer_does_not_ask_the_phone_to_ring(page, clock):
    page.post(f"{PANEL}/start", minutes="1")
    clock.now += 60 + pi_apps.FRESH_FINISH_S + 5
    html = page.client.get(PANEL).text
    assert 'data-state="finished"' in html and "data-fresh" not in html


def test_the_countdown_reaching_zero_is_seen_without_the_watcher(page, clock):
    page.post(f"{PANEL}/start", minutes="1")
    clock.now += 59
    assert 'data-state="running"' in page.client.get(PANEL).text
    clock.now += 2
    assert 'data-state="finished"' in page.client.get(PANEL).text


def test_unreadable_storage_shows_a_message_not_a_crash(page, monkeypatch):
    def broken(*a, **k):
        raise ft.TimerError("storage", "I can't reach the timer's storage right now.")
    monkeypatch.setattr(pi_apps.timer, "status", broken)
    monkeypatch.setattr(pi_apps.timer, "stop", broken)
    r = page.client.get(PANEL)
    assert r.status_code == 200 and "storage" in r.text and "Unavailable" in r.text and 'hx-trigger="every 3s"' in r.text
    r = page.post(f"{PANEL}/stop")  # the refusal and the re-read both fail
    assert r.status_code == 200 and "Unavailable" in r.text


def test_a_refusal_when_only_the_follow_up_read_works_still_renders(page, monkeypatch):
    monkeypatch.setattr(pi_apps.timer, "start", lambda *a: (_ for _ in ()).throw(ft.TimerError("busy", "The timer is busy.")))
    r = page.post(f"{PANEL}/start", minutes="5")
    assert "The timer is busy." in r.text and 'data-state="idle"' in r.text


# --- spoken line and the announcement -------------------------------------------------------------------------
def view(**kw):
    base = {"label": "", "duration_s": 1500, "finished_at": 100.0, "now": 101.0}
    return {**base, **kw}


def test_spoken_line():
    assert pi_apps.spoken_line(view()) == "Your 25 minute focus timer is done."
    assert pi_apps.spoken_line(view(duration_s=60)) == "Your 1 minute focus timer is done."
    assert pi_apps.spoken_line(view(label="the essay")) == "Your focus timer for the essay is done."


def test_announce_says_it_when_the_robot_is_connected(stack):
    assert pi_apps.announce_expiry(view()) == "spoken"
    assert stack.calls == [("/xiaozhi/admin/say", {"text": "Your 25 minute focus timer is done."})]


def test_announce_when_the_robot_is_idle_is_robot_offline(stack):
    stack.online = False  # xiaozhi's socket opens on the wake word only: no connection, 503
    assert pi_apps.announce_expiry(view()) == "robot_offline"


def test_announce_failures(stack, monkeypatch):
    monkeypatch.setattr(pi_apps.pi_dashboard, "_admin", lambda: ("", {}))
    assert pi_apps.announce_expiry(view()) == "error"
    monkeypatch.undo()
    monkeypatch.setenv("DOTTY_ADMIN_URL", f"http://127.0.0.1:{stack.port}")
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", "wrong-token-wrong-token-wrong-token")
    assert pi_apps.announce_expiry(view()) == "error"  # 401
    monkeypatch.setenv("DOTTY_ADMIN_URL", "http://127.0.0.1:9")  # nothing listens
    assert pi_apps.announce_expiry(view()) == "error"


def test_announce_with_an_unreadable_answer(stack, monkeypatch):
    class Reply:
        status_code = 200

        def json(self):
            raise ValueError("not json")
    monkeypatch.setattr(pi_apps.requests, "post", lambda *a, **k: Reply())
    assert pi_apps.announce_expiry(view()) == "error"
    monkeypatch.setattr(pi_apps.requests, "post", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError()))
    assert pi_apps.announce_expiry(view()) == "error"


def test_a_timer_that_ended_long_ago_is_not_spoken(stack):
    assert pi_apps.announce_expiry(view(now=100.0 + ft.STALE_ANNOUNCE_S + 1)) == "stale"
    assert stack.calls == []


# --- the watcher: once, also across a restart ---------------------------------------------------------------------
def run(coro):
    return asyncio.run(coro)


def test_nothing_due_means_nothing_announced(env, clock):
    spoken = []
    assert run(pi_apps.expire_once(spoken.append)) is False and spoken == []
    pi_apps.timer.start(5)
    assert run(pi_apps.expire_once(spoken.append)) is False and spoken == []


def test_a_finished_timer_is_announced_once_and_its_outcome_recorded(env, clock, stack):
    pi_apps.timer.start(1, "essay")
    clock.now += 61
    assert run(pi_apps.expire_once()) is True
    assert [c[1]["text"] for c in stack.calls] == ["Your focus timer for essay is done."]
    assert stored(env)["announce"] == "spoken"
    assert run(pi_apps.expire_once()) is False and len(stack.calls) == 1


def test_the_robot_being_idle_is_recorded_not_faked(env, clock, stack):
    stack.online = False
    pi_apps.timer.start(1)
    clock.now += 61
    assert run(pi_apps.expire_once()) is True
    assert stored(env)["announce"] == "robot_offline"
    assert run(pi_apps.expire_once()) is False and len(stack.calls) == 1  # no retry loop that could talk over a chat


def test_two_watchers_racing_announce_exactly_once(env, clock, stack):
    pi_apps.timer.start(1)
    clock.now += 61

    async def race():
        return await asyncio.gather(*[pi_apps.expire_once() for _ in range(8)])

    results = run(race())
    assert results.count(True) == 1 and len(stack.calls) == 1


def test_a_restart_does_not_announce_the_same_timer_again(env, clock, stack, monkeypatch):
    pi_apps.timer.start(1)
    clock.now += 61
    assert run(pi_apps.expire_once()) is True
    monkeypatch.setattr(pi_apps, "timer", ft.FocusTimer(env / "state" / "focus-timer.json", clock))  # a new process
    assert run(pi_apps.expire_once()) is False and len(stack.calls) == 1


def test_a_timer_that_ended_while_the_dashboard_was_down_is_announced_once_after_it_comes_back(env, clock, stack, monkeypatch):
    pi_apps.timer.start(1)  # the dashboard goes down here
    clock.now += 61 + 60  # a couple of minutes late: worth saying
    monkeypatch.setattr(pi_apps, "timer", ft.FocusTimer(env / "state" / "focus-timer.json", clock))
    assert run(pi_apps.expire_once()) is True and len(stack.calls) == 1
    assert run(pi_apps.expire_once()) is False


def test_a_timer_that_ended_hours_ago_is_recorded_stale_and_silent(env, clock, stack):
    pi_apps.timer.start(1)
    clock.now += 3 * 3600
    assert run(pi_apps.expire_once()) is True
    assert stored(env)["announce"] == "stale" and stack.calls == []


def test_a_crashing_announcement_is_recorded_as_an_error_and_never_repeats(env, clock):
    pi_apps.timer.start(1)
    clock.now += 61

    def boom(_view):
        raise RuntimeError("tts down")

    assert run(pi_apps.expire_once(boom)) is True
    assert stored(env)["announce"] == "error" and run(pi_apps.expire_once(boom)) is False


def test_the_watcher_survives_errors_and_stops_when_cancelled(monkeypatch):
    seen = []

    async def flaky():
        seen.append(len(seen))
        if len(seen) == 1:
            raise ft.TimerError("storage", "no")
        if len(seen) == 2:
            raise RuntimeError("boom")
        return False

    monkeypatch.setattr(pi_apps, "expire_once", flaky)

    async def go():
        task = asyncio.create_task(pi_apps.watch_focus_timer(tick=0.01))
        for _ in range(100):
            if len(seen) >= 4:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(go())
    assert len(seen) >= 4  # kept going after the storage error and the crash


def test_the_app_runs_the_watcher_for_its_lifetime_on_the_pi_profile(monkeypatch):
    started = []

    async def fake_watch():
        started.append("on")
        await asyncio.sleep(3600)

    monkeypatch.setattr(bridge_app, "PI_PROFILE", True)
    monkeypatch.setattr(bridge_app, "_pi_apps", type("M", (), {"watch_focus_timer": staticmethod(fake_watch)}), raising=False)
    monkeypatch.setattr(bridge_app, "_STARTUP_RESYNC", False)

    async def go():
        async with bridge_app.lifespan(bridge_app.app):
            await asyncio.sleep(0.05)
            assert started == ["on"]
            task = next(t for t in asyncio.all_tasks() if t.get_name() == "focus-timer-watcher")
        await asyncio.sleep(0)
        assert task.cancelled() or task.done()

    run(go())
    monkeypatch.setattr(bridge_app, "PI_PROFILE", False)
    started.clear()
    run(go_without(bridge_app))
    assert started == []


async def go_without(app_module):
    async with app_module.lifespan(app_module.app):
        await asyncio.sleep(0.02)
        assert not any(t.get_name() == "focus-timer-watcher" for t in asyncio.all_tasks())


def test_bridge_mounts_the_apps_router_when_loaded_on_the_pi_profile(env, monkeypatch):
    """Load bridge.py itself with DOTTY_DASHBOARD_PROFILE=pi: the Apps routes are served from it."""
    from fastapi.testclient import TestClient
    for k, v in {"DOTTY_DASHBOARD_PROFILE": "pi", "DOTTY_DASHBOARD_USER": "owner",
                 "DOTTY_DASHBOARD_PASS": "correct horse battery"}.items():
        monkeypatch.setenv(k, v)
    saved_state, saved_modules = dict(dash._state), dict(sys.modules)
    try:
        sys.modules.pop("bridge.pi_profile", None)
        spec = importlib.util.spec_from_file_location("bridge_app_pi_apps", bridge_app.Path(bridge_app.__file__))
        module = importlib.util.module_from_spec(spec)
        sys.modules["bridge_app_pi_apps"] = module
        spec.loader.exec_module(module)
        client = TestClient(module.app)
        client.auth = AUTH
        reply = client.get(PANEL)
        assert reply.status_code == 200 and 'id="focus-timer"' in reply.text
    finally:
        dash._state.clear()
        dash._state.update(saved_state)
        for name in set(sys.modules) - set(saved_modules):
            sys.modules.pop(name, None)
        sys.modules.update(saved_modules)


def test_the_stylesheet_integrity_hash_in_both_pages_matches_the_built_file():
    """A stale SRI hash makes the browser refuse the whole stylesheet (an unstyled dashboard): rebuild CSS, then update both."""
    import base64
    import hashlib
    root = bridge_app.Path(bridge_app.__file__).parent / "bridge"
    digest = "sha384-" + base64.b64encode(hashlib.sha384((root / "static" / "tailwind.min.css").read_bytes()).digest()).decode()
    for page in ("dashboard.html", "dashboard_pi.html"):
        assert digest in (root / "templates" / page).read_text(), page
