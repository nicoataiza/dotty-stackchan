"""robot_camera / camera_stream: arming and stopping the Jenny live camera stream (plan 2026-12-07).

The admin route is fire-and-forget, so "on" must only report success once the sink has a fresh frame.
AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROBOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROBOT_DIR))

from stackchan_robot import profiles, server, tools  # noqa: E402
from stackchan_robot.selftest import FakeBackend, fake_environment  # noqa: E402

MCP = "/xiaozhi/admin/mcp-call"


class Base(unittest.TestCase):
    firmware = "nous-girl"

    def setUp(self) -> None:
        self.backend = FakeBackend()
        env = fake_environment(self.backend)
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        self.addCleanup(self.backend.close)
        patcher = mock.patch.dict(os.environ, {"STACKCHAN_FIRMWARE": self.firmware})
        patcher.start()
        self.addCleanup(patcher.stop)
        old = tools.STREAM_FIRST_FRAME_S
        tools.STREAM_FIRST_FRAME_S = 0.6
        self.addCleanup(setattr, tools, "STREAM_FIRST_FRAME_S", old)

    def arms(self):
        return [c["body"]["arguments"] for c in self.backend.calls
                if c["path"] == MCP and c["body"].get("tool") == "self.camera.stream"]

    def paths(self):
        return [c["path"] for c in self.backend.calls]


class TestArm(Base):
    def test_on_arms_with_default_minutes_and_ends_the_chat(self):
        res = tools.call("robot_camera", {"on": True}, 5.0)
        self.assertTrue(res["ok"], res)
        self.assertIn("5 minutes", res["say"])
        self.assertIn("stop the camera", res["say"])
        self.assertEqual(self.arms(), [{"on": True, "seconds": 300, "end_chat": True}])
        self.assertIn("/vision/stream/latest", self.paths())

    def test_missing_on_means_on_and_minutes_are_clamped(self):
        res = tools.call("robot_camera", {"minutes": 99}, 5.0)
        self.assertTrue(res["ok"])
        self.assertEqual(self.arms()[0]["seconds"], tools.STREAM_MINUTES_MAX * 60)
        self.backend.calls.clear()
        res = tools.call("robot_camera", {"minutes": 1}, 5.0)
        self.assertIn("1 minute.", res["say"].replace("1 minute ", "1 minute."))
        self.assertEqual(self.arms()[0]["seconds"], 60)

    def test_no_first_frame_is_a_failure_not_a_success(self):
        self.backend.stream_starts = False
        res = tools.call("robot_camera", {"on": True}, 5.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["data"]["error"], "no_first_frame")
        self.assertEqual(len(self.arms()), 1)

    def test_kid_mode_refuses_before_arming(self):
        self.backend.stream_kid_mode = True
        res = tools.call("robot_camera", {"on": True}, 5.0)
        self.assertFalse(res["ok"])
        self.assertIn("Kid Mode", res["say"])
        self.assertEqual(self.arms(), [])

    def test_already_streaming_does_not_arm_again(self):
        self.backend.stream_active = True
        res = tools.call("robot_camera", {"on": True}, 5.0)
        self.assertTrue(res["ok"])
        self.assertTrue(res["data"]["already"])
        self.assertEqual(self.arms(), [])

    def test_sink_down_or_robot_offline(self):
        self.backend.stream_status_code = 500
        res = tools.call("robot_camera", {"on": True}, 5.0)
        self.assertEqual(res["data"]["error"], "stream_sink_unreachable")
        self.backend.stream_status_code = 200
        self.backend.status[MCP] = 503
        res = tools.call("robot_camera", {"on": True}, 5.0)
        self.assertEqual(res["data"]["error"], "robot_offline")

    def test_bad_arguments_are_refused(self):
        for args in ({"on": "yes"}, {"on": 1}, {"minutes": "lots"}):
            res = tools.call("robot_camera", args, 5.0)
            self.assertFalse(res["ok"], args)
            self.assertEqual(res["data"]["error"], "bad_argument", args)
        self.assertEqual(self.arms(), [])

    def test_unconfigured_sink_url(self):
        with mock.patch.dict(os.environ, {"DOTTY_VISION_LATEST_URL": "http://x/somewhere"}):
            res = tools.call("robot_camera", {"on": True}, 5.0)
        self.assertEqual(res["data"]["error"], "vision_not_configured")


class TestStop(Base):
    def test_off_tells_the_robot_and_closes_the_sink(self):
        res = tools.call("robot_camera", {"on": False}, 5.0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["say"], "The camera is off.")
        self.assertEqual(self.arms(), [{"on": False}])
        self.assertIn("/vision/stream/stop", self.paths())

    def test_off_still_closes_the_sink_when_the_robot_is_offline(self):
        self.backend.status[MCP] = 503
        res = tools.call("robot_camera", {"on": False}, 5.0)
        self.assertFalse(res["ok"])
        self.assertIn("/vision/stream/stop", self.paths())


class TestDashboardSeam(Base):
    def test_camera_stream_does_not_end_the_chat_and_never_raises(self):
        res = tools.camera_stream(True, 3)
        self.assertTrue(res["ok"])
        self.assertEqual(self.arms(), [{"on": True, "seconds": 180, "end_chat": False}])
        self.assertFalse(tools.camera_stream("on")["ok"])
        with mock.patch.object(tools, "_camera", side_effect=RuntimeError("boom")):
            self.assertEqual(tools.camera_stream(True)["data"]["error"], "internal")


class TestStockFirmware(Base):
    firmware = "stock"

    def test_stock_cannot_stream(self):
        res = tools.call("robot_camera", {"on": True}, 5.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["data"]["error"], "unsupported_by_firmware")
        self.assertEqual(self.arms(), [])


class TestWiring(unittest.TestCase):
    def test_profile_and_budget(self):
        self.assertIsNone(profiles.PROFILES["stock"].camera_stream)
        self.assertEqual(profiles.PROFILES["nous-girl"].camera_stream(False, 0, True),
                         (MCP, {"tool": "self.camera.stream", "arguments": {"on": False}}))
        self.assertGreater(server._budget("robot_camera"), tools.STREAM_FIRST_FRAME_S)
        self.assertIn("robot_camera", tools.TOOLS)


if __name__ == "__main__":
    unittest.main()
