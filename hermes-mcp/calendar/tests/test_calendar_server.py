"""MCP wrapper tests for stackchan-calendar: tool list, no-URL behaviour, and the offline self-test.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

CAL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CAL_DIR))

from stackchan_calendar import server, tools  # noqa: E402
from stackchan_calendar.selftest import FakeFeed, fake_environment, selftest  # noqa: E402

try:
    import mcp  # noqa: F401
    HAVE_MCP = True
except ImportError:  # pragma: no cover
    HAVE_MCP = False

needs_mcp = pytest.mark.skipif(not HAVE_MCP, reason="mcp package not installed")


@needs_mcp
def test_DW_7_2_server_lists_exactly_the_calendar_tools_when_configured():
    feed = FakeFeed()
    try:
        with fake_environment(feed):
            listed = asyncio.run(server.build_server().list_tools())
    finally:
        feed.close()
    assert {t.name for t in listed} == {"calendar_today", "calendar_upcoming"}
    by_name = {t.name: t for t in listed}
    assert by_name["calendar_today"].inputSchema.get("properties", {}) == {}
    assert set(by_name["calendar_upcoming"].inputSchema["properties"]) == {"days"}
    assert not by_name["calendar_upcoming"].inputSchema.get("required")


@needs_mcp
def test_DW_7_1_server_offers_no_tools_without_a_url(monkeypatch):
    monkeypatch.delenv("STACKCHAN_CALENDAR_ICS_URLS", raising=False)
    assert asyncio.run(server.build_server().list_tools()) == []


@needs_mcp
def test_tool_calls_return_only_ok_and_say():
    feed = FakeFeed()
    try:
        with fake_environment(feed):
            app = server.build_server()
            for name, args in (("calendar_today", {}), ("calendar_upcoming", {"days": 2})):
                out = asyncio.run(app.call_tool(name, args))
                content = out[0] if isinstance(out, tuple) else out
                payload = json.loads(content[0].text)
                assert set(payload) == {"ok", "say"} and payload["ok"], (name, payload)
    finally:
        feed.close()


def test_selftest_passes_in_process(capsys):
    assert selftest() == 0
    assert "selftest passed" in capsys.readouterr().out


def test_selftest_runs_as_a_script_without_mcp():
    out = subprocess.run([sys.executable, str(CAL_DIR / "stackchan_calendar" / "server.py"), "--selftest"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "selftest passed" in out.stdout


def test_main_selftest_flag(capsys):
    assert server.main(["--selftest"]) == 0
    assert "selftest passed" in capsys.readouterr().out


@needs_mcp
def test_main_runs_the_server(monkeypatch):
    ran = []

    class App:
        def run(self):
            ran.append(1)

    monkeypatch.setattr(server, "build_server", lambda: App())
    assert server.main([]) == 0 and ran == [1]


def test_selftest_reports_a_failing_step(monkeypatch, capsys):
    monkeypatch.setattr(tools, "call", lambda *a, **k: {"ok": False, "say": "x", "data": {}})
    assert selftest() == 1
    assert "selftest FAIL" in capsys.readouterr().out


def test_selftest_reports_a_missing_feed_that_succeeds(monkeypatch, capsys):
    real = tools.call
    calls = []

    def fake(tool, args, **kw):
        calls.append(tool)
        return real(tool, args, **kw) if len(calls) <= 3 else {"ok": True, "say": "fine", "data": {}}

    monkeypatch.setattr(tools, "call", fake)
    assert selftest() == 1
    assert "missing feed" in capsys.readouterr().out
