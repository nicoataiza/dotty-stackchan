"""Firmware profile selection (STACKCHAN_FIRMWARE): which device command each robot tool sends on the stock
firmware and on Nous-Girl's. DW-9.2 (server-side fix part). AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROBOT_DIR = Path(__file__).resolve().parents[1]
REPO = ROBOT_DIR.parents[1]
sys.path.insert(0, str(ROBOT_DIR))

from stackchan_robot import profiles, tools  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_robot_tools import HEAD, LED, Base  # noqa: E402


def manifest(profile: profiles.Profile) -> dict:
    return {t["name"]: t for t in json.loads((REPO / "docs" / profile.manifest).read_text(encoding="utf-8"))}


class NousBase(Base):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"STACKCHAN_FIRMWARE": "nous-girl"})
        patcher.start()
        self.addCleanup(patcher.stop)


class TestSelection(unittest.TestCase):
    def test_default_and_blank_are_stock(self):
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop("STACKCHAN_FIRMWARE", None)
            self.assertEqual(profiles.active().name, "stock")
            os.environ["STACKCHAN_FIRMWARE"] = "  "
            self.assertEqual(profiles.active().name, "stock")

    def test_names_are_case_and_space_insensitive(self):
        with mock.patch.dict(os.environ, {"STACKCHAN_FIRMWARE": " Nous-Girl "}):
            self.assertEqual(profiles.active().name, "nous-girl")

    def test_unknown_profile_raises(self):
        with mock.patch.dict(os.environ, {"STACKCHAN_FIRMWARE": "mystery"}):
            with self.assertRaises(profiles.UnknownProfile):
                profiles.active()


class TestManifests(unittest.TestCase):
    def test_every_device_tool_a_profile_names_is_in_its_manifest(self):
        source = (ROBOT_DIR / "stackchan_robot/profiles.py").read_text()
        stock_part, nous_part = source.split("def _nous_led")
        nous_names = set(re.findall(r'"(self\.[a-z_.]+)"', nous_part))
        self.assertEqual(nous_names, {"self.led.off", "self.led.auto", "self.led.set_color", "self.servo.set_angles",
                                      "self.camera.take_photo", "self.camera.stream"})
        self.assertLessEqual(nous_names, set(manifest(profiles.PROFILES["nous-girl"])))

    def test_nous_girl_argument_names_and_limits_match_its_manifest(self):
        tools_by_name = manifest(profiles.PROFILES["nous-girl"])
        set_color = tools_by_name["self.led.set_color"]["inputSchema"]["properties"]
        self.assertEqual(set(set_color), {"r", "g", "b", "bright"})
        self.assertEqual({set_color[k]["maximum"] for k in "rgb"}, {255})
        self.assertEqual(set_color["bright"]["maximum"], 100)
        angles = tools_by_name["self.servo.set_angles"]["inputSchema"]
        self.assertEqual(set(angles["required"]), {"yaw", "pitch"})
        self.assertLessEqual(tools.YAW_MAX, angles["properties"]["yaw"]["maximum"])
        self.assertGreaterEqual(tools.YAW_MIN, angles["properties"]["yaw"]["minimum"])
        self.assertGreaterEqual(tools.PITCH_MIN, angles["properties"]["pitch"]["minimum"])
        self.assertLessEqual(tools.PITCH_MAX, angles["properties"]["pitch"]["maximum"])

    def test_every_nous_girl_command_is_in_the_server_allow_list(self):
        allow = (REPO / "custom-providers/xiaozhi-patches/device_command.py").read_text()
        for name in ("self.led.set_color", "self.led.off", "self.led.auto", "self.servo.set_angles"):
            self.assertIn(f'"{name}"', allow)

    def test_manifest_files_are_complete_json(self):
        for profile in profiles.PROFILES.values():
            for tool in manifest(profile).values():
                self.assertEqual(set(tool), {"name", "description", "inputSchema"})
                self.assertTrue(tool["description"])


class TestPlaceholderAndRefusal(Base):
    def test_unexpanded_placeholder_means_stock(self):
        with mock.patch.dict(os.environ, {"STACKCHAN_FIRMWARE": "${STACKCHAN_FIRMWARE}"}):
            self.assertEqual(profiles.active().name, "stock")

    def test_a_409_from_the_route_is_spoken_as_unsupported_not_success(self):
        self.backend.status[HEAD] = 409
        self.backend.status[LED] = 409
        for tool, args in (("robot_look", {"yaw": 1, "pitch": 5}), ("robot_lights", {"color": "red"})):
            res = self.call(tool, args)
            self.assertFalse(res["ok"])
            self.assertEqual(res["data"]["error"], "unsupported_by_device")


class TestNousGirlCommands(NousBase):
    def test_DW_9_2_lights_use_led_set_color_with_full_range_channels(self):
        self.call("robot_lights", {"color": "red", "brightness": 80})
        sent = self.sent(LED)[-1]["body"]
        self.assertEqual(sent, {"tool": "self.led.set_color", "arguments": {"r": 255, "g": 0, "b": 0, "bright": 100}})

    def test_lights_at_half_brightness_scale_the_channels(self):
        self.call("robot_lights", {"color": "white", "brightness": 40})
        args = self.led()
        self.assertEqual((args["r"], args["g"], args["b"]), (128, 128, 128))

    def test_DW_9_2_lights_off_uses_led_off(self):
        self.call("robot_lights", {"off": True})
        self.assertEqual(self.sent(LED)[-1]["body"], {"tool": "self.led.off", "arguments": {}})

    def test_DW_9_2_set_led_zero_restores_automatic_colours(self):
        self.assertTrue(tools.set_led(0, 0, 0)["ok"])
        self.assertEqual(self.sent(LED)[-1]["body"], {"tool": "self.led.auto", "arguments": {}})

    def test_set_led_colour_converts_to_the_wider_range(self):
        self.assertTrue(tools.set_led(168, 84, 0)["ok"])
        self.assertEqual(self.led(), {"r": 255, "g": 128, "b": 0, "bright": 100})

    def test_DW_9_2_look_uses_servo_set_angles_through_mcp_call_not_the_stock_route(self):
        res = self.call("robot_look", {"yaw": 200, "pitch": 1})
        self.assertTrue(res["ok"])
        self.assertEqual(self.sent(HEAD), [])
        self.assertEqual(self.sent(LED)[-1]["body"],
                         {"tool": "self.servo.set_angles", "arguments": {"yaw": 90, "pitch": 3}})


class TestStockUnchanged(Base):
    def test_stock_still_uses_robot_commands(self):
        with mock.patch.dict(os.environ, {"STACKCHAN_FIRMWARE": "stock"}):
            self.call("robot_lights", {"color": "green"})
            self.assertEqual(self.sent(LED)[-1]["body"]["tool"], "self.robot.set_led_color")
            self.call("robot_look", {"yaw": 5, "pitch": 20})
            self.assertEqual(self.sent(HEAD)[-1]["body"], {"yaw": 5, "pitch": 20, "speed": 150})


class TestUnknownProfileFailsClosed(Base):
    def test_every_body_command_is_refused_and_nothing_is_sent(self):
        with mock.patch.dict(os.environ, {"STACKCHAN_FIRMWARE": "mystery"}):
            for tool, args in (("robot_lights", {"color": "red"}), ("robot_look", {"yaw": 1, "pitch": 5})):
                res = self.call(tool, args)
                self.assertFalse(res["ok"])
                self.assertEqual(res["data"]["error"], "bad_firmware")
            self.assertFalse(tools.set_led(1, 2, 3)["ok"])
        self.assertEqual(self.backend.calls, [])


if __name__ == "__main__":
    unittest.main()
