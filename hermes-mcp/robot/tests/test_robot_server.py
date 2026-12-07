"""MCP wrapper tests: tool list/schemas (DW-4.3) and the offline self-test.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROBOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROBOT_DIR))

from stackchan_robot import server, tools  # noqa: E402
from stackchan_robot.selftest import FakeBackend, fake_environment, selftest  # noqa: E402

try:
    import mcp  # noqa: F401
    HAVE_MCP = True
except ImportError:  # pragma: no cover
    HAVE_MCP = False

EXPECTED = {"robot_lights": [], "robot_look": ["yaw", "pitch"], "robot_what_do_you_see": ["question"], "robot_camera": []}
PROPS = {"robot_lights": {"color", "brightness", "off"}, "robot_look": {"yaw", "pitch"}, "robot_what_do_you_see": {"question"},
         "robot_camera": {"on", "minutes"}}


@unittest.skipUnless(HAVE_MCP, "mcp package not installed")
class TestMcpServer(unittest.TestCase):
    def test_DW_4_3_server_lists_exactly_the_included_tools(self):
        listed = asyncio.run(server.build_server().list_tools())
        self.assertEqual({t.name for t in listed}, set(EXPECTED))
        for t in listed:
            self.assertEqual(set(t.inputSchema.get("properties", {})), PROPS[t.name], t.name)
            self.assertEqual(sorted(t.inputSchema.get("required", [])), sorted(EXPECTED[t.name]), t.name)
            self.assertTrue(t.description)

    def test_DW_4_3_tool_call_returns_only_ok_and_say(self):
        backend = FakeBackend()
        self.addCleanup(backend.close)
        with fake_environment(backend):
            app = server.build_server()
            calls = {"robot_lights": {"color": "red"}, "robot_look": {"yaw": 5, "pitch": 20},
                     "robot_what_do_you_see": {"question": "what?"}}
            for name, args in calls.items():
                out = asyncio.run(app.call_tool(name, args))
                content = out[0] if isinstance(out, tuple) else out
                payload = json.loads(content[0].text)
                self.assertEqual(set(payload), {"ok", "say"}, name)
                self.assertTrue(payload["ok"], (name, payload))


class TestBudgetsAndSelftest(unittest.TestCase):
    def test_budgets(self):
        self.assertEqual(server._budget("robot_look"), 5.0)
        self.assertEqual(server._budget("robot_what_do_you_see"), 25.0)
        os.environ["STACKCHAN_PHOTO_TIMEOUT_S"] = "9"
        self.addCleanup(os.environ.pop, "STACKCHAN_PHOTO_TIMEOUT_S", None)
        self.assertEqual(server._budget("robot_what_do_you_see"), 9.0)
        os.environ["STACKCHAN_PHOTO_TIMEOUT_S"] = "junk"
        self.assertEqual(server._budget("robot_what_do_you_see"), 25.0)

    def test_run_helper_strips_data(self):
        self.assertEqual(set(asyncio.run(server._run("nope"))), {"ok", "say"})

    def test_selftest_passes_offline(self):
        self.assertEqual(selftest(), 0)

    def test_main_selftest_flag(self):
        self.assertEqual(server.main(["--selftest"]), 0)

    def test_selftest_cli_exit_code_without_mcp_needed(self):
        out = subprocess.run([sys.executable, "-I", str(ROBOT_DIR / "stackchan_robot" / "server.py"), "--selftest"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("selftest passed", out.stdout)

    def test_selftest_reports_failure(self):
        orig = tools._HANDLERS["robot_look"]
        tools._HANDLERS["robot_look"] = lambda a, d: {"ok": False, "say": "x", "data": {}}
        self.addCleanup(tools._HANDLERS.__setitem__, "robot_look", orig)
        self.assertEqual(selftest(), 1)

    def test_main_runs_server_without_selftest_flag(self):
        orig = server.build_server
        ran = []
        server.build_server = lambda: type("S", (), {"run": lambda self: ran.append(1)})()
        self.addCleanup(setattr, server, "build_server", orig)
        self.assertEqual(server.main([]), 0)
        self.assertEqual(ran, [1])


if __name__ == "__main__":
    unittest.main()
