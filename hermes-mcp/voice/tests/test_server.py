"""MCP wrapper tests: tool list/schemas (DW-3.1) and the offline self-test (DW-3.4).

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

VOICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE_DIR))

from stackchan_voice import server, tools  # noqa: E402
from stackchan_voice.selftest import FakeBackend, fake_environment, selftest  # noqa: E402

try:
    import mcp  # noqa: F401
    HAVE_MCP = True
except ImportError:  # pragma: no cover
    HAVE_MCP = False

EXPECTED = {
    "remember": ["fact"], "remember_person": ["name", "fact"], "recall_person": ["name"],
    "memory_lookup": ["query"], "think_hard": ["question"], "play_song": ["name"], "take_photo": [],
}


@unittest.skipUnless(HAVE_MCP, "mcp package not installed")
class TestMcpServer(unittest.TestCase):
    def test_DW_3_1_server_lists_seven_tools_with_schemas(self):
        app = server.build_server()
        listed = asyncio.run(app.list_tools())
        self.assertEqual({t.name for t in listed}, set(EXPECTED))
        for t in listed:
            props = t.inputSchema.get("properties", {})
            self.assertEqual(sorted(props), sorted(EXPECTED[t.name]), t.name)
            self.assertEqual(sorted(t.inputSchema.get("required", [])), sorted(EXPECTED[t.name]), t.name)
            self.assertTrue(all(p["type"] == "string" for p in props.values()))
            self.assertTrue(t.description)

    def test_DW_3_1_tool_call_returns_ok_say_data_shape(self):
        backend = FakeBackend()
        self.addCleanup(backend.close)
        with tempfile.TemporaryDirectory() as mem, fake_environment(backend, mem):
            app = server.build_server()
            calls = {
                "remember": {"fact": "Dad likes tea"}, "remember_person": {"name": "Sam", "fact": "likes bikes"},
                "recall_person": {"name": "Sam"}, "memory_lookup": {"query": "tea"},
                "think_hard": {"question": "q"}, "play_song": {"name": "purr"}, "take_photo": {},
            }
            for name, args in calls.items():
                out = asyncio.run(app.call_tool(name, args))
                content = out[0] if isinstance(out, tuple) else out
                payload = json.loads(content[0].text)
                self.assertEqual(set(payload), {"ok", "say", "data"}, name)
                self.assertTrue(payload["ok"], (name, payload))


class TestBudgetsAndSelftest(unittest.TestCase):
    def test_budgets(self):
        import os
        self.assertEqual(server._budget("remember"), 8.0)
        self.assertEqual(server._budget("think_hard"), 25.0)
        os.environ["STACKCHAN_PHOTO_TIMEOUT_S"] = "9"
        self.addCleanup(os.environ.pop, "STACKCHAN_PHOTO_TIMEOUT_S", None)
        self.assertEqual(server._budget("take_photo"), 9.0)
        os.environ["STACKCHAN_PHOTO_TIMEOUT_S"] = "junk"
        self.assertEqual(server._budget("take_photo"), 20.0)

    def test_run_helper_passes_through_to_tools(self):
        r = asyncio.run(server._run("nope"))
        self.assertEqual(r["data"]["error"], "unknown_tool")

    def test_DW_3_4_selftest_passes_offline(self):
        self.assertEqual(selftest(), 0)

    def test_DW_3_4_selftest_cli_exit_code_without_mcp_needed(self):
        out = subprocess.run([sys.executable, "-I", str(VOICE_DIR / "stackchan_voice" / "server.py"), "--selftest"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("selftest passed", out.stdout)

    def test_selftest_reports_failure(self):
        orig = tools._HANDLERS["remember"]
        tools._HANDLERS["remember"] = lambda a: {"ok": False, "say": "x", "data": {}}
        self.addCleanup(tools._HANDLERS.__setitem__, "remember", orig)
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
