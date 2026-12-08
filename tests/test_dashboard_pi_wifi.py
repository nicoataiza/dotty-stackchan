"""Add WiFi on the Pi dashboard (POST /ui/pi/wifi): DW-5.0, DW-5.1.

The real dashboard app (fixtures from test_dashboard_pi) with a stdlib fake for xiaozhi's admin route and
stream sink, and a thread that plays the host helper on the spool folder. The password is a canary: it must
not appear in any captured log line nor in any page the dashboard renders.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
# ruff: noqa: F811
from __future__ import annotations

import codecs
import json
import logging
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from bridge import pi_dashboard
from tests.test_dashboard_pi import (  # noqa: F401  (fixtures)
    AUTH, Page, bridge_app, client, dash, env, hermes, stack, tc,
)

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests/fixtures/wifi_credential_cases.json").read_text())
SECRET = "Canary-pass-9271"
SSID = "Venue Guest"


def reply(payload: dict, error: bool = False) -> dict:
    """The robot's MCP reply as the admin route hands it back."""
    return {"ok": True, "result": {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": error}}


class Rig:
    """Admin route + sink (one HTTP server) and the host helper (a thread on the spool folder)."""

    def __init__(self, spool: Path) -> None:
        self.spool = spool
        self.mcp_status, self.mcp_body = 200, reply({"ok": True, "saved": 2})
        self.mcp_calls: list[dict] = []
        self.sink_calls: list[tuple[str, dict]] = []
        self.devices: list[str] = ["dev-1"]
        self.wake_status = 200
        self.on_wake = None                    # called when the sink gets a wake request
        self.helper = "ok"                     # ok | <error code> | silent
        self.requests: list[dict] = []
        self.stop = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, body=None):
                data = json.dumps(body if body is not None else {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                if urlsplit(self.path).path == "/xiaozhi/admin/devices":
                    return self._send(200, {"devices": outer.devices})
                self._send(404)

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                if self.path == "/xiaozhi/admin/mcp-call":
                    outer.mcp_calls.append(body)
                    status, payload = (outer.mcp_status, outer.mcp_body)
                    if isinstance(payload, list):          # one answer per call
                        payload = payload[min(len(outer.mcp_calls), len(payload)) - 1]
                        status = 404 if payload is None else 200
                        payload = payload or {"ok": False, "error": "no device connected"}
                    return self._send(status, payload)
                if self.path.startswith("/mcp/vision/stream/"):
                    outer.sink_calls.append((self.path.rsplit("/", 1)[1], body))
                    if self.path.endswith("/wake"):
                        if outer.on_wake:
                            outer.on_wake()
                        return self._send(outer.wake_status, {"ok": outer.wake_status == 200})
                    return self._send(200, {"ok": True})
                self._send(404)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self._helper_loop, daemon=True).start()

    def _helper_loop(self) -> None:
        request = self.spool / "request.json"
        while not self.stop.is_set():
            if request.exists() and self.helper != "silent":
                req = json.loads(request.read_text())
                request.unlink()
                self.requests.append(req)
                result = {"id": req["id"], "ok": self.helper == "ok"}
                if self.helper != "ok":
                    result["error"] = self.helper
                (self.spool / "result.json").write_text(json.dumps(result))
            time.sleep(0.01)

    def close(self) -> None:
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def rig(env, monkeypatch):
    spool = env / "wifi"
    spool.mkdir(mode=0o700)
    r = Rig(spool)
    monkeypatch.setenv("DOTTY_ADMIN_URL", r.url)
    monkeypatch.setenv("DOTTY_ADMIN_TOKEN", "t" * 32)
    monkeypatch.setattr(pi_dashboard.settings, "wifi_dir", spool)
    monkeypatch.setattr(pi_dashboard.settings, "vision_url", f"{r.url}/mcp/vision/latest")
    monkeypatch.setattr(pi_dashboard, "WIFI_PI_WAIT_S", 0.5)
    monkeypatch.setattr(pi_dashboard, "WIFI_WAKE_WAIT_S", 1.5)
    yield r
    r.close()


def submit(client, ssid=SSID, password=SECRET, **extra):
    return Page(client).post("/ui/pi/wifi", ssid=ssid, password=password, **extra)


def rows(response) -> dict[str, str]:
    return dict(re.findall(r'data-device="(\w+)" data-status="([^"]+)"', response.text))


# --- DW-5.0: the C++ host test and the shared fixture agree ----------------------------------------------
def test_DW_5_0_cpp_boundary_vectors_match_shared_fixture():
    src = (ROOT / "deploy/robot/nous-girl-build/host-tests/test_hg_wifi_add.cc").read_text()
    block = src.split("BOUNDARY VECTORS (keep", 1)[1].split("END BOUNDARY VECTORS", 1)[0]
    ssid = [{"len": int(n), "valid": v == "true"} for n, v in re.findall(r"\{(\d+), (true|false)\}", block)]
    password = []
    for entry in re.findall(r"\{std::string\((.+?)\), (true|false)\}", block):
        arg, valid = entry
        if arg.startswith('"'):
            password.append({"value": codecs.decode(arg[1:-1], "unicode_escape"), "valid": valid == "true"})
        else:
            password.append({"len": int(arg.split(",")[0]), "valid": valid == "true"})
    assert ssid == CASES["ssid"]
    assert password == CASES["password"]


# --- DW-5.1: auth, CSRF -------------------------------------------------------------------------------------
def test_DW_5_1_login_and_csrf_are_required(rig):
    assert tc().get("/ui/pi/wifi").status_code == 401
    assert tc().post("/ui/pi/wifi", data={"ssid": SSID, "password": SECRET}).status_code in (401, 403)
    c = tc(AUTH)
    assert c.get("/ui/pi/wifi").status_code == 200
    assert c.post("/ui/pi/wifi", data={"ssid": SSID, "password": SECRET}).status_code == 403
    assert rig.requests == [] and rig.mcp_calls == [] and not (rig.spool / "request.json").exists()


# --- DW-5.1: both devices ---------------------------------------------------------------------------------
def test_DW_5_1_pi_ok_and_robot_ok_one_row_each(rig, client, caplog):
    caplog.set_level(logging.DEBUG)
    r = submit(client)
    assert r.status_code == 200 and rows(r) == {"pi": "saved", "robot": "saved"}
    assert rig.requests[0]["ssid"] == SSID and rig.requests[0]["anchor"] is False
    assert rig.mcp_calls == [{"tool": "self.wifi.add_network", "arguments": {"ssid": SSID, "password": SECRET}, "wait": True}]
    assert SECRET not in r.text and SECRET not in caplog.text
    assert not (rig.spool / "request.json").exists() and not list(rig.spool.glob("*.tmp"))


def test_DW_5_1_anchor_checkbox_marks_the_pi_request(rig, client):
    assert rows(submit(client, anchor="1"))["pi"] == "saved"
    assert rig.requests[0]["anchor"] is True


@pytest.mark.parametrize("code", ["current_network", "list_full"])
def test_DW_5_1_robot_refusal_is_shown_and_the_pi_row_is_independent(rig, client, code):
    rig.mcp_body = reply({"ok": False, "error": code, "saved": 8})
    r = submit(client)
    assert rows(r) == {"pi": "saved", "robot": f"refused:{code}"}


def test_DW_5_1_pi_refusal_does_not_stop_the_robot(rig, client):
    rig.helper = "current_network"
    assert rows(submit(client)) == {"pi": "refused:current_network", "robot": "saved"}


def test_DW_5_1_robot_409_is_not_supported(rig, client):
    rig.mcp_status, rig.mcp_body = 409, {"error": "tool not advertised by the device"}
    assert rows(submit(client))["robot"] == "not_supported"


def test_DW_5_1_robot_504_is_timeout(rig, client):
    rig.mcp_status, rig.mcp_body = 504, {"ok": False, "error": "timeout"}
    assert rows(submit(client))["robot"] == "timeout"


def test_robot_tool_error_and_garbled_replies_are_refused_not_saved(rig, client):
    for body in (reply({"ok": False}, error=True), {"ok": True, "result": {"content": []}},
                 {"ok": True, "result": {"content": [{"type": "text", "text": "not json"}]}}, {"ok": True}):
        rig.mcp_body = body
        assert rows(submit(client))["robot"] == "refused:device_error", body
    rig.mcp_body = reply({"ok": False, "error": "something_new"})
    assert rows(submit(client))["robot"] == "refused:device_error"
    rig.mcp_status = 502
    assert rows(submit(client))["robot"] == "refused:device_error"
    rig.mcp_status = 401
    assert rows(submit(client))["robot"] == "refused:unauthorized"


def test_DW_5_1_helper_timeout_leaves_no_request_file(rig, client, caplog):
    caplog.set_level(logging.DEBUG)
    rig.helper = "silent"
    r = submit(client)
    assert rows(r) == {"pi": "timeout", "robot": "saved"}
    assert not (rig.spool / "request.json").exists()      # the password does not wait around in a file
    assert SECRET not in r.text and SECRET not in caplog.text


def test_stale_result_for_another_request_is_ignored(rig, client):
    (rig.spool / "result.json").write_text(json.dumps({"id": "old", "ok": True}))
    rig.helper = "silent"
    assert rows(submit(client))["pi"] == "timeout"


def test_helper_unknown_error_code_is_nmcli_failed_and_spool_problems_are_reported(rig, client, monkeypatch):
    rig.helper = "boom"
    assert rows(submit(client))["pi"] == "refused:nmcli_failed"
    monkeypatch.setattr(pi_dashboard.settings, "wifi_dir", rig.spool / "missing")
    assert rows(submit(client))["pi"] == "refused:spool_unavailable"


def test_spool_file_is_private(rig, client, monkeypatch):
    seen = []
    real = pi_dashboard.os.replace
    monkeypatch.setattr(pi_dashboard.os, "replace", lambda a, b: (seen.append(oct(Path(a).stat().st_mode & 0o777)), real(a, b)))
    submit(client)
    assert seen == ["0o600"]


# --- DW-5.1: robot offline, wake and retry -----------------------------------------------------------------
def test_DW_5_1_robot_offline_404_wakes_her_and_retries_once(rig, client):
    rig.mcp_body = [None, reply({"ok": True, "saved": 1})]
    r = submit(client)
    assert rows(r) == {"pi": "saved", "robot": "saved"}
    assert len(rig.mcp_calls) == 2
    assert [name for name, _ in rig.sink_calls] == ["wake", "stop"]
    assert rig.sink_calls[0][1] == {"seconds": 10}


def test_DW_5_1_robot_never_comes_back_is_not_connected_and_the_wake_is_dropped(rig, client):
    rig.mcp_body = [None, None]
    rig.devices = []
    r = submit(client)
    assert rows(r)["robot"] == "not_connected" and "Hey Jenny" in r.text
    assert len(rig.mcp_calls) == 1 and [n for n, _ in rig.sink_calls] == ["wake", "stop"]


def test_DW_5_1_offline_and_wake_refused_in_kid_mode(rig, client):
    rig.mcp_body, rig.wake_status = [None], 403
    assert rows(submit(client))["robot"] == "not_connected"
    assert [n for n, _ in rig.sink_calls] == ["wake"] and len(rig.mcp_calls) == 1


def test_offline_with_a_still_offline_retry_stays_not_connected(rig, client):
    rig.mcp_body = [None, None]
    assert rows(submit(client))["robot"] == "not_connected"
    assert len(rig.mcp_calls) == 2


def test_voice_server_down_is_unreachable_not_a_crash(rig, client, monkeypatch):
    monkeypatch.setenv("DOTTY_ADMIN_URL", "http://127.0.0.1:9")
    assert rows(submit(client))["robot"] == "unreachable"
    monkeypatch.setenv("DOTTY_ADMIN_URL", "")
    assert rows(submit(client))["robot"] == "unreachable"


# --- DW-5.1: validation (shared vectors) --------------------------------------------------------------------
@pytest.mark.parametrize("case", CASES["ssid"], ids=lambda c: f"ssid{c['len']}")
def test_DW_5_1_shared_ssid_vectors(rig, client, case):
    r = submit(client, ssid="s" * case["len"], password="password1")
    assert (r.status_code == 200) is case["valid"]
    if not case["valid"]:
        assert r.status_code == 400 and 'data-field="wifi-error"' in r.text
        assert rig.requests == [] and rig.mcp_calls == []


@pytest.mark.parametrize("case", CASES["password"], ids=lambda c: f"pw{c.get('len', 'ctrl')}")
def test_DW_5_1_shared_password_vectors(rig, client, case, caplog):
    caplog.set_level(logging.DEBUG)
    pw = case["value"] if "value" in case else "p" * case["len"]
    r = submit(client, password=pw)
    assert (r.status_code == 200) is case["valid"]
    if not case["valid"]:
        assert r.status_code == 400 and rig.requests == [] and rig.mcp_calls == []
        assert pw not in r.text or len(pw) < 2


@pytest.mark.parametrize("ssid, password, field", [
    (" lead", "password1", "ssid"), ("trail ", "password1", "ssid"), ("a\nb", "password1", "ssid"),
    ("a\x00b", "password1", "ssid"), ("é" * 17, "password1", "ssid"),
    (SSID, " password1", "password"), (SSID, "password1\t", "password"), (SSID, "pässword1", "password"),
    (SSID, "pass\x7fword", "password"), (SSID, "pass\nword", "password"),
])
def test_validation_mirrors_the_pi_helper_rules(rig, client, ssid, password, field):
    r = submit(client, ssid=ssid, password=password)
    assert r.status_code == 400 and "input-error" in r.text and rig.requests == [] and rig.mcp_calls == []
    assert pi_dashboard.wifi_problem(ssid, password)[0] == field


def test_a_validation_error_keeps_the_ssid_and_never_echoes_the_password(rig, client):
    r = submit(client, ssid='<b>"x"', password="short")
    assert r.status_code == 400 and "short" not in r.text.replace("Password", "").replace("password", "")
    assert "&lt;b&gt;" in r.text and "<b>" not in r.text          # the SSID is escaped
    assert re.search(r'name="password" value=""', r.text)


def test_open_network_and_utf8_ssid_are_accepted(rig, client):
    assert rows(submit(client, ssid="café wifi", password=""))["pi"] == "saved"
    assert rig.requests[0]["password"] == ""


# --- DW-5.1: double submit ----------------------------------------------------------------------------------
def test_DW_5_1_double_submit_is_idempotent(rig, client, caplog):
    caplog.set_level(logging.DEBUG)
    results = []
    with client:     # one event loop for both requests, as under uvicorn (the lock is per loop)
        page = Page(client)

        def go():
            results.append(rows(page.post("/ui/pi/wifi", ssid=SSID, password=SECRET)))

        threads = [threading.Thread(target=go) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    assert results == [{"pi": "saved", "robot": "saved"}] * 2
    assert len(rig.requests) == len(rig.mcp_calls) == 2 and rig.requests[0]["ssid"] == rig.requests[1]["ssid"]
    assert SECRET not in caplog.text


def test_the_card_renders_in_the_robot_tab_and_the_form_has_no_password_value(rig, client):
    page = client.get("/ui").text
    assert 'hx-get="/ui/pi/wifi"' in page
    card = client.get("/ui/pi/wifi")
    assert card.status_code == 200 and 'type="password"' in card.text and "wifi-results" not in card.text


def test_settings_read_the_spool_dir_from_the_environment():
    assert str(pi_dashboard.PiSettings.from_env({"STACKCHAN_WIFI_DIR": "/x/wifi"}).wifi_dir) == "/x/wifi"
    assert str(pi_dashboard.PiSettings.from_env({}).wifi_dir) == "/data/wifi"
