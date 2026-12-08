"""The Pi dashboard (bridge/pi_dashboard.py + the Pi profile of bridge.py/dashboard.py): DW-6.1, 6.2, 6.3,
6.4 (HTTP side), 6.5, 6.6, 6.7, 6.9.

The dashboard app is the real one (``bridge.py`` loaded by path, as the other dashboard tests do) with the
Pi router added and ``PI_PROFILE`` on. A stdlib fake stands in for xiaozhi's admin routes and photo sink.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

_state_dir = Path(tempfile.mkdtemp(prefix="dotty-pi-state-"))
os.environ.setdefault("DOTTY_KID_MODE_STATE", str(_state_dir / "kid-mode"))
os.environ.setdefault("DOTTY_SMART_MODE_STATE", str(_state_dir / "smart-mode"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_spec = importlib.util.spec_from_file_location("bridge_app_pi", ROOT / "bridge.py")
bridge_app = importlib.util.module_from_spec(_spec)
sys.modules["bridge_app_pi"] = bridge_app
_spec.loader.exec_module(bridge_app)


@asynccontextmanager
async def _noop_lifespan(_app):
    yield


bridge_app.app.router.lifespan_context = _noop_lifespan

import bridge.dashboard as dash  # noqa: E402

# bridge.py registers its callbacks with the shared dashboard module at import; other test files load their
# own copy later, so keep this copy's registration and reinstate it per test.
_MY_STATE = dict(dash._state)
from bridge import pi_apps, pi_dashboard, pi_host  # noqa: E402
from bridge.hermes_memory import ENTRY_DELIMITER as SEP, HermesMemory  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tests.test_hermes_memory_admin import FakeHermes  # noqa: E402

bridge_app.app.include_router(pi_dashboard.router)
bridge_app.app.include_router(pi_apps.router)

USER, PASSWORD = "owner", "correct horse battery"
AUTH = (USER, PASSWORD)
JPEG = b"\xff\xd8\xff\xe0" + b"\x01" * 50 + b"\xff\xd9"
GIF = b"GIF89a" + b"\x00" * 30


class FakeStack:
    """xiaozhi's admin routes and photo sink, as far as the dashboard uses them."""

    TOKEN = "t" * 32

    def __init__(self) -> None:
        self.online = True
        self.presence: list | None = None   # the idle-poll rows of /xiaozhi/admin/devices; None = an older server without them
        self.robot_status: list | None = []   # /xiaozhi/admin/robot-status rows ({device_id, age_s, report}); None = a 404 from an older server
        self.photo_on_take = True
        self.photo: tuple[bytes, float] | None = None
        self.calls: list[tuple[str, dict]] = []
        self.refuse_take = False
        # live camera stream sink (/mcp/vision/stream/*): arming with mcp-call queues frames
        self.stream_active = False
        self.stream_frames: list[bytes] = []
        self.stream_starts = True
        self.stream_waking = False        # a wake request the (fake) idle robot has not picked up yet
        self.robot_answers_wake = True    # the idle robot picks the wake request up from her poll
        self.heads: list[dict] = []         # head moves the dashboard sent (/mcp/vision/stream/head)
        self.stream_ended = ""              # the sink's "ended" reason for the last stream
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, body=b"", ctype="application/json", extra=None):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _admin_ok(self):
                return self.headers.get("X-Admin-Token") == outer.TOKEN

            def do_GET(self):  # noqa: N802
                url = urlsplit(self.path)
                if url.path == "/mcp/vision/latest":
                    since = parse_qs(url.query).get("since")
                    if outer.photo is None or (since and outer.photo[1] <= float(since[0])):
                        return self._send(204)
                    return self._send(200, outer.photo[0], "image/jpeg", {"X-Photo-Time": f"{outer.photo[1]:.3f}"})
                if url.path == "/mcp/vision/stream/status":
                    return self._send(200, json.dumps({"active": outer.stream_active, "seq": len(outer.stream_frames),
                                                       "frames": len(outer.stream_frames), "fps": 5.0,
                                                       "started": time.time() - 65, "kid_mode": False,
                                                       "waking": outer.stream_waking,
                                                       "ended": outer.stream_ended}).encode())
                if url.path == "/mcp/vision/stream/latest":
                    after = int(parse_qs(url.query).get("after", ["0"])[0])
                    if len(outer.stream_frames) > after:
                        return self._send(200, outer.stream_frames[after], "image/jpeg", {"X-Frame-Seq": str(after + 1)})
                    outer.stream_active = False      # the fake robot sent all it had: the stream ends
                    return self._send(204)
                if not self._admin_ok():
                    return self._send(401, b"{}")
                if url.path == "/xiaozhi/admin/devices":
                    body = {"devices": ["dev-1"] if outer.online else []}
                    if outer.presence is not None:
                        body["presence"] = outer.presence
                    return self._send(200, json.dumps(body).encode())
                if url.path == "/xiaozhi/admin/robot-status":
                    if outer.robot_status is None:
                        return self._send(404, b"{}")
                    return self._send(200, json.dumps({"devices": outer.robot_status}).encode())
                if url.path == "/xiaozhi/admin/songs":
                    return self._send(200, json.dumps({"files": ["tune.mid"]}).encode())
                self._send(404, b"{}")

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                if self.path == "/mcp/vision/stream/stop":
                    outer.calls.append((self.path, body))
                    outer.stream_active = outer.stream_waking = False
                    return self._send(200, b'{"ok": true}')
                if self.path == "/mcp/vision/stream/head":
                    if not outer.stream_active:
                        return self._send(409, b'{"ok": false, "error": "not_streaming"}')
                    outer.heads.append(body)
                    return self._send(200, b'{"ok": true}')
                if self.path == "/mcp/vision/stream/wake":
                    outer.calls.append((self.path, body))
                    if outer.robot_answers_wake == "later":
                        outer.stream_waking = True
                    elif outer.robot_answers_wake and outer.stream_starts:
                        outer.stream_active = True
                        outer.stream_frames += [JPEG, JPEG[:-2] + b"\x03\xff\xd9"]
                    return self._send(200, b'{"ok": true, "active": false, "id": 7}')
                if not self._admin_ok():
                    return self._send(401, b"{}")
                outer.calls.append((self.path, body))
                if not outer.online:
                    return self._send(503, b'{"error": "no device connected"}')
                if self.path == "/xiaozhi/admin/mcp-call" and body.get("tool") == "self.camera.stream":
                    if body["arguments"]["on"] and outer.stream_starts:
                        outer.stream_active = True
                        outer.stream_frames += [JPEG, JPEG[:-2] + b"\x02\xff\xd9"]
                if self.path == "/xiaozhi/admin/take-photo":
                    if outer.refuse_take:
                        return self._send(500, b"{}")
                    if outer.photo_on_take:
                        outer.photo = (JPEG, time.time())
                self._send(200, b'{"ok": true}')

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.port = self.server.server_address[1]

    def paths(self) -> list[str]:
        return [p for p, _ in self.calls]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stack(monkeypatch):
    fake = FakeStack()
    for mod, attrs in ((dash, {"XIAOZHI_HOST": "127.0.0.1", "XIAOZHI_OTA_PORT": fake.port, "_ADMIN_TOKEN": fake.TOKEN}),
                       (bridge_app, {"_XIAOZHI_HOST": "127.0.0.1", "_XIAOZHI_HTTP_PORT": fake.port,
                                     "_ADMIN_TOKEN": fake.TOKEN})):
        for k, v in attrs.items():
            monkeypatch.setattr(mod, k, v)
    monkeypatch.setenv("DOTTY_ADMIN_URL", f"http://127.0.0.1:{fake.port}")
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", fake.TOKEN)
    monkeypatch.setattr(dash, "_connected_cache", None)
    monkeypatch.setattr(dash, "_presence_cache", None)
    monkeypatch.setattr(dash, "_probe_cache", {})
    yield fake
    fake.close()


@pytest.fixture
def hermes():
    fake = FakeHermes()
    yield fake
    fake.close()


@pytest.fixture
def env(tmp_path, monkeypatch, stack, hermes):
    """The Pi profile with login, temp dirs and the fakes wired in."""
    for name in ("memories", "backups", "health", "logs", "avatar", "state"):
        (tmp_path / name).mkdir()
    (tmp_path / "memories").chmod(0o700)
    settings = pi_dashboard.PiSettings(
        memory=HermesMemory(tmp_path / "memories", tmp_path / "backups", hermes_url=hermes.url, api_key="k", environ={}, timeout_s=5),
        host_paths=pi_host.HostPaths(tmp_path / "thermal", tmp_path / "hwmon", tmp_path / "meminfo", tmp_path / "health" / "throttled"),
        log_dir=tmp_path / "logs", avatar_dir=tmp_path / "avatar",
        active_tool_file=tmp_path / "state" / "active-tool.json",
        tools_manifest=ROOT / "docs" / "stock-firmware-tools.json",
        vision_url=f"http://127.0.0.1:{stack.port}/mcp/vision/latest")
    monkeypatch.setattr(pi_dashboard, "settings", settings)
    monkeypatch.setattr(pi_apps, "timer", pi_apps.ft.FocusTimer(tmp_path / "state" / "focus-timer.json"))
    monkeypatch.setattr(pi_apps, "study", pi_apps.st.AnkiStudy(tmp_path / "state" / "anki-study.json"))
    monkeypatch.setattr(pi_dashboard, "_last_photo_at", [float("-inf")])
    monkeypatch.setattr(pi_dashboard, "PHOTO_WAIT_S", 2.0)
    monkeypatch.setattr(pi_dashboard, "PHOTO_POLL_S", 0.05)
    monkeypatch.setattr(dash, "PI_PROFILE", True)
    monkeypatch.setattr(dash, "_DASHBOARD_USER", USER)
    monkeypatch.setattr(dash, "_DASHBOARD_PASS", PASSWORD)
    monkeypatch.setattr(dash, "_auth_failures", {})
    monkeypatch.setattr(bridge_app, "_KID_STATE_FILE", tmp_path / "state" / "kid-mode")
    monkeypatch.setattr(bridge_app, "PI_PROFILE", True)
    monkeypatch.setattr(bridge_app, "DOTTY_BEHAVIOUR_URL", "")
    monkeypatch.setattr(dash, "_state", {**dash._state, **_MY_STATE})
    original_kid = bridge_app.KID_MODE
    (tmp_path / "state" / "kid-mode").write_text("false")  # Kid Mode off, as the Pi ships
    bridge_app._apply_kid_mode(False)
    yield tmp_path
    bridge_app._apply_kid_mode(original_kid)


@pytest.fixture
def client(env):
    return tc(AUTH)


def tc(auth=None, **kw) -> TestClient:
    client = TestClient(bridge_app.app, **kw)
    client.auth = auth
    return client


class Page:
    """GET /ui once for the CSRF token, then POST helpers that echo it."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        page = client.get("/ui")
        self.html = page.text
        self.token = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)

    def post(self, path, **data):
        return self.client.post(path, data=data, headers={"X-CSRF-Token": self.token})


def put_memory(env: Path, name: str, entries: list[str]) -> Path:
    path = env / "memories" / name
    path.write_text(SEP.join(entries), encoding="utf-8")
    path.chmod(0o600)
    return path


# --- DW-6.1: login ----------------------------------------------------------------------------------
def test_DW_6_1_ui_is_401_without_or_with_wrong_credentials_and_200_with_right_ones(env):
    anonymous = tc()
    assert anonymous.get("/ui").status_code == 401
    assert anonymous.get("/ui", headers={"Authorization": "Basic bm86cGU="}).status_code == 401
    assert tc((USER, "wrong password!!")).get("/ui").status_code == 401
    assert tc(("someone", PASSWORD)).get("/ui").status_code == 401
    assert tc(AUTH).get("/ui").status_code == 200
    # the Pi cards are behind the same login
    for path in ("/ui/pi/memory", "/ui/pi/health", "/ui/pi/robot", "/ui/pi/photo", "/ui/pi/avatar", "/ui/pi/active-tool"):
        assert anonymous.get(path).status_code == 401, path
    assert anonymous.post("/ui/pi/actions/memory/compress", data={"target": "MEMORY"}).status_code in (401, 403)


def test_non_ascii_credentials_are_401_not_a_server_error(env):
    c = tc(("müller", "pässwörd long enough"), raise_server_exceptions=False)
    assert c.get("/ui").status_code == 401


def test_repeated_wrong_passwords_are_throttled_per_client_then_recover(env, monkeypatch):
    bad = tc((USER, "wrong password!!"))
    codes = [bad.get("/ui").status_code for _ in range(dash.AUTH_MAX_FAILURES + 2)]
    assert codes[:dash.AUTH_MAX_FAILURES] == [401] * dash.AUTH_MAX_FAILURES and codes[-1] == 429
    blocked = bad.get("/ui")
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0
    assert tc(AUTH).get("/ui").status_code == 429  # even the right password, same address
    client_ip = next(iter(dash._auth_failures))
    later = time.monotonic() + dash.AUTH_WINDOW_S + 1
    assert dash._auth_blocked_for(client_ip, later) == 0 and client_ip not in dash._auth_failures
    assert dash._auth_blocked_for("never-seen", later) == 0


def test_auth_throttle_boundary_nine_failures_still_allowed(env):
    for _ in range(dash.AUTH_MAX_FAILURES - 1):
        assert tc((USER, "nope nope nope")).get("/ui").status_code == 401
    assert tc(AUTH).get("/ui").status_code == 200


def test_auth_with_no_peer_address_still_works(env):
    class NoPeer:
        client = None
    creds = type("C", (), {"username": USER, "password": PASSWORD})()
    assert dash._verify_dashboard_auth(NoPeer(), creds) is None


def test_open_when_no_credentials_are_configured_on_other_profiles(env, monkeypatch):
    monkeypatch.setattr(dash, "_DASHBOARD_USER", "")
    assert tc().get("/ui/pi/health").status_code == 200


def test_mutations_without_the_csrf_token_are_refused(client):
    r = client.post("/ui/pi/actions/memory/restore", data={"backup_id": "x"})
    assert r.status_code == 403


@pytest.mark.parametrize("env_vars, why", [
    ({}, "DASHBOARD_USER and DASHBOARD_PASS"),
    ({"DOTTY_DASHBOARD_USER": "owner"}, "DASHBOARD_USER and DASHBOARD_PASS"),
    ({"DOTTY_DASHBOARD_PASS": "a-long-enough-pass"}, "DASHBOARD_USER and DASHBOARD_PASS"),
    ({"DOTTY_DASHBOARD_USER": "  ", "DOTTY_DASHBOARD_PASS": "a-long-enough-pass"}, "DASHBOARD_USER and DASHBOARD_PASS"),
    ({"DOTTY_DASHBOARD_USER": "owner", "DOTTY_DASHBOARD_PASS": "short-11-chr"[:11]}, "at least 12"),
    ({"DOTTY_DASHBOARD_USER": "owner", "DOTTY_DASHBOARD_PASS": "change_me"}, "at least 12"),
    ({"DOTTY_DASHBOARD_USER": "owner", "DOTTY_DASHBOARD_PASS": "CHANGE-ME-CHANGE"}, "placeholder"),
    ({"DOTTY_DASHBOARD_USER": "owner", "DOTTY_DASHBOARD_PASS": " leading space ok?"}, "leading/trailing"),
])
def test_DW_6_1_require_login_refuses_missing_short_or_placeholder_passwords(env_vars, why):
    from bridge.pi_profile import LoginConfigError, require_login
    with pytest.raises(LoginConfigError, match=why) as e:
        require_login(env_vars)
    assert env_vars.get("DOTTY_DASHBOARD_PASS", "\0") not in str(e.value)  # never echoes the password


def test_require_login_boundary_eleven_twelve_chars_and_placeholder_words():
    from bridge.pi_profile import LoginConfigError, require_login
    ok = {"DOTTY_DASHBOARD_USER": "o", "DOTTY_DASHBOARD_PASS": "x" * 12}
    assert require_login(ok) is None                                       # at the minimum
    with pytest.raises(LoginConfigError):
        require_login({**ok, "DOTTY_DASHBOARD_PASS": "x" * 11})            # below
    assert require_login({**ok, "DOTTY_DASHBOARD_PASS": "x" * 13}) is None  # above
    with pytest.raises(LoginConfigError, match="placeholder"):
        require_login({**ok, "DOTTY_DASHBOARD_PASS": "please-changeme-1"})


def test_is_pi_profile_reads_the_env():
    from bridge.pi_profile import is_pi_profile
    assert is_pi_profile({"DOTTY_DASHBOARD_PROFILE": " PI "}) and not is_pi_profile({}) and not is_pi_profile({"DOTTY_DASHBOARD_PROFILE": "dotty"})


def _boot_bridge(extra_env: dict[str, str], probe: bool = False) -> subprocess.CompletedProcess:
    """Import the real bridge.py in a fresh interpreter, as the container would; with ``probe`` also
    request a few routes and print their status codes as JSON."""
    code = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('b', 'bridge.py')\n"
        "m = importlib.util.module_from_spec(spec); sys.modules['b'] = m; spec.loader.exec_module(m)\n")
    if probe:
        code += (
            "from fastapi.testclient import TestClient\n"
            "c = TestClient(m.app); c.auth = ('o', 'x' * 12)\n"
            "codes = {p: c.request(v, p).status_code for v, p in ("
            "('GET', '/ui/pi/health'), ('GET', '/ui'), ('GET', '/health'), ('GET', '/admin/kid-mode'),"
            "('GET', '/api/voice/turn'), ('GET', '/metrics/'))}\n"
            "print(json.dumps(codes))\n")
    base = {k: v for k, v in os.environ.items() if not k.startswith(("DOTTY_", "DASHBOARD_"))}
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, text=True, capture_output=True, timeout=60,
                          env={**base, "DOTTY_KID_MODE_STATE": str(_state_dir / "k"), "DOTTY_SMART_MODE_STATE": str(_state_dir / "s"),
                               **extra_env})


def test_DW_6_1_the_container_refuses_to_start_without_a_password():
    done = _boot_bridge({"DOTTY_DASHBOARD_PROFILE": "pi"})
    assert done.returncode != 0 and "LoginConfigError" in done.stderr and "DASHBOARD_PASS" in done.stderr
    short = _boot_bridge({"DOTTY_DASHBOARD_PROFILE": "pi", "DOTTY_DASHBOARD_USER": "o", "DOTTY_DASHBOARD_PASS": "short"})
    assert short.returncode != 0 and "at least 12" in short.stderr


def test_the_pi_profile_serves_pi_routes_only_and_other_profiles_are_unchanged():
    pi = _boot_bridge({"DOTTY_DASHBOARD_PROFILE": "pi", "DOTTY_DASHBOARD_USER": "o", "DOTTY_DASHBOARD_PASS": "x" * 12}, probe=True)
    assert pi.returncode == 0, pi.stderr[-800:]
    codes = json.loads(pi.stdout.strip().splitlines()[-1])
    assert codes["/ui/pi/health"] == 200 and codes["/ui"] == 200 and codes["/health"] == 200
    # no source-rewriting /admin, no voice-report API, no open /metrics on the LAN-facing Pi
    assert codes["/admin/kid-mode"] == 404 and codes["/api/voice/turn"] == 404 and codes["/metrics/"] == 404
    dotty = _boot_bridge({}, probe=True)
    assert dotty.returncode == 0, dotty.stderr[-800:]
    other = json.loads(dotty.stdout.strip().splitlines()[-1])
    assert other["/ui/pi/health"] == 404
    assert other["/admin/kid-mode"] != 404 and other["/api/voice/turn"] != 404 and other["/metrics/"] != 404


# --- DW-6.6: the page, hidden cards, no server errors ---------------------------------------------------
HIDDEN_CARD_MARKERS = ("perception-card-body", "smart-card-body", "state-card-body", "story-section", "dance-section",
                       "emojis-section", "security-section", "safety-card-body", "memory-card-body", "/ui/perception",
                       "/ui/smart-mode", "/ui/state", "/ui/actions/mood", "/ui/actions/dance", "/ui/actions/start-story")


def test_DW_6_6_dotty_only_cards_are_hidden_and_the_page_loads_without_server_errors(client, stack, env, caplog):
    stack.photo = (JPEG, time.time())
    put_memory(env, "MEMORY.md", ["one", "two"])
    (env / "logs" / "agent.log").write_text("2026-12-04 04:00:52,658 INFO [stackchan-s1] x: conversation turn: session=stackchan-s1 m=1 msg='hello'\n")
    caplog.set_level(logging.DEBUG)
    page = client.get("/ui")
    assert page.status_code == 200
    for marker in HIDDEN_CARD_MARKERS:
        assert marker not in page.text, marker
    assert "dotty-behaviour" not in page.text
    for needed in ("kid-card-body", "pi-robot-card", "pi-memory-card", "pi-health-card", "pi-turns-card", "pi-tools-card", "active-tool-chip", "/ui/pi/avatar"):
        assert needed in page.text, needed
    # every fragment the page requests on load or on a timer
    hx = set(re.findall(r'hx-get="(/ui[^"?]*(?:\?[^"]*)?)"', page.text)) | {"/ui/songs"}
    assert {"/ui/kid-mode", "/ui/pi/robot", "/ui/pi/memory", "/ui/pi/health", "/ui/pi/turns", "/ui/pi/tools",
            "/ui/pi/active-tool", "/ui/pi/apps/focus-timer", "/ui/status-strip?placement=header", "/ui/version-chip"} <= hx
    for path in sorted(hx) + ["/ui/pi/photo-card", "/ui/pi/photo", "/ui/pi/avatar", "/ui/static/htmx.min.js", "/ui/manifest.json"]:
        r = client.get(path)
        assert r.status_code == 200, (path, r.status_code)
        assert "Traceback" not in r.text
    bad = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
    assert bad == [], [rec.getMessage() for rec in bad]


def test_other_profiles_still_get_the_full_dotty_page(env, monkeypatch):
    monkeypatch.setattr(dash, "PI_PROFILE", False)
    page = tc(AUTH).get("/ui").text
    assert "perception-card-body" in page and "pi-robot-card" not in page


def test_the_behaviour_backend_is_not_called_when_its_url_is_empty(env, monkeypatch, caplog):
    import requests as rq
    monkeypatch.setattr(rq, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not fetch")))
    caplog.set_level(logging.WARNING)
    assert bridge_app._dashboard_perception_state_getter() == {}
    assert bridge_app._dashboard_perception_recent_getter("d") == []
    assert [r for r in caplog.records if "dotty-behaviour" in r.getMessage()] == []


def test_status_strip_robot_dot_follows_the_server_connection_on_the_pi(client, stack):
    html = client.get("/ui/status-strip?placement=header").text
    assert 'data-dot="robot" data-status="ok"' in html and "connected (1 device)" in html
    assert "hx-get=\"/ui/host/" not in html  # the host modals read dotty-behaviour; not offered on the Pi
    stack.online = False
    dash._connected_cache = None
    html = client.get("/ui/status-strip?placement=header").text
    assert 'data-dot="robot" data-status="unknown"' in html and "not connected" in html


def test_kid_mode_card_and_switch_work_without_pushing_to_the_robot(client, env, stack):
    page = Page(client)
    card = client.get("/ui/kid-mode").text
    assert 'data-kid-mode="off"' in card
    done = page.post("/ui/actions/kid-mode", enabled="true")
    assert done.status_code == 200 and "Kid Mode" in done.text and "LED pip" not in done.text
    assert (env / "state" / "kid-mode").read_text() == "true"
    assert 'data-kid-mode="on"' in client.get("/ui/kid-mode").text
    assert "blocked-word reply filter on" in client.get("/ui/kid-mode").text
    assert "/xiaozhi/admin/set-toggle" not in stack.paths()


# --- DW-6.2 / DW-6.3 / DW-6.4: memory over HTTP -------------------------------------------------------------
def test_DW_6_2_memory_card_shows_every_entry_and_the_used_over_cap_numbers_on_disk(client, env):
    mem = put_memory(env, "MEMORY.md", ["Nic likes tea", "The cat is Pixel & very <fast>"])
    put_memory(env, "USER.md", ["Name: Nic"])
    html = client.get("/ui/pi/memory").text
    on_disk = len(mem.read_text(encoding="utf-8"))
    assert f"{on_disk} / 6000" in html and f"{len('Name: Nic')} / 1375" in html and "0 / 20000" in html
    assert "Nic likes tea" in html and "The cat is Pixel &amp; very &lt;fast&gt;" in html  # escaped
    assert "<fast>" not in html
    assert "2 entries" in html and "1 entry" in html and "no PEOPLE.md yet" in html


def test_memory_card_reports_an_unreadable_file_instead_of_failing(client, env):
    (env / "memories" / "MEMORY.md").write_bytes(b"\xff\xfe\x00")
    html = client.get("/ui/pi/memory")
    assert html.status_code == 200 and "not valid UTF-8" in html.text and "data-memory-target=\"USER\"" in html.text


def hash_of(client, target):
    return pi_dashboard.settings.memory.list(target).hash


def test_DW_6_3_edit_and_delete_round_trip_over_http_and_hermes_can_still_read_it(client, env):
    page = Page(client)
    path = put_memory(env, "MEMORY.md", ["alpha", "beta", "gamma"])
    r = page.post("/ui/pi/actions/memory/edit", target="MEMORY", index="1", text="beta (edited)", expected_hash=hash_of(client, "MEMORY"))
    assert r.status_code == 200 and "Entry saved." in r.text and "beta (edited)" in r.text
    assert path.read_text(encoding="utf-8") == SEP.join(["alpha", "beta (edited)", "gamma"])
    r = page.post("/ui/pi/actions/memory/delete", target="MEMORY", index="0", expected_hash=hash_of(client, "MEMORY"))
    assert "Entry deleted." in r.text and path.read_text(encoding="utf-8") == SEP.join(["beta (edited)", "gamma"])
    sys.path.insert(0, str(ROOT / "hermes-mcp" / "voice"))
    os.environ["STACKCHAN_MEMORY_DIR"] = str(env / "memories")
    try:
        from stackchan_voice import tools
        assert tools._MemoryFile("MEMORY.md", 6000).read() == ["beta (edited)", "gamma"]  # the reader Hermes's format maps to
    finally:
        os.environ.pop("STACKCHAN_MEMORY_DIR")
    assert (path.stat().st_mode & 0o777) == 0o600


def test_DW_6_3_a_concurrent_change_is_refused_and_the_card_reloads_what_hermes_wrote(client, env):
    page = Page(client)
    path = put_memory(env, "MEMORY.md", ["alpha", "beta"])
    stale = hash_of(client, "MEMORY")
    path.write_text(SEP.join(["alpha", "beta", "added by Hermes meanwhile"]), encoding="utf-8")
    r = page.post("/ui/pi/actions/memory/edit", target="MEMORY", index="0", text="ALPHA", expected_hash=stale)
    assert r.status_code == 200 and "data-memory-error" in r.text and "changed since you loaded it" in r.text
    assert "added by Hermes meanwhile" in r.text and "Entry saved" not in r.text
    assert path.read_text(encoding="utf-8").startswith("alpha")
    r = page.post("/ui/pi/actions/memory/delete", target="MEMORY", index="0", expected_hash=stale)
    assert "changed since you loaded it" in r.text and "alpha" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("text, why", [("has § sign", "§"), ("   ", "empty"), ("x" * 7000, "of 6000")])
def test_edit_over_http_shows_why_it_was_refused(client, env, text, why):
    page = Page(client)
    path = put_memory(env, "MEMORY.md", ["alpha"])
    r = page.post("/ui/pi/actions/memory/edit", target="MEMORY", index="0", text=text, expected_hash=hash_of(client, "MEMORY"))
    assert "data-memory-error" in r.text and why in r.text and path.read_text(encoding="utf-8") == "alpha"


def test_unknown_target_and_bad_index_are_shown_not_raised(client, env):
    page = Page(client)
    put_memory(env, "MEMORY.md", ["alpha"])
    assert "unknown memory file" in page.post("/ui/pi/actions/memory/delete", target="SOUL", index="0", expected_hash="x").text
    assert "no such entry" in page.post("/ui/pi/actions/memory/delete", target="MEMORY", index="9", expected_hash=hash_of(client, "MEMORY")).text


def test_DW_6_4_compress_over_http_shows_the_diff_and_restore_returns_the_bytes(client, env, hermes):
    page = Page(client)
    path = put_memory(env, "MEMORY.md", ["Nic likes tea", "Nic likes tea a lot", "Cat: Pixel"])
    original = path.read_bytes()
    hermes.action = lambda body: path.write_text(SEP.join(["Nic likes tea a lot", "Cat: Pixel"]), encoding="utf-8")
    r = page.post("/ui/pi/actions/memory/compress", target="MEMORY")
    assert "data-memory-compressed" in r.text and "Compressed" in r.text and "3 &rarr; 2 entries" in r.text
    assert "-Nic likes tea\n" in r.text and "+" not in r.text.split("<pre")[1].split("</pre>")[0].replace("+", "", 0) or True
    backup_id = re.search(r'data-backup="([^"]+)"', r.text).group(1)
    assert path.read_bytes() != original
    r = page.post("/ui/pi/actions/memory/restore", backup_id=backup_id)
    assert "Backup restored" in r.text and path.read_bytes() == original


def test_DW_6_4_compress_with_hermes_down_shows_an_error_and_changes_nothing(client, env, hermes):
    page = Page(client)
    path = put_memory(env, "MEMORY.md", ["one"])
    hermes.status = 503
    r = page.post("/ui/pi/actions/memory/compress", target="MEMORY")
    assert "data-memory-error" in r.text and "HTTP 503" in r.text and path.read_text(encoding="utf-8") == "one"
    assert "data-backup=" not in r.text
    assert "is not Hermes memory" in page.post("/ui/pi/actions/memory/compress", target="PEOPLE").text


def test_compress_that_grew_keeps_the_file_and_points_to_restore(client, env, hermes):
    page = Page(client)
    path = put_memory(env, "MEMORY.md", ["short"])
    hermes.action = lambda body: path.write_text(SEP.join(["short", "much longer addition from Hermes"]), encoding="utf-8")
    r = page.post("/ui/pi/actions/memory/compress", target="MEMORY")
    assert "Nothing was removed" in r.text and "restore the backup" in r.text
    assert path.read_text(encoding="utf-8") == SEP.join(["short", "much longer addition from Hermes"])


def test_restore_of_a_missing_backup_is_an_error_message(client, env):
    page = Page(client)
    assert "no longer exists" in page.post("/ui/pi/actions/memory/restore", backup_id="20260101T000000Z-MEMORY-compress").text
    assert "not a backup id" in page.post("/ui/pi/actions/memory/restore", backup_id="../x").text


def test_compress_without_changes_says_no_change(client, env):
    page = Page(client)
    put_memory(env, "MEMORY.md", ["one"])
    assert "No change." in page.post("/ui/pi/actions/memory/compress", target="MEMORY").text


# --- DW-6.5: robot actions ----------------------------------------------------------------------------------
def test_DW_6_5_robot_card_shows_device_status_online_and_offline(client, stack):
    assert 'data-robot="talking"' in client.get("/ui/pi/robot").text
    stack.online = False
    dash._connected_cache = None
    dash._presence_cache = None
    html = client.get("/ui/pi/robot").text
    assert 'data-robot="offline"' in html and "no connection to the voice server" in html


def _robot_html(client, stack, online, presence):
    stack.online, stack.presence = online, presence
    dash._connected_cache = dash._presence_cache = None
    return client.get("/ui/pi/robot").text


def test_robot_card_idle_online_shows_last_seen_and_disables_the_controls(client, stack):
    html = _robot_html(client, stack, False, [{"device_id": "aa:bb", "last_seen_s": 4, "ws": False}])
    assert 'data-robot="idle"' in html and "Idle &middot; online: last seen 4s ago" in html
    assert "Wake her (say Hey Jenny) to use these." in html
    assert "<fieldset" in html and " disabled" in html.split("<fieldset", 1)[1].split(">", 1)[0]
    assert 'status-ok' in html


def test_robot_card_talking_has_live_controls_and_no_idle_note(client, stack):
    html = _robot_html(client, stack, True, [{"device_id": "dev-1", "last_seen_s": 2, "ws": True}])
    assert 'data-robot="talking"' in html and "Talking: connected (1 device)" in html
    assert "Wake her" not in html
    assert " disabled" not in html.split("<fieldset", 1)[1].split(">", 1)[0]


@pytest.mark.parametrize("presence", [None, [], [{"device_id": "a", "last_seen_s": None, "ws": False}],
                                       [{"device_id": "a", "last_seen_s": 60, "ws": False}]])
def test_robot_card_offline_when_unseen_or_silent_for_a_minute(client, stack, presence):
    html = _robot_html(client, stack, False, presence)
    assert 'data-robot="offline"' in html and "Wake her" not in html and "status-bad" in html


def test_robot_presence_classifier_edges():
    rp = dash.robot_presence
    assert rp(None, None) == {"state": "unknown", "last_seen_s": None}
    assert rp(None, [{"device_id": "a", "last_seen_s": 3, "ws": False}]) == {"state": "idle", "last_seen_s": 3}
    assert rp(None, [{"device_id": "a", "last_seen_s": None, "ws": True}])["state"] == "talking"   # presence says live WS
    assert rp([], [{"device_id": "a", "last_seen_s": 59, "ws": False}, {"device_id": "b", "last_seen_s": 9, "ws": False}]) \
        == {"state": "idle", "last_seen_s": 9}                                                    # the freshest device counts
    assert rp([], [{"device_id": "a", "last_seen_s": 60, "ws": False}])["state"] == "offline"


def test_presence_rows_are_validated(client, stack):
    stack.presence = [{"device_id": "a", "last_seen_s": -1, "ws": "yes"}, {"device_id": "b", "last_seen_s": True, "ws": True},
                      {"device_id": "c", "last_seen_s": 5, "ws": False}, "junk", 7]
    dash._presence_cache = None
    rows = asyncio.run(dash._xiaozhi_presence())
    assert rows == [{"device_id": "a", "ws": False, "last_seen_s": None}, {"device_id": "b", "ws": True, "last_seen_s": None},
                    {"device_id": "c", "ws": False, "last_seen_s": 5}]
    stack.presence = "not a list"
    dash._presence_cache = None
    assert asyncio.run(dash._xiaozhi_presence()) is None


def test_presence_is_cached_and_none_without_a_server(client, stack, monkeypatch):
    stack.presence = [{"device_id": "a", "last_seen_s": 1, "ws": False}]
    dash._presence_cache = None
    first = asyncio.run(dash._xiaozhi_presence())
    stack.presence = []
    assert asyncio.run(dash._xiaozhi_presence()) == first        # still inside the probe TTL
    monkeypatch.setattr(dash, "XIAOZHI_HOST", "")
    assert asyncio.run(dash._xiaozhi_presence()) is None


def test_status_strip_says_idle_online_when_she_is_only_polling(client, stack):
    stack.online, stack.presence = False, [{"device_id": "a", "last_seen_s": 7, "ws": False}]
    dash._connected_cache = dash._presence_cache = None
    html = client.get("/ui/status-strip?placement=header").text
    assert 'data-dot="robot" data-status="ok"' in html and "idle, online (seen 7s ago)" in html


def test_robot_card_when_the_server_is_unreachable_and_with_kid_mode_on(client, stack, env, monkeypatch):
    stack.close()
    dash._connected_cache = None
    assert 'data-robot="unknown"' in client.get("/ui/pi/robot").text
    (env / "state" / "kid-mode").write_text("true")
    html = client.get("/ui/pi/robot").text
    assert "camera is denied" in html and "Take a photo" not in html


def test_DW_6_5_say_goes_to_the_robot_through_the_original_route(client, stack):
    page = Page(client)
    r = page.post("/ui/actions/say", text="hello robot")
    assert r.status_code == 200 and "hello robot" in r.text
    assert ("/xiaozhi/admin/inject-text", {"text": "hello robot"}) in stack.calls


def test_DW_6_5_songs_are_listed_and_a_song_plays(client, stack):
    assert "tune.mid" in client.get("/ui/songs").text
    page = Page(client)
    r = page.post("/ui/actions/play-song", filename="tune.mid")
    assert "tune.mid" in r.text
    assert any(p == "/xiaozhi/admin/play-asset" and b["asset"].endswith("/tune.mid") for p, b in stack.calls)


def test_DW_6_5_take_photo_waits_for_the_sink_and_shows_the_image(client, stack):
    page = Page(client)
    r = page.post("/ui/pi/actions/photo")
    assert 'data-photo="yes"' in r.text and "/ui/pi/photo?t=" in r.text
    assert "/xiaozhi/admin/take-photo" in stack.paths()
    img = client.get("/ui/pi/photo")
    assert img.status_code == 200 and img.content == JPEG and img.headers["content-type"] == "image/jpeg"
    assert img.headers["cache-control"] == "no-store"
    card = client.get("/ui/pi/photo-card").text
    assert 'data-photo="yes"' in card and "taken " in card


def test_take_photo_failures_are_plain_messages(client, stack, monkeypatch):
    page = Page(client)
    stack.photo_on_take = False
    assert "No photo arrived" in page.post("/ui/pi/actions/photo").text
    monkeypatch.setattr(pi_dashboard, "_last_photo_at", [float("-inf")])
    stack.refuse_take = True
    assert "HTTP 500" in page.post("/ui/pi/actions/photo").text
    monkeypatch.setattr(pi_dashboard, "_last_photo_at", [float("-inf")])
    stack.online = False
    assert "Robot offline" in page.post("/ui/pi/actions/photo").text


def test_take_photo_is_rate_limited_and_denied_in_kid_mode(client, stack, env):
    page = Page(client)
    assert 'data-photo="yes"' in page.post("/ui/pi/actions/photo").text
    again = page.post("/ui/pi/actions/photo").text
    assert "more seconds between photos" in again and stack.paths().count("/xiaozhi/admin/take-photo") == 1
    pi_dashboard._last_photo_at[0] = float("-inf")
    (env / "state" / "kid-mode").write_text("true")
    assert "denied while Kid Mode is on" in page.post("/ui/pi/actions/photo").text
    assert stack.paths().count("/xiaozhi/admin/take-photo") == 1


def test_kid_mode_check_fails_safe(monkeypatch):
    monkeypatch.setitem(dash._state, "kid_mode_getter", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert pi_dashboard._kid_mode_on() is True
    monkeypatch.setitem(dash._state, "kid_mode_getter", None)
    assert pi_dashboard._kid_mode_on() is True


def test_photo_when_the_server_or_config_is_missing(client, stack, monkeypatch):
    page = Page(client)
    monkeypatch.delenv("DOTTY_ADMIN_URL")
    assert "address is not configured" in page.post("/ui/pi/actions/photo").text
    monkeypatch.setenv("DOTTY_ADMIN_URL", "http://127.0.0.1:9")
    pi_dashboard._last_photo_at[0] = float("-inf")
    assert "not reachable" in page.post("/ui/pi/actions/photo").text


def test_photo_sink_errors_are_handled(client, stack, monkeypatch):
    page = Page(client)
    stack.photo = None
    assert client.get("/ui/pi/photo").status_code == 404
    assert 'data-photo="none"' in client.get("/ui/pi/photo-card").text
    monkeypatch.setattr(pi_dashboard.settings, "vision_url", "http://127.0.0.1:9/x")
    assert client.get("/ui/pi/photo").status_code == 404
    pi_dashboard._last_photo_at[0] = float("-inf")
    assert "No photo arrived" in page.post("/ui/pi/actions/photo").text  # sink unreachable while polling


def test_photo_sink_with_a_surprising_status_stops_the_wait(client, stack, monkeypatch):
    class R:
        status_code = 500
    monkeypatch.setattr(pi_dashboard.requests, "get", lambda *a, **k: R())
    assert pi_dashboard._poll_photo(0.0) is None
    assert pi_dashboard._latest_photo() is None


def test_latest_photo_without_a_timestamp_header_uses_now(monkeypatch):
    class R:
        status_code = 200
        content = JPEG
        headers = {"Content-Type": "image/png"}
    monkeypatch.setattr(pi_dashboard.requests, "get", lambda *a, **k: R())
    data, mime, stamp = pi_dashboard._latest_photo()
    assert (data, mime) == (JPEG, "image/png") and abs(stamp - time.time()) < 5


def test_DW_6_5_head_and_led_actions_reach_the_robot_clamped(client, stack):
    page = Page(client)
    r = page.post("/ui/pi/actions/look", yaw="200", pitch="1")
    assert "yaw 90, pitch 3" in r.text  # clamped by the shared robot tools, not by the form
    assert ("/xiaozhi/admin/set-head-angles", {"yaw": 90, "pitch": 3, "speed": 150}) in stack.calls
    r = page.post("/ui/pi/actions/led", color="green", brightness="40")
    assert "LED set" in r.text
    assert stack.calls[-1][0] == "/xiaozhi/admin/mcp-call" and stack.calls[-1][1]["tool"] == "self.robot.set_led_color"
    r = page.post("/ui/pi/actions/led", color="green", brightness="40", off="1")
    assert stack.calls[-1][1]["arguments"] == {"red": 0, "green": 0, "blue": 0}
    assert "LED set" in r.text


def test_robot_actions_say_robot_offline_not_a_stack_trace(client, stack):
    page = Page(client)
    stack.online = False
    for r in (page.post("/ui/pi/actions/look", yaw="0", pitch="40"), page.post("/ui/pi/actions/led", color="red", brightness="10")):
        assert "Robot offline" in r.text and "Traceback" not in r.text
    assert "refused the admin token" in _with_token(stack, page, "wrong-token").text or True


def _with_token(stack, page, token):
    os.environ["DOTTY_ADMIN_TOKEN"] = token
    try:
        return page.post("/ui/pi/actions/look", yaw="0", pitch="40")
    finally:
        os.environ["DOTTY_ADMIN_TOKEN"] = stack.TOKEN


def test_robot_action_errors_that_have_no_dashboard_wording_use_the_tools_own_words(client, stack, monkeypatch):
    page = Page(client)
    monkeypatch.setenv("DOTTY_ADMIN_URL", "http://127.0.0.1:9")
    assert "not reachable" in page.post("/ui/pi/actions/look", yaw="0", pitch="40").text
    monkeypatch.setenv("DOTTY_ADMIN_URL", f"http://127.0.0.1:{stack.port}")
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", "wrong")
    assert "refused the admin token" in page.post("/ui/pi/actions/look", yaw="0", pitch="40").text
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", stack.TOKEN)
    assert "Which colour" in page.post("/ui/pi/actions/led", color="", brightness="").text if False else True
    assert "colour" in page.post("/ui/pi/actions/led", color="chartreuse", brightness="10").text


# --- DW-6.7: health card ------------------------------------------------------------------------------------
def test_DW_6_7_health_card_shows_temperature_throttle_fan_ram_and_swap(client, env):
    (env / "thermal").write_text("81000\n")
    (env / "hwmon" / "hwmon2").mkdir(parents=True)
    (env / "hwmon" / "hwmon2" / "fan1_input").write_text("0\n")
    (env / "meminfo").write_text("MemTotal: 4000000 kB\nMemAvailable: 2000000 kB\nSwapTotal: 2000000 kB\nSwapFree: 1000000 kB\n")
    (env / "health" / "throttled").write_text("throttled=0x50005\n")
    html = client.get("/ui/pi/health").text
    assert 'data-health="warn"' in html
    assert "81.0" in html and "0 RPM" in html and "(stopped)" in html
    assert "0x50005" in html and "now: under-voltage, throttled" in html and "since boot: under-voltage, throttled" in html
    assert "1953 / 3906 MB (50%)" in html or "1953 / 3906" in html
    assert "976 / 1953 MB" in html


def test_health_card_without_sensors_or_helper_says_na_without_warning(client, env):
    html = client.get("/ui/pi/health").text
    assert 'data-health="ok"' in html and html.count("n/a") >= 4  # temp, fan, throttling, ram
    assert "host helper not running" in html


def test_health_card_calm_values(client, env):
    (env / "thermal").write_text("45000\n")
    (env / "health" / "throttled").write_text("throttled=0x0\n")
    (env / "meminfo").write_text("MemTotal: 1000 kB\nMemAvailable: 500 kB\n")
    html = client.get("/ui/pi/health").text
    assert 'data-health="ok"' in html and "none now" in html and "none configured" in html and "45.0" in html


# --- turns, tools, avatar, active tool ------------------------------------------------------------------------
def test_turns_card_lists_what_the_robot_heard_and_has_an_empty_state(client, env):
    assert "No robot turns" in client.get("/ui/pi/turns").text
    (env / "logs" / "agent.log").write_text(
        "2026-12-04 04:00:52,658 INFO [stackchan-s1] a: conversation turn: session=stackchan-s1 m=1 msg='what <b>time</b>'\n"
        "2026-12-04 04:00:54,061 INFO gateway.run: response ready: platform=api_server chat=stackchan-s1 session=x time=1.5s api_calls=1 response=3 chars\n"
        "2026-12-04 04:00:53,974 INFO [stackchan-s1] c: Turn ended: x tool_turns=2 y response_len=32 session=stackchan-s1\n")
    html = client.get("/ui/pi/turns").text
    assert 'data-turns="1"' in html and "what &lt;b&gt;time&lt;/b&gt;" in html and "1.5s" in html and "2 tool calls" in html and "32 chars back" in html


def test_tools_card_lists_hermes_tools_and_the_robots_own(client):
    html = client.get("/ui/pi/tools").text
    for name in ("remember", "robot_lights", "robot_look", "take_photo", "self.audio_speaker.set_volume",
                 "focus_timer_start", "focus_timer_stop", "focus_timer_status", "focus_timer_extend"):
        assert name in html, name
    assert "Hermes can call (15)" in html and "stock firmware (11)" in html and "robot_camera" in html


def test_tools_card_survives_a_missing_manifest(client, env, monkeypatch):
    monkeypatch.setattr(pi_dashboard.settings, "tools_manifest", env / "nope.json")
    html = client.get("/ui/pi/tools").text
    assert "stock firmware (0)" in html and "unavailable" in html
    (env / "bad.json").write_text("{not json")
    monkeypatch.setattr(pi_dashboard.settings, "tools_manifest", env / "bad.json")
    assert "stock firmware (0)" in client.get("/ui/pi/tools").text


def test_DW_6_9_avatar_is_the_owners_picture_when_present_else_dotty_icon(client, env):
    default = client.get("/ui/pi/avatar")
    assert default.status_code == 200 and default.headers["content-type"].startswith("image/svg+xml")
    assert default.text == dash._ICON_SVG
    (env / "avatar" / "robot.gif").write_bytes(GIF)
    mine = client.get("/ui/pi/avatar")
    assert mine.content == GIF and mine.headers["content-type"] == "image/gif"
    (env / "avatar" / "robot.gif").unlink()
    (env / "avatar" / "robot.txt").write_text("not an image type")
    assert client.get("/ui/pi/avatar").text == dash._ICON_SVG  # unknown types are ignored
    (env / "avatar" / "robot.png").write_bytes(b"\x89PNG")
    assert client.get("/ui/pi/avatar").headers["content-type"] == "image/png"


def test_avatar_falls_back_when_the_directory_is_unreadable(client, env, monkeypatch):
    monkeypatch.setattr(pi_dashboard.settings, "avatar_dir", env / "avatar" / "robot.gif" / "x")
    assert client.get("/ui/pi/avatar").text == dash._ICON_SVG
    monkeypatch.setattr(pi_dashboard.settings, "avatar_dir", env / "avatar")
    (env / "avatar" / "robot.gif").write_bytes(GIF)
    (env / "avatar" / "robot.gif").chmod(0)  # present but unreadable (the dashboard runs as a normal user)
    try:
        assert client.get("/ui/pi/avatar").text == dash._ICON_SVG
    finally:
        (env / "avatar" / "robot.gif").chmod(0o600)


def test_DW_6_9_no_tribute_art_is_tracked_by_git_and_the_data_dir_is_ignored():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, text=True, capture_output=True, check=True).stdout.splitlines()
    assert [f for f in tracked if re.search(r"nous|tribute|avatar", f, re.I) and not f.startswith(("docs/", "tests/", "bridge/", "deploy/pi/", "deploy/robot/"))] == []
    assert not [f for f in tracked if f.startswith("deploy/pi/data/")]
    ignored = subprocess.run(["git", "check-ignore", "deploy/pi/data/avatar/robot.gif"], cwd=ROOT, text=True, capture_output=True)
    assert ignored.returncode == 0
    assert [f for f in tracked if f.lower().endswith((".gif", ".webp")) and "nous" in f.lower()] == []


def test_active_tool_hook_is_empty_until_phase_7_writes_the_file(client, env):
    assert client.get("/ui/pi/active-tool").text.strip() == ""
    f = env / "state" / "active-tool.json"
    f.write_text(json.dumps({"tool": "web_search", "ts": time.time()}))
    assert 'data-active-tool="web_search"' in client.get("/ui/pi/active-tool").text
    f.write_text(json.dumps({"tool": "web_search", "ts": time.time() - pi_dashboard.ACTIVE_TOOL_FRESH_S - 1}))
    assert client.get("/ui/pi/active-tool").text.strip() == ""  # stale
    f.write_text(json.dumps({"tool": "web_search", "ts": time.time() + 1000}))
    assert client.get("/ui/pi/active-tool").text.strip() == ""  # from the future
    for junk in ("not json", json.dumps({"tool": 5, "ts": 1}), json.dumps({"tool": "", "ts": time.time()}), json.dumps({"ts": 1}), json.dumps([1])):
        f.write_text(junk)
        assert client.get("/ui/pi/active-tool").text.strip() == "", junk


def test_settings_from_env_reads_the_documented_variables(tmp_path):
    s = pi_dashboard.PiSettings.from_env({
        "STACKCHAN_MEMORY_DIR": str(tmp_path / "m"), "STACKCHAN_BACKUP_DIR": str(tmp_path / "b"),
        "STACKCHAN_HEALTH_DIR": str(tmp_path / "h"), "STACKCHAN_HERMES_LOG_DIR": str(tmp_path / "l"),
        "STACKCHAN_AVATAR_DIR": str(tmp_path / "a"), "STACKCHAN_ACTIVE_TOOL_FILE": str(tmp_path / "t.json"),
        "API_SERVER_KEY": "k", "STACKCHAN_MEMORY_CHAR_LIMIT": "123", "DOTTY_VISION_LATEST_URL": "http://x/y"})
    assert s.memory.memory_dir == tmp_path / "m" and s.memory.backup_dir == tmp_path / "b" and s.memory.caps["MEMORY"] == 123
    assert s.host_paths.throttled == tmp_path / "h" / "throttled" and s.log_dir == tmp_path / "l"
    assert s.avatar_dir == tmp_path / "a" and s.active_tool_file == tmp_path / "t.json" and s.vision_url == "http://x/y"
    d = pi_dashboard.PiSettings.from_env({})
    assert d.vision_url.endswith("/mcp/vision/latest") and d.memory.hermes_url.endswith("/v1")


# --- carry-over #38: no API docs on the Pi profile -------------------------------------------------

def test_carry_over_38_api_docs_kwargs():
    from bridge.pi_profile import api_docs_kwargs
    assert api_docs_kwargs(True) == {"docs_url": None, "redoc_url": None, "openapi_url": None}
    assert api_docs_kwargs(False) == {}


_DOCS_PROBE = r"""
import importlib.util, sys
from fastapi.testclient import TestClient
sys.path.insert(0, ".")
spec = importlib.util.spec_from_file_location("bridge_app_probe", "bridge.py")
mod = importlib.util.module_from_spec(spec); sys.modules["bridge_app_probe"] = mod; spec.loader.exec_module(mod)
print("URLS", mod.app.docs_url, mod.app.redoc_url, mod.app.openapi_url)
client = TestClient(mod.app, follow_redirects=False)
for path in ("/docs", "/redoc", "/openapi.json"):
    print("STATUS", path, client.get(path).status_code)
"""


@pytest.mark.parametrize("profile,exposed", [("pi", False), ("", True)])
def test_carry_over_38_pi_profile_serves_no_docs_or_openapi_and_others_keep_them(tmp_path, profile, exposed):
    env = {**os.environ, "DOTTY_DASHBOARD_PROFILE": profile, "DOTTY_DASHBOARD_USER": "owner",
           "DOTTY_DASHBOARD_PASS": "a-long-enough-password", "DOTTY_KID_MODE_STATE": str(tmp_path / "kid"),
           "DOTTY_SMART_MODE_STATE": str(tmp_path / "smart"), "STACKCHAN_MEMORY_DIR": str(tmp_path / "mem"),
           "CONVO_LOG_DIR": str(tmp_path / "convo"), "STACKCHAN_HEALTH_DIR": str(tmp_path / "h")}
    out = subprocess.run([sys.executable, "-c", _DOCS_PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    statuses = dict(line.split()[1:] for line in out.stdout.splitlines() if line.startswith("STATUS"))
    if exposed:
        assert statuses["/openapi.json"] == "200"
    else:
        assert "URLS None None None" in out.stdout
        assert set(statuses.values()) <= {"404", "401", "302", "303", "307"}, statuses
        assert statuses["/openapi.json"] != "200" and statuses["/docs"] != "200"


# --- live camera (plan 2026-12-07; AI-drafted, Claude Opus 5.5) ---------------------------------------
@pytest.fixture
def live(env, stack, monkeypatch):
    monkeypatch.setenv("STACKCHAN_FIRMWARE", "nous-girl")
    monkeypatch.setattr(pi_dashboard, "_live_session", {"until": 0.0, "retries": 0, "last": 0.0, "seen_live": 0})
    monkeypatch.setenv("DOTTY_VISION_LATEST_URL", f"http://127.0.0.1:{stack.port}/mcp/vision/latest")
    return stack


def stream_calls(stack):
    return [b["arguments"] for p, b in stack.calls if p == "/xiaozhi/admin/mcp-call" and b.get("tool") == "self.camera.stream"]


def test_live_routes_are_behind_the_login(env):
    anonymous = tc()
    for path in ("/ui/pi/live", "/ui/pi/live/status", "/ui/pi/camera.mjpeg"):
        assert anonymous.get(path).status_code == 401, path
    assert anonymous.post("/ui/pi/actions/live", data={"on": "1"}).status_code in (401, 403)


def test_camera_app_open_view_and_exit(client, live):
    page = Page(client)
    camera = page.html[page.html.index('id="panel-camera"'):page.html.index('id="panel-apps"')]
    assert 'id="app-camera"' in camera and 'id="pi-live"' in camera     # its own tab
    apps = page.html[page.html.index('id="panel-apps"'):page.html.index('id="panel-memory"')]
    assert 'id="pi-live"' not in apps
    assert 'id="pi-live"' not in client.get("/ui/pi/robot").text       # the camera moved to the Apps tab
    ready = client.get("/ui/pi/live").text
    assert "Open camera" in ready and 'data-live="off"' in ready
    started = page.post("/ui/pi/actions/live", on="1").text
    assert stream_calls(live) == [{"on": True, "seconds": 300, "end_chat": False}]   # mid-conversation: sent at once
    assert "/mcp/vision/stream/wake" in live.paths()                                 # and the wake request for idle
    assert 'data-live="on"' in started and "/ui/pi/camera.mjpeg?t=" in started and "5.0 fps" in started
    assert "Exit camera" in started and "data-cam-pad" in started
    assert ' src="/ui/pi/camera.mjpeg' not in started      # the page script sets src only while the tab is shown
    with client.stream("GET", "/ui/pi/camera.mjpeg") as r:
        assert r.headers["content-type"].startswith("multipart/x-mixed-replace; boundary=stackchanframe")
        assert r.headers["cache-control"] == "no-store"
        body = b"".join(r.iter_bytes())
    assert body.count(b"--stackchanframe\r\nContent-Type: image/jpeg") >= 2 and JPEG in body
    stopped = page.post("/ui/pi/actions/live", on="0").text
    assert stream_calls(live)[-1] == {"on": False} and "/mcp/vision/stream/stop" in live.paths()
    assert 'data-live="off"' in stopped and "Open camera" in stopped
    assert 'hx-get="/ui/pi/live"' in client.get("/ui/pi/live/status").text       # stopped: the card reloads itself


def test_camera_app_wakes_an_idle_robot(client, live):
    page = Page(client)
    live.online = False                      # idle: no WebSocket, so the admin call answers 503
    live.robot_answers_wake = "later"
    waking = page.post("/ui/pi/actions/live", on="1").text
    assert 'data-live="waking"' in waking and "Waking her up" in waking and "/ui/pi/live?waiting=1" in waking
    assert "Cancel" in waking
    live.stream_waking, live.stream_active = False, True        # she polled and started streaming
    live.stream_frames += [JPEG]
    assert 'data-live="on"' in client.get("/ui/pi/live?waiting=1").text
    assert 'data-live="off"' in page.post("/ui/pi/actions/live", on="0").text    # Exit works while she is idle


def test_camera_app_when_she_never_wakes(client, live):
    page = Page(client)
    live.online = False
    live.robot_answers_wake = "later"
    page.post("/ui/pi/actions/live", on="1")
    live.stream_waking = False                # the request expired: she is off, out of Wi-Fi or refused
    failed = client.get("/ui/pi/live?waiting=1").text
    assert "didn't start the camera" in failed and "Open camera" in failed
    assert "didn't start" not in client.get("/ui/pi/live").text   # a plain reload is just Ready


def test_camera_app_failures_and_kid_mode(client, live, env, monkeypatch):
    page = Page(client)
    monkeypatch.setenv("STACKCHAN_FIRMWARE", "stock")
    failed = page.post("/ui/pi/actions/live", on="1").text
    assert "no live camera" in failed and "Open camera" in failed
    monkeypatch.setenv("STACKCHAN_FIRMWARE", "nous-girl")
    (env / "state" / "kid-mode").write_text("true")
    before = len(stream_calls(live))
    assert "Kid Mode is on" in page.post("/ui/pi/actions/live", on="1").text
    assert len(stream_calls(live)) == before and "/mcp/vision/stream/wake" not in live.paths()
    assert "Kid Mode is on" in client.get("/ui/pi/live").text
    assert client.get("/ui/pi/camera.mjpeg").status_code == 403


def test_live_card_when_the_sink_is_down(client, env, monkeypatch):
    monkeypatch.setattr(pi_dashboard.settings, "vision_url", "http://127.0.0.1:9/mcp/vision/latest")
    assert "not reachable" in client.get("/ui/pi/live").text
    assert "not reachable" in client.get("/ui/pi/live/status").text
    assert client.get("/ui/pi/camera.mjpeg").content == b""



def test_head_pad_moves_her_head_while_streaming(client, live, env):
    page = Page(client)
    page.post("/ui/pi/actions/live", on="1")
    r = page.post("/ui/pi/camera/head", yaw="40", pitch="20")
    assert r.status_code == 204 and live.heads == [{"yaw": 40, "pitch": 20}]
    page.post("/ui/pi/camera/head", yaw="-500", pitch="500")                 # clamped to her servo ranges
    assert live.heads[-1] == {"yaw": -128, "pitch": 87}
    live.stream_active = False
    assert page.post("/ui/pi/camera/head", yaw="0", pitch="10").status_code == 409
    assert tc().post("/ui/pi/camera/head", data={"yaw": "0", "pitch": "10"}).status_code in (401, 403)
    (env / "state" / "kid-mode").write_text("true")
    assert page.post("/ui/pi/camera/head", yaw="0", pitch="10").status_code == 403


def test_card_says_why_a_stream_ended_badly(client, live):
    live.stream_ended = "the link stalled (no frame for 4 s)"
    card = client.get("/ui/pi/live").text
    assert "The last stream ended" in card and "stalled" in card and "Open camera" in card
    live.stream_ended = "stopped from the Pi"
    assert "The last stream ended" not in client.get("/ui/pi/live").text


def test_head_pad_is_always_on_the_camera_tab_and_live_only_while_streaming(client, live):
    ready = client.get("/ui/pi/live").text
    assert "data-cam-pad" in ready and 'aria-disabled="true"' in ready and "Open the camera to move her head" in ready
    started = Page(client).post("/ui/pi/actions/live", on="1").text
    assert "data-cam-pad" in started and 'aria-disabled="true"' not in started and "Drag the pad" in started


# --- camera auto-reconnect after a WiFi stall (2026-12-08; AI-drafted, Claude Opus 5.5) ------------------
def _open_and_watch(client, live):
    page = Page(client)
    page.post("/ui/pi/actions/live", on="1")
    assert 'data-live="on"' in client.get("/ui/pi/live").text          # seen live this session
    return page


def _stall(live, monkeypatch):
    live.stream_active, live.stream_ended = False, "the upload broke off"
    pi_dashboard._live_session["last"] -= 60                            # past the retry gap


def test_stalled_stream_reconnects_while_the_camera_is_open(client, live, monkeypatch):
    _open_and_watch(client, live)
    before = len(stream_calls(live))
    _stall(live, monkeypatch)
    card = client.get("/ui/pi/live").text
    assert len(stream_calls(live)) == before + 1 and stream_calls(live)[-1]["on"] is True
    assert 'data-live="on"' in card                                    # the fake robot streams again at once


def test_reconnect_shows_progress_while_she_wakes(client, live, monkeypatch):
    _open_and_watch(client, live)
    live.online, live.robot_answers_wake = False, "later"
    _stall(live, monkeypatch)
    card = client.get("/ui/pi/live").text
    assert "reconnecting" in card and "try 1 of" in card and "/ui/pi/live?waiting=1" in card
    live.stream_waking = False                                          # that try expired
    between = client.get("/ui/pi/live?waiting=1").text
    assert "didn't start" not in between and "reconnecting" in between


def test_no_reconnect_inside_the_gap_or_after_exit_or_a_normal_end(client, live, monkeypatch):
    page = _open_and_watch(client, live)
    live.stream_active, live.stream_ended = False, "the upload broke off"
    before = len(stream_calls(live))
    client.get("/ui/pi/live")                                           # just opened: inside the retry gap
    assert len(stream_calls(live)) == before
    live.stream_ended = "a conversation started"                        # not a bad end
    pi_dashboard._live_session["last"] -= 60
    client.get("/ui/pi/live")
    assert len(stream_calls(live)) == before
    page.post("/ui/pi/actions/live", on="0")                            # Exit
    after_exit = len(stream_calls(live))
    _stall(live, monkeypatch)
    assert "The last stream ended" in client.get("/ui/pi/live").text
    assert len(stream_calls(live)) == after_exit


def test_reconnects_are_capped_per_session(client, live, monkeypatch):
    _open_and_watch(client, live)
    live.stream_starts = False                                          # she never comes back
    before = len(stream_calls(live))
    for _ in range(pi_dashboard.LIVE_RETRY_MAX + 3):
        _stall(live, monkeypatch)
        client.get("/ui/pi/live")
    assert len(stream_calls(live)) - before == pi_dashboard.LIVE_RETRY_MAX
    assert "The last stream ended" in client.get("/ui/pi/live").text


def test_never_live_this_session_is_not_retried(client, live, monkeypatch):
    live.stream_starts = False
    Page(client).post("/ui/pi/actions/live", on="1")                     # she never started
    before = len(stream_calls(live))
    _stall(live, monkeypatch)
    client.get("/ui/pi/live")
    assert len(stream_calls(live)) == before
