"""GET /xiaozhi/apps/focus-timer (custom-providers/xiaozhi-patches/http_server.py): the robot's read-only view of
the focus timer. States, missing/corrupt files, the Device-Id gate, no leakage, parity with FocusTimer, and the
property that matters for the root-owned xiaozhi container: it never writes into the state directory.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import asyncio
import importlib.util as ilu
import json
import os
import pathlib
import stat
import types
import sys
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from multidict import CIMultiDict
from aiohttp.test_utils import TestClient, TestServer

from bridge import pi_apps

ft = pi_apps.ft
ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER_PY = ROOT / "custom-providers" / "xiaozhi-patches" / "http_server.py"
for _n in ("config", "config.logger", "core", "core.api", "core.api.ota_handler", "core.api.vision_handler",
           "core.portal_bridge", "core.utils"):
    sys.modules.setdefault(_n, MagicMock())
_dc_spec = ilu.spec_from_file_location("core.utils.device_command", ROOT / "custom-providers" / "xiaozhi-patches" / "device_command.py")
_dc = ilu.module_from_spec(_dc_spec)
_dc_spec.loader.exec_module(_dc)
sys.modules["core.utils"].device_command = _dc
sys.modules["core.utils.device_command"] = _dc
_ra_spec = ilu.spec_from_file_location("core.api.robot_apps", ROOT / "custom-providers" / "xiaozhi-patches" / "robot_apps.py")
ra = ilu.module_from_spec(_ra_spec)
_ra_spec.loader.exec_module(ra)
sys.modules["core.api.robot_apps"] = ra   # the real one: http_server imports its names at load
_spec = ilu.spec_from_file_location("http_server_focus_under_test", SERVER_PY)
hs = ilu.module_from_spec(_spec)
_spec.loader.exec_module(hs)

ROUTE = "/xiaozhi/apps/focus-timer"
MAC = {"Device-Id": "aa:bb:cc:dd:ee:ff"}
KEYS = {"state", "remaining_s", "duration_s", "rev", "id", "label", "finished_ago_s"}
NOW = 2_000_000.0


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def state(tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    return d / "focus-timer.json"


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def timer(state, clock):
    return ft.FocusTimer(state, clock)


def make_server(auth=None):
    cfg = {"server": {"ip": "0.0.0.0", "http_port": 8003}}
    if auth is not None:
        cfg["server"]["auth"] = auth
    return hs.SimpleHttpServer(cfg)


def call(state, headers=MAC, auth=None, env_path=True, monkeypatch=None):
    """GET the route through a real aiohttp app wrapped in the real admin-auth middleware."""
    async def go():
        app = web.Application(middlewares=[hs._dotty_admin_auth_middleware])
        app.add_routes([web.get(ROUTE, make_server(auth)._dotty_focus_timer)])
        async with TestClient(TestServer(app)) as c:
            r = await c.get(ROUTE, headers=headers)
            return r.status, dict(r.headers), await r.json()
    return asyncio.run(go())


@pytest.fixture
def env(monkeypatch, state):
    monkeypatch.setenv("STACKCHAN_FOCUS_TIMER_FILE", str(state))
    monkeypatch.setattr(hs._time, "time", lambda: NOW)
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", "s3cret-admin")   # the admin token must NOT be needed here
    return state


# --- states -------------------------------------------------------------------------------------------------

def test_idle_when_no_file(env, state):
    status, headers, body = call(state)
    assert status == 200 and body == {"state": "idle", "remaining_s": 0, "duration_s": 0, "rev": 0, "id": 0, "label": "",
                                      "finished_ago_s": 0}
    assert headers["Cache-Control"] == "no-store"


def test_running_reports_remaining_duration_label_rev(env, state, timer):
    timer.start(25, "write report")
    status, _, body = call(state)
    assert status == 200
    assert body == {"state": "running", "remaining_s": 1500, "duration_s": 1500, "rev": 1, "id": int(NOW),
                    "label": "write report", "finished_ago_s": 0}


def test_running_counts_down_with_the_clock(env, state, timer, monkeypatch):
    timer.start(25)
    monkeypatch.setattr(hs._time, "time", lambda: NOW + 100.5)
    assert call(state)[2]["remaining_s"] == 1400   # ceil(1399.5): 0 only when really over


def test_stopped_keeps_time_left(env, state, timer, clock):
    timer.start(10)
    clock.now += 60
    timer.stop()
    body = call(state)[2]
    assert (body["state"], body["remaining_s"], body["duration_s"]) == ("stopped", 540, 600)


def test_finished_reports_how_long_ago(env, state, timer, clock, monkeypatch):
    timer.start(1)
    clock.now += 61
    timer.status()                                   # the watcher/anyone settles it: finished, rev bumped
    monkeypatch.setattr(hs._time, "time", lambda: clock.now + 30)
    body = call(state)[2]
    assert body["state"] == "finished" and body["remaining_s"] == 0 and body["rev"] == 2
    assert body["finished_ago_s"] == 31              # ended 1 s before the settle, +30 s


def test_expired_running_is_settled_in_memory_without_writing(env, state, timer, monkeypatch):
    timer.start(1)
    before = state.read_bytes()
    monkeypatch.setattr(hs._time, "time", lambda: NOW + 70)
    body = call(state)[2]
    assert (body["state"], body["remaining_s"], body["finished_ago_s"], body["rev"]) == ("finished", 0, 10, 1)
    assert state.read_bytes() == before              # still "running" on disk: the dashboard's watcher owns that


@pytest.mark.parametrize("scenario", ["idle", "running", "stopped", "finished", "expired_running"])
def test_parity_with_FocusTimer_view(env, state, timer, clock, monkeypatch, scenario):
    if scenario != "idle":
        timer.start(5, "x")
    if scenario == "stopped":
        clock.now += 20
        timer.stop()
    if scenario == "finished":
        clock.now += 301
        timer.status()
    now = NOW + (400 if scenario == "expired_running" else 30)
    monkeypatch.setattr(hs._time, "time", lambda: now)
    clock.now = now
    mine = hs._dotty_focus_timer_view(str(state), now)
    ref = timer.status() if scenario != "expired_running" else ft.view(ft._coerce(json.loads(state.read_text())), now)
    for key in ("remaining_s", "duration_s", "label"):
        assert mine[key] == ref[key], key
    assert mine["state"] == (ref["state"] if scenario != "expired_running" else "finished")


def test_id_names_one_timer_and_survives_every_later_save(env, state, timer, clock, monkeypatch):
    """rev moves on each save (settle, claim, record); id must not, or the robot would alert 2-3 times."""
    timer.start(1)
    first = call(state)[2]["id"]
    assert first == int(NOW)
    clock.now += 61
    monkeypatch.setattr(hs._time, "time", lambda: clock.now)
    timer.status()                                   # settle: rev 2
    claimed = timer.claim_expiry()                   # rev 3
    timer.record_announce(claimed["finished_at"], "robot_offline")   # rev 4
    body = call(state)[2]
    assert body["rev"] == 4 and body["id"] == first and body["state"] == "finished"
    clock.now += 5
    timer.start(2)                                   # the next timer is a new identity
    monkeypatch.setattr(hs._time, "time", lambda: clock.now)
    assert call(state)[2]["id"] == int(clock.now) != first


def test_id_is_zero_without_a_start_time_and_bounded(env, state, timer):
    timer.start(5)
    rec = json.loads(state.read_text())
    rec["started_at"] = 0
    state.write_text(json.dumps(rec))
    assert call(state)[2]["id"] == 0
    rec["started_at"] = 9e18
    state.write_text(json.dumps(rec))
    assert 0 <= call(state)[2]["id"] < 2147483647


# --- hostile and broken files: always idle, never an error -------------------------------------------------

BAD = [
    b"", b"not json", b"[]", b"null", b'{"state": "exploding"}', b'{"state": 3}',
    b'{"state":"running","ends_at":"soon","duration_s":60}',
    b'{"state":"running","ends_at":-5,"duration_s":60}',
    b'{"state":"running","ends_at":0,"duration_s":60}',
    b'{"state":"running","ends_at":9e999,"duration_s":60}',          # inf
    b'{"state":"running","ends_at":NaN,"duration_s":60}',
    b'{"state":"running","ends_at":2000100,"duration_s":0}',
    b'{"state":"running","ends_at":2000100,"duration_s":99999}',
    b'{"state":"running","ends_at":2000100,"duration_s":true}',
    b'{"state":"running","ends_at":2000100,"duration_s":60,"rev":-1}',
    b'{"state":"running","ends_at":2000100,"duration_s":60,"label":["x"]}',
    b'{"state":"running","ends_at":2000100,"duration_s":60,"label":"' + b"x" * 41 + b'"}',
    b"\xff\xfe\x00bad utf8",
    b'{"state":"idle","pad":"' + b"a" * 9000 + b'"}',                  # oversized
]


@pytest.mark.parametrize("content", BAD, ids=range(len(BAD)))
def test_bad_file_answers_idle(env, state, content):
    state.write_bytes(content)
    status, _, body = call(state)
    assert status == 200 and body["state"] == "idle" and set(body) == KEYS and body["remaining_s"] == 0


def test_a_directory_or_unreadable_path_answers_idle(env, state):
    state.mkdir()                                    # open() raises IsADirectoryError, an OSError
    assert call(state)[2]["state"] == "idle"


def idle_fast(state):
    import time
    t0 = time.monotonic()
    body = call(state)[2]
    assert time.monotonic() - t0 < 3, "the request stalled"
    assert body["state"] == "idle" and set(body) == KEYS


def test_fifo_at_the_path_answers_idle_without_blocking(env, state):
    os.mkfifo(state)                                 # a plain open() would block forever with no writer
    idle_fast(state)


def test_fifo_with_a_writer_is_still_refused(env, state):
    os.mkfifo(state)
    fd = os.open(state, os.O_RDWR)                   # holds both ends open so reads would not even hit EOF
    try:
        os.write(fd, b'{"state":"running","ends_at":2000100,"duration_s":60,"started_at":1}')
        idle_fast(state)
    finally:
        os.close(fd)


def test_symlink_is_refused_even_to_a_valid_record(env, state, timer, tmp_path):
    timer.start(5)
    real = tmp_path / "real.json"
    state.rename(real)
    state.symlink_to(real)
    idle_fast(state)


def test_directory_at_the_path_answers_idle(env, state):
    state.mkdir()
    idle_fast(state)


@pytest.mark.parametrize("node", ["/dev/null", "/dev/zero"])
def test_device_node_answers_idle(env, state, node):
    if not os.path.exists(node):
        pytest.skip("no device node")
    # a path can only be pointed at a node through the env var (a symlink would be refused first)
    os.environ["STACKCHAN_FOCUS_TIMER_FILE"] = node
    idle_fast(state)


def test_unset_env_path_answers_idle(monkeypatch, state):
    monkeypatch.delenv("STACKCHAN_FOCUS_TIMER_FILE", raising=False)
    assert call(state)[2]["state"] == "idle"


def test_label_is_cleaned_like_the_writer(env, state, timer):
    timer.start(5)
    rec = json.loads(state.read_text())
    rec["label"] = "a\u0007b\n  c"
    state.write_text(json.dumps(rec))
    assert call(state)[2]["label"] == "ab c"


def test_remaining_is_bounded(env, state, timer):
    timer.start(5)
    rec = json.loads(state.read_text())
    rec["ends_at"] = NOW + 10 ** 9                   # a hand-edited far-future end
    state.write_text(json.dumps(rec))
    assert call(state)[2]["remaining_s"] == 180 * 60


# --- no leakage --------------------------------------------------------------------------------------------

def test_only_the_documented_fields_leave(env, state, timer):
    timer.start(5, "x", source="voice")
    rec = json.loads(state.read_text())
    rec.update(api_key="sk-LEAK", token="tok-LEAK", password="pw-LEAK", announce="claimed")
    state.write_text(json.dumps(rec))
    status, headers, body = call(state)
    wire = json.dumps(body) + json.dumps(headers)
    assert set(body) == KEYS
    for leak in ("sk-LEAK", "tok-LEAK", "pw-LEAK", "claimed", "voice", str(state)):
        assert leak not in wire


# --- Device-Id gate ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("headers", [{}, {"Device-Id": ""}, {"Device-Id": "   "}, {"Device-Id": "a b"},
                                     {"Device-Id": "x" * 65}, {"Device-Id": "../../etc"}, {"Device-Id": "é"}])
def test_missing_or_malformed_device_id_is_400(env, state, headers):
    status, _, body = call(state, headers=headers)
    assert status == 400 and body == {"error": "Device-Id header required"}


def test_any_well_formed_device_id_is_ok_without_an_allowlist(env, state):
    assert call(state, headers={"Device-Id": "robot_1-A"})[0] == 200


def test_allowlist_is_enforced_when_configured(env, state):
    auth = {"enabled": True, "allowed_devices": ["aa:bb:cc:dd:ee:ff"]}
    assert call(state, auth=auth)[0] == 200
    status, _, body = call(state, headers={"Device-Id": "11:22:33:44:55:66"}, auth=auth)
    assert status == 403 and body == {"error": "unknown device"}


@pytest.mark.parametrize("auth", [{"enabled": False, "allowed_devices": ["x"]}, {"enabled": True, "allowed_devices": []},
                                  {"enabled": True}, None])
def test_allowlist_not_enforced_unless_enabled_and_non_empty(env, state, auth):
    assert call(state, headers={"Device-Id": "11:22:33:44:55:66"}, auth=auth)[0] == 200


def test_route_is_registered_and_outside_the_admin_prefix():
    src = SERVER_PY.read_text()
    assert 'web.get(\n                            "/xiaozhi/apps/focus-timer",\n                            self._dotty_focus_timer,' in src
    assert not ROUTE.startswith(hs._ADMIN_PREFIX)


def test_handler_without_server_config_section(env, state):
    server = hs.SimpleHttpServer({})
    class Req:
        headers = CIMultiDict(MAC)   # as aiohttp hands them (the handler also reads X-HG-Status with getall)
    resp = asyncio.run(server._dotty_focus_timer(Req()))
    assert resp.status == 200


# --- read-only: the root-owned container must never leave a file the host user cannot replace ---------------

def snapshot(d):
    return {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_uid, p.read_bytes()) for p in d.iterdir()}


def test_request_never_touches_the_state_directory(env, state, timer, monkeypatch):
    timer.start(1)
    monkeypatch.setattr(hs._time, "time", lambda: NOW + 500)         # expired: the tempting case to "settle" on disk
    state.with_name(state.name + ".lock").unlink(missing_ok=True)
    before = snapshot(state.parent)
    for _ in range(3):
        assert call(state)[2]["state"] == "finished"
    assert snapshot(state.parent) == before          # same files, inodes, owners, mtimes, bytes; no .lock, no temp


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_works_in_a_read_only_directory(env, state, timer):
    timer.start(5)
    os.chmod(state.parent, stat.S_IRUSR | stat.S_IXUSR)
    try:
        assert call(state)[2]["state"] == "running"  # a write attempt would raise PermissionError and answer 500
    finally:
        os.chmod(state.parent, stat.S_IRWXU)


def test_source_has_no_write_path():
    """The GET handler and its helpers contain no write, lock, replace or chown calls. (The robot's POST is a separate
    method that goes only through robot_apps.FocusWriter; tests/test_robot_apps_write.py covers it.)"""
    src = SERVER_PY.read_text()
    block = src[src.index("# DOTTY-PATCH: GET /xiaozhi/apps/focus-timer"):src.index("# States whose admin transition")]
    block += src[src.index("async def _dotty_focus_timer(self"):src.index("async def _dotty_focus_timer_write")]
    code = "\n".join(ln for ln in block.splitlines() if not ln.lstrip().startswith("#"))
    for needle in ("open(path, \"w", "write", "flock", "os.replace", "chown", "mkstemp", "unlink", "FocusTimer"):
        assert needle not in code, needle


# --- live camera wake request (vision_sink.py wake_fields; AI-drafted, Claude Opus 5.5) ------------------------------

def test_pending_camera_wake_rides_on_the_reply(env, state, monkeypatch):
    """The idle robot holds no WebSocket; a pending wake request reaches her as two flat numbers on this reply."""
    fields = {"cam_req": 123456, "cam_s": 300}
    real = make_server

    def with_sink(auth=None):
        server = real(auth)
        server.vision_handler = types.SimpleNamespace(wake_fields=lambda: dict(fields))
        return server
    monkeypatch.setattr(sys.modules[__name__], "make_server", with_sink)
    status, _, body = call(state)
    assert status == 200 and body["cam_req"] == 123456 and body["cam_s"] == 300 and body["state"] == "idle"
    fields.clear()                                   # nothing pending: the reply is exactly the timer picture
    assert "cam_req" not in call(state)[2]
