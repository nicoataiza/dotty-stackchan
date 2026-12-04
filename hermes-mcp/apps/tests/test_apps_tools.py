"""Voice tools and the MCP server for the focus timer. AI-drafted (Claude Sonnet 5.5); human review pending."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APPS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APPS_DIR))

from stackchan_apps import focus_timer as ft, server, tools  # noqa: E402

try:
    import mcp  # noqa: F401
    HAVE_MCP = True
except ImportError:  # pragma: no cover
    HAVE_MCP = False

SHAPE = {"ok", "say", "data"}
NAMES = {"focus_timer_start", "focus_timer_stop", "focus_timer_status", "focus_timer_extend"}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "focus-timer.json"
        self.now = [5_000_000.0]
        self.timer = ft.FocusTimer(self.path, lambda: self.now[0])

    def call(self, tool, args=None):
        res = tools.call(tool, args, self.timer)
        self.assertEqual(set(res), SHAPE)
        self.assertTrue(res["say"])
        return res


class TestTools(Base):
    def test_every_tool_has_a_spec_and_a_handler(self):
        self.assertEqual(set(tools.TOOLS), NAMES)
        self.assertEqual(set(tools._HANDLERS), NAMES)

    def test_start_then_status_then_stop_by_voice(self):
        res = self.call("focus_timer_start", {"minutes": 25, "label": "writing"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["say"], "Timer started for writing: 25 minutes.")
        self.assertEqual(res["data"]["source"], "voice")
        self.now[0] += 13 * 60
        res = self.call("focus_timer_status")
        self.assertEqual(res["say"], "The timer for writing has about 12 minutes left.")
        res = self.call("focus_timer_stop")
        self.assertEqual((res["ok"], res["say"]), (True, "Timer stopped with 12 minutes left."))
        self.assertEqual(self.timer.status()["state"], "stopped")
        self.assertEqual(self.call("focus_timer_status")["say"], "The timer for writing is stopped with 12 minutes left on it.")

    def test_state_set_from_the_phone_is_what_voice_reports(self):
        self.timer.start(50, source="phone")
        self.assertEqual(self.call("focus_timer_status")["say"], "The timer has about 50 minutes left.")
        self.assertTrue(self.call("focus_timer_stop")["data"]["changed"])
        self.assertEqual(self.timer.status()["source"], "voice")

    def test_status_when_idle_and_finished(self):
        self.assertEqual(self.call("focus_timer_status")["say"], "There's no timer set.")
        self.timer.start(1)
        self.now[0] += 60 + 20
        self.assertEqual(self.call("focus_timer_status")["say"], "The timer just finished.")
        self.now[0] += 5 * 60
        self.assertEqual(self.call("focus_timer_status")["say"], "The timer finished, 5 minutes ago.")

    def test_stop_with_nothing_running(self):
        res = self.call("focus_timer_stop")
        self.assertEqual((res["ok"], res["say"]), (True, "There's no timer running."))

    def test_restart_says_it_replaced_one(self):
        self.call("focus_timer_start", {"minutes": 25})
        self.assertIn("replaced", self.call("focus_timer_start", {"minutes": 10})["say"])

    def test_extend(self):
        self.call("focus_timer_start", {"minutes": 10})
        res = self.call("focus_timer_extend", {"minutes": 5})
        self.assertEqual((res["ok"], res["say"]), (True, "Added time. About 15 minutes left."))

    def test_refusals_are_spoken_not_raised(self):
        cases = [
            ("focus_timer_start", {"minutes": 0}, "minutes_out_of_range"),
            ("focus_timer_start", {"minutes": 999}, "minutes_out_of_range"),
            ("focus_timer_start", {"minutes": "a while"}, "bad_minutes"),
            ("focus_timer_start", {}, "bad_minutes"),
            ("focus_timer_start", {"minutes": 5, "label": "x" * 100}, "label_too_long"),
            ("focus_timer_start", {"minutes": 5, "label": 12}, "bad_label"),
            ("focus_timer_extend", {"minutes": 5}, "not_running"),
        ]
        for tool, args, code in cases:
            res = self.call(tool, args)
            self.assertEqual((res["ok"], res["data"]["error"]), (False, code), (tool, args))
        self.assertEqual(self.timer.status()["state"], "idle")

    def test_non_dict_args_and_unknown_tool(self):
        self.assertEqual(self.call("focus_timer_start", "25")["data"]["error"], "bad_minutes")
        res = self.call("rm_rf")
        self.assertEqual((res["ok"], res["data"]["error"]), (False, "unknown_tool"))

    def test_unexpected_failure_is_contained(self):
        with mock.patch.object(ft.FocusTimer, "status", side_effect=RuntimeError("boom")):
            res = self.call("focus_timer_status")
        self.assertEqual((res["ok"], res["data"]["error"]), (False, "internal"))

    def test_timer_comes_from_the_environment_when_not_injected(self):
        with mock.patch.dict(os.environ, {ft.ENV_FILE: str(self.path)}):
            self.assertTrue(tools.call("focus_timer_start", {"minutes": 5})["ok"])
            self.assertEqual(ft.FocusTimer(self.path).status()["state"], "running")
        with mock.patch.dict(os.environ, {ft.ENV_FILE: ""}):
            res = tools.call("focus_timer_status", {})
        self.assertEqual((res["ok"], res["data"]["error"]), (False, "not_configured"))

    def test_spoken_duration(self):
        cases = {0: "under a minute", 44: "under a minute", 45: "1 minute", 90: "2 minutes", 600: "10 minutes",
                 3540: "59 minutes", 3600: "1 hour", 3900: "1 hour 5 minutes", 7260: "2 hours 1 minute", -3: "under a minute"}
        for secs, want in cases.items():
            self.assertEqual(tools.spoken_duration(secs), want, secs)


@unittest.skipUnless(HAVE_MCP, "mcp package not installed")
class TestMcpServer(Base):
    def test_lists_exactly_the_timer_tools_with_schemas(self):
        listed = {t.name: t for t in asyncio.run(server.build_server().list_tools())}
        self.assertEqual(set(listed), NAMES)
        props = {n: set(t.inputSchema.get("properties", {})) for n, t in listed.items()}
        self.assertEqual(props, {"focus_timer_start": {"minutes", "label"}, "focus_timer_stop": set(),
                                 "focus_timer_status": set(), "focus_timer_extend": {"minutes"}})
        self.assertEqual(listed["focus_timer_start"].inputSchema["required"], ["minutes"])
        self.assertTrue(all(t.description for t in listed.values()))

    def test_calls_go_through_the_shared_state_and_show_the_model_only_ok_and_say(self):
        with mock.patch.dict(os.environ, {ft.ENV_FILE: str(self.path)}):
            app = server.build_server()

            def call(name, args=None):
                return asyncio.run(app.call_tool(name, args or {}))

            out = call("focus_timer_start", {"minutes": 25, "label": "essay"})
            self.assertIn("Timer started for essay", str(out))
            self.assertEqual(ft.FocusTimer(self.path).status()["state"], "running")
            self.assertIn("minutes left", str(call("focus_timer_status")))
            self.assertIn("Added time", str(call("focus_timer_extend", {"minutes": 5})))
            self.assertIn("Timer stopped", str(call("focus_timer_stop")))
            shown = json.loads(call("focus_timer_status")[0].text)
            self.assertEqual(set(shown), {"ok", "say"})  # `data` stays in the Python API

    def test_main_runs_the_server(self):
        with mock.patch.object(server, "build_server") as build:
            self.assertEqual(server.main(), 0)
        build.return_value.run.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
