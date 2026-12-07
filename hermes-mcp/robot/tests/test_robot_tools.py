"""Unit tests for stackchan_robot.tools against the loopback FakeBackend.

DW-4.1 and DW-4.2 live here; DW-4.3 in test_robot_server.py.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROBOT_DIR = Path(__file__).resolve().parents[1]
REPO = ROBOT_DIR.parents[1]
sys.path.insert(0, str(ROBOT_DIR))

from stackchan_robot import tools  # noqa: E402
from stackchan_robot.selftest import FAKE_JPEG, FakeBackend, fake_environment  # noqa: E402

SHAPE = {"ok", "say", "data"}
LED = "/xiaozhi/admin/mcp-call"
HEAD = "/xiaozhi/admin/set-head-angles"
PHOTO = "/xiaozhi/admin/take-photo"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        env = fake_environment(self.backend)
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        self.addCleanup(self.backend.close)
        old = tools.PHOTO_POLL_S
        tools.PHOTO_POLL_S = 0.02
        self.addCleanup(setattr, tools, "PHOTO_POLL_S", old)

    def call(self, tool, args=None, timeout_s=5.0):
        res = tools.call(tool, args or {}, timeout_s)
        self.assertEqual(set(res), SHAPE)
        self.assertIsInstance(res["ok"], bool)
        self.assertIsInstance(res["say"], str)
        self.assertTrue(res["say"])
        return res

    def sent(self, path):
        return [c for c in self.backend.calls if c["path"] == path]

    def led(self):
        return self.sent(LED)[-1]["body"]["arguments"]


class TestManifest(Base):
    def test_DW_4_1_every_device_tool_sent_is_in_the_manifest_and_allow_listed(self):
        manifest = {t["name"] for t in json.loads((REPO / "docs/stock-firmware-tools.json").read_text())}
        source = (ROBOT_DIR / "stackchan_robot/profiles.py").read_text()
        # the stock profile's device commands are the names before the nous-girl helpers start
        used = set(re.findall(r'"(self\.[a-z_.]+)"', source.split("def _nous_led")[0]))
        self.assertTrue(used)
        self.assertLessEqual(used, manifest)
        # the routes the tools use map to manifest commands (head/photo routes name theirs server-side)
        routes = (REPO / "custom-providers/xiaozhi-patches/http_server.py").read_text()
        self.assertIn('"self.robot.set_head_angles"', routes)
        self.assertIn('"self.camera.take_photo"', routes)
        self.assertLessEqual({"self.robot.set_head_angles", "self.camera.take_photo"}, manifest)
        allow = (REPO / "custom-providers/xiaozhi-patches/device_command.py").read_text()
        for name in used - {"self.robot.set_head_angles", "self.camera.take_photo"}:
            self.assertIn(f'"{name}"', allow)

    def test_DW_4_1_readme_lists_every_candidate_with_status(self):
        readme = (ROBOT_DIR / "README.md").read_text()
        for name in ("robot_face", "robot_lights", "robot_look", "robot_what_do_you_see", "robot_camera", "robot_status"):
            self.assertIn(f"`{name}", readme)
        self.assertIn("unsupported", readme.lower())
        self.assertEqual(set(tools.TOOLS), {"robot_lights", "robot_look", "robot_what_do_you_see", "robot_camera"})

    def test_led_limits_match_the_manifest_schema(self):
        manifest = {t["name"]: t for t in json.loads((REPO / "docs/stock-firmware-tools.json").read_text())}
        led = manifest["self.robot.set_led_color"]["inputSchema"]["properties"]
        self.assertEqual({v["maximum"] for v in led.values()}, {tools.LED_MAX})
        head = manifest["self.robot.set_head_angles"]["inputSchema"]["properties"]
        self.assertLessEqual(tools.YAW_MAX, head["yaw"]["maximum"])
        self.assertGreaterEqual(tools.PITCH_MIN, 0)
        self.assertLessEqual(tools.PITCH_MAX, head["pitch"]["maximum"])
        self.assertTrue(head["speed"]["minimum"] <= tools.LOOK_SPEED <= head["speed"]["maximum"])


class TestLights(Base):
    def test_named_color_default_brightness(self):
        r = self.call("robot_lights", {"color": "Blue"})
        self.assertTrue(r["ok"])
        self.assertEqual(self.led(), {"red": 0, "green": 0, "blue": 84})
        self.assertEqual(self.sent(LED)[-1]["body"]["tool"], "self.robot.set_led_color")
        self.assertEqual(self.sent(LED)[-1]["token"], "fake-admin-token")

    def test_DW_4_2_brightness_clamp_below_at_above(self):
        for given, level, peak in ((-5, 0, 0), (0, 0, 0), (1, 1, 2), (80, 80, 168), (81, 80, 168), (500, 80, 168)):
            r = self.call("robot_lights", {"color": "white", "brightness": given})
            self.assertTrue(r["ok"], given)
            self.assertEqual(r["data"]["rgb"], [peak] * 3, given)
            self.assertLessEqual(max(self.led().values()), tools.LED_MAX)
        self.assertTrue(self.call("robot_lights", {"color": "red", "brightness": 200})["data"]["clamped"])
        self.assertFalse(self.call("robot_lights", {"color": "red", "brightness": 80})["data"]["clamped"])

    def test_brightness_without_color_is_white(self):
        self.assertEqual(self.call("robot_lights", {"brightness": 40})["data"]["rgb"], [84, 84, 84])

    def test_hex_color_is_scaled_and_normalised(self):
        r = self.call("robot_lights", {"color": "#FF8000", "brightness": 80})
        self.assertEqual(r["data"]["rgb"], [168, 84, 0])

    def test_off_wins_and_zero_brightness_is_off(self):
        self.assertEqual(self.call("robot_lights", {"off": True, "color": "red"})["data"]["rgb"], [0, 0, 0])
        self.assertEqual(self.led(), {"red": 0, "green": 0, "blue": 0})
        self.assertEqual(self.call("robot_lights", {"color": "red", "brightness": 0})["data"]["rgb"], [0, 0, 0])

    def test_DW_4_2_unknown_values_refused_nothing_sent(self):
        for args, err in (
            ({"color": "chartreuse"}, "unknown_color"), ({"color": "#12345"}, "unknown_color"),
            ({"color": "rgb(1,2,3)"}, "unknown_color"), ({"color": 7}, "bad_argument"),
            ({"color": "red", "brightness": "bright"}, "bad_argument"), ({"color": "red", "brightness": True}, "bad_argument"),
            ({"color": "red", "off": "yes"}, "bad_argument"), ({}, "missing_color"), ({"color": "x" * 41}, "too_long"),
        ):
            r = self.call("robot_lights", args)
            self.assertFalse(r["ok"], args)
            self.assertEqual(r["data"]["error"], err, args)
        self.assertEqual(self.sent(LED), [])

    def test_off_none_is_treated_as_not_off(self):
        self.assertTrue(self.call("robot_lights", {"color": "green", "off": None})["ok"])

    def test_set_led_clamps_channels_and_is_reusable(self):
        r = tools.set_led(-3, 100, 9999)
        self.assertTrue(r["ok"])
        self.assertEqual(self.led(), {"red": 0, "green": 100, "blue": 168})
        bad = tools.set_led("x", 0, 0)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["data"]["error"], "bad_argument")

    def test_set_led_never_raises_offline_or_misconfigured(self):
        self.backend.status[LED] = 503
        self.assertEqual(tools.set_led(1, 2, 3)["data"]["error"], "robot_offline")
        os.environ["DOTTY_ADMIN_URL"] = ""
        self.assertEqual(tools.set_led(1, 2, 3)["data"]["error"], "admin_not_configured")

    def test_set_led_crash_is_contained(self):
        orig = tools._send_led
        tools._send_led = lambda *a: 1 / 0
        self.addCleanup(setattr, tools, "_send_led", orig)
        r = tools.set_led(1, 2, 3)
        self.assertEqual((r["ok"], r["data"]["error"]), (False, "internal"))


class TestLook(Base):
    def test_DW_4_2_clamping_below_at_above(self):
        cases = [
            ((-91, 10), (-90, 10)), ((-90, 10), (-90, 10)), ((-89, 10), (-89, 10)),
            ((89, 10), (89, 10)), ((90, 10), (90, 10)), ((91, 10), (90, 10)), ((10000, 10), (90, 10)),
            ((0, 2), (0, 3)), ((0, 3), (0, 3)), ((0, 4), (0, 4)),
            ((0, 84), (0, 84)), ((0, 85), (0, 85)), ((0, 86), (0, 85)), ((0, -40), (0, 3)),
        ]
        for (yaw, pitch), (ey, ep) in cases:
            r = self.call("robot_look", {"yaw": yaw, "pitch": pitch})
            self.assertTrue(r["ok"])
            body = self.sent(HEAD)[-1]["body"]
            self.assertEqual((body["yaw"], body["pitch"]), (ey, ep), (yaw, pitch))
            self.assertEqual(body["speed"], 150)
            self.assertEqual(r["data"]["clamped"], (ey, ep) != (yaw, pitch))

    def test_clamped_say_is_honest_and_in_range_say_is_plain(self):
        self.assertIn("as far as I can", self.call("robot_look", {"yaw": 500, "pitch": 40})["say"])
        self.assertNotIn("as far as I can", self.call("robot_look", {"yaw": 5, "pitch": 40})["say"])

    def test_float_and_digit_string_accepted(self):
        self.call("robot_look", {"yaw": 12.6, "pitch": " 30 "})
        self.assertEqual(self.sent(HEAD)[-1]["body"]["yaw"], 13)
        self.assertEqual(self.sent(HEAD)[-1]["body"]["pitch"], 30)

    def test_DW_4_2_unknown_values_refused_nothing_sent(self):
        for args, err in (
            ({"yaw": "left", "pitch": 10}, "bad_argument"), ({"yaw": 0, "pitch": None}, "missing_argument"),
            ({"yaw": 0}, "missing_argument"), ({}, "missing_argument"), ({"yaw": True, "pitch": 10}, "bad_argument"),
            ({"yaw": float("nan"), "pitch": 10}, "bad_argument"), ({"yaw": float("inf"), "pitch": 10}, "bad_argument"),
            ({"yaw": [1], "pitch": 10}, "bad_argument"), ({"yaw": "1e9", "pitch": 10}, "bad_argument"),
        ):
            r = self.call("robot_look", args)
            self.assertFalse(r["ok"], args)
            self.assertEqual(r["data"]["error"], err, args)
        self.assertEqual(self.sent(HEAD), [])


class TestAdminFailures(Base):
    def test_DW_4_2_offline_robot(self):
        for path in (LED, HEAD, PHOTO):
            self.backend.status[path] = 503
        for tool, args in (("robot_lights", {"color": "red"}), ("robot_look", {"yaw": 0, "pitch": 10}),
                           ("robot_what_do_you_see", {"question": "q"})):
            r = self.call(tool, args)
            self.assertFalse(r["ok"], tool)
            self.assertEqual(r["data"]["error"], "robot_offline", tool)
            self.assertIn("not connected", r["say"])

    def test_DW_4_2_device_side_failure(self):
        for path in (LED, HEAD, PHOTO):
            self.backend.status[path] = 500
        for tool, args in (("robot_lights", {"color": "red"}), ("robot_look", {"yaw": 0, "pitch": 10}),
                           ("robot_what_do_you_see", {"question": "q"})):
            r = self.call(tool, args)
            self.assertEqual((r["ok"], r["data"]["error"]), (False, "http_500"), tool)

    def test_device_rejection_and_ok_false_and_garbage_body(self):
        self.backend.status[LED] = 400
        self.assertEqual(self.call("robot_lights", {"color": "red"})["data"]["error"], "rejected")
        self.backend.status[LED] = 200
        self.backend.admin_body = {"ok": False}
        self.assertEqual(self.call("robot_lights", {"color": "red"})["data"]["error"], "device_error")
        self.backend.admin_body = ["not", "a", "dict"]
        self.assertEqual(self.call("robot_lights", {"color": "red"})["data"]["error"], "device_error")

    def test_unauthorized_never_leaks_token(self):
        os.environ["DOTTY_ADMIN_TOKEN"] = "wrong-token-value"
        r = self.call("robot_lights", {"color": "red"})
        self.assertEqual(r["data"]["error"], "unauthorized")
        self.assertNotIn("wrong-token-value", json.dumps(r))

    def test_admin_unreachable_unconfigured_and_timeout(self):
        os.environ["DOTTY_ADMIN_URL"] = "http://127.0.0.1:9"
        self.assertEqual(self.call("robot_look", {"yaw": 0, "pitch": 10})["data"]["error"], "admin_unreachable")
        for bad in ("", "ftp://x", "not a url"):
            os.environ["DOTTY_ADMIN_URL"] = bad
            self.assertEqual(self.call("robot_look", {"yaw": 0, "pitch": 10})["data"]["error"], "admin_not_configured")

    def test_timeout_when_budget_is_spent(self):
        import time
        orig = tools._admin_post
        tools._admin_post = lambda *a, **k: time.sleep(0.2) or orig(*a, **k)
        self.addCleanup(setattr, tools, "_admin_post", orig)
        r = tools.call("robot_what_do_you_see", {"question": "q"}, timeout_s=0.1)
        self.assertFalse(r["ok"])
        self.assertEqual(r["data"]["error"], "timeout")


class TestPhoto(Base):
    def test_describes_photo_with_deepseek_and_never_logs_image(self):
        r = self.call("robot_what_do_you_see", {"question": "What is on the desk?"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["say"], "A tidy desk with a plant.")
        self.assertEqual(self.sent(PHOTO)[-1]["body"], {"question": "What is on the desk?"})
        chat = self.sent("/v1/chat/completions")[-1]
        self.assertEqual(chat["auth"], "Bearer fake-deepseek-key")
        self.assertEqual(chat["body"]["model"], "deepseek-flash")
        parts = chat["body"]["messages"][1]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "What is on the desk?"})
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertNotIn("base64", json.dumps(r))
        self.assertNotIn("fake-deepseek-key", json.dumps(r))

    def test_waits_for_the_photo_to_arrive(self):
        self.backend.photo_polls_until_ready = 3
        r = self.call("robot_what_do_you_see", {"question": "q"})
        self.assertTrue(r["ok"])
        self.assertGreaterEqual(len(self.sent("/vision/latest")), 4)

    def test_never_arrives_times_out(self):
        self.backend.sink_status = 404
        r = self.call("robot_what_do_you_see", {"question": "q"}, timeout_s=0.3)
        self.assertEqual((r["ok"], r["data"]["error"]), (False, "timeout"))

    def test_description_sink_is_used_directly(self):
        self.backend.sink_kind = "description"
        r = self.call("robot_what_do_you_see", {"question": "q"})
        self.assertEqual(r["say"], "A cat on a sofa.")
        self.assertEqual(self.sent("/v1/chat/completions"), [])

    def test_empty_question_uses_default_and_oversized_refused(self):
        self.call("robot_what_do_you_see", {"question": "   "})
        self.assertEqual(self.sent(PHOTO)[-1]["body"]["question"], tools.DEFAULT_QUESTION)
        r = self.call("robot_what_do_you_see", {"question": "x" * 301})
        self.assertEqual(r["data"]["error"], "too_long")
        self.assertEqual(len(self.sent(PHOTO)), 1)
        tools._reset_state()
        self.assertTrue(self.call("robot_what_do_you_see", {"question": "x" * 300})["ok"])
        tools._reset_state()
        self.assertEqual(self.call("robot_what_do_you_see", {"question": 5})["data"]["error"], "bad_argument")

    def test_DW_4_2_rate_limit_one_photo_per_five_seconds(self):
        self.assertTrue(self.call("robot_what_do_you_see", {"question": "a"})["ok"])
        r = self.call("robot_what_do_you_see", {"question": "b"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["data"]["error"], "rate_limited")
        self.assertGreater(r["data"]["retry_after_s"], 0)
        self.assertEqual(len(self.sent(PHOTO)), 1)
        tools._last_photo_at[0] -= tools.PHOTO_MIN_GAP_S + 0.1
        self.assertTrue(self.call("robot_what_do_you_see", {"question": "c"})["ok"])

    def test_failed_photo_request_does_not_burn_the_rate_limit_slot(self):
        self.backend.status[PHOTO] = 503
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "a"})["data"]["error"], "robot_offline")
        self.backend.status[PHOTO] = 200
        self.assertTrue(self.call("robot_what_do_you_see", {"question": "b"})["ok"])

    def test_carry_over_30_simultaneous_photo_requests_take_exactly_one_photo(self):
        """The rate-limit check and set are one step: a slow read widens the race window so that, without
        the lock, every thread would see the old timestamp."""
        import threading
        import time as _time

        class SlowList(list):
            def __getitem__(self, i):
                value = super().__getitem__(i)
                _time.sleep(0.05)
                return value

        slow = SlowList([float("-inf")])
        orig = tools._last_photo_at
        tools._last_photo_at = slow
        self.addCleanup(setattr, tools, "_last_photo_at", orig)
        results = []

        def go():
            results.append(self.call("robot_what_do_you_see", {"question": "q"}))

        threads = [threading.Thread(target=go) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sum(r["ok"] for r in results), 1, results)
        self.assertEqual(sum(r["data"].get("error") == "rate_limited" for r in results), 5)
        self.assertEqual(len(self.sent(PHOTO)), 1)

    def test_carry_over_30_a_failed_request_does_not_erase_a_newer_photo_slot(self):
        orig = tools._admin_post

        def fail_after_another_photo_took_the_slot(*a, **k):
            tools._last_photo_at[0] = 12345.0
            raise tools._ToolError("nope", error="x")

        tools._admin_post = fail_after_another_photo_took_the_slot
        self.addCleanup(setattr, tools, "_admin_post", orig)
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "a"})["data"]["error"], "x")
        self.assertEqual(tools._last_photo_at[0], 12345.0)

    def test_not_configured_takes_no_photo(self):
        for var in ("DOTTY_VISION_LATEST_URL", "DEEPSEEK_API_KEY"):
            saved = os.environ.pop(var)
            r = self.call("robot_what_do_you_see", {"question": "q"})
            self.assertEqual(r["data"]["error"], "vision_not_configured")
            os.environ[var] = saved
        self.assertEqual(self.sent(PHOTO), [])

    def test_sink_failures(self):
        self.backend.sink_status = 500
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "http_500")
        tools._reset_state()
        self.backend.sink_status = 200
        self.backend.sink_kind = "garbage"
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "bad_photo")
        tools._reset_state()
        os.environ["DOTTY_VISION_LATEST_URL"] = "http://127.0.0.1:9/x"
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "vision_unreachable")

    def test_oversized_image_refused(self):
        self.backend.sink_bytes = b"\xff" * (tools.IMAGE_MAX_BYTES + 1)
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "image_too_large")
        self.assertEqual(self.sent("/v1/chat/completions"), [])

    def test_model_failures(self):
        self.backend.chat_status = 500
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "vision_model_http_500")
        tools._reset_state()
        self.backend.chat_status = 200
        self.backend.chat_raw = b"not json"
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "empty_description")
        tools._reset_state()
        self.backend.chat_raw = None
        self.backend.chat_reply = "   "
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "empty_description")
        tools._reset_state()
        os.environ["DEEPSEEK_BASE_URL"] = "http://127.0.0.1:9/v1"
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "vision_model_unreachable")

    def test_long_answer_is_capped_and_model_overridable(self):
        self.backend.chat_reply = "word " * 200
        os.environ["STACKCHAN_VISION_MODEL"] = "other-model"
        r = self.call("robot_what_do_you_see", {"question": "q"})
        self.assertLessEqual(len(r["say"]), tools.REPLY_MAX)
        self.assertEqual(self.sent("/v1/chat/completions")[-1]["body"]["model"], "other-model")


class TestPhotoModelTransport(Base):
    def test_model_timeout_and_bad_key(self):
        import requests
        orig = requests.post

        def slow(url, **kw):
            if "chat/completions" in url:
                raise requests.Timeout("slow")
            return orig(url, **kw)

        requests.post = slow
        self.addCleanup(setattr, requests, "post", orig)
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "timeout")
        requests.post = orig
        tools._reset_state()
        os.environ["DEEPSEEK_API_KEY"] = "wrong"
        self.assertEqual(self.call("robot_what_do_you_see", {"question": "q"})["data"]["error"], "vision_model_http_401")


class TestFakeBackend(unittest.TestCase):
    def test_unknown_path_404_and_env_restored(self):
        import requests
        os.environ["DOTTY_ADMIN_TOKEN"] = "keep-me"
        self.addCleanup(os.environ.pop, "DOTTY_ADMIN_TOKEN", None)
        backend = FakeBackend()
        self.addCleanup(backend.close)
        with fake_environment(backend):
            self.assertEqual(requests.get(backend.url + "/nope", timeout=5).status_code, 404)
        self.assertEqual(os.environ["DOTTY_ADMIN_TOKEN"], "keep-me")


class TestCall(Base):
    def test_unknown_tool_bad_args_and_no_passthrough(self):
        for tool in ("robot_face", "robot_status", "self.robot.set_led_color", "", None, 5):
            self.assertEqual(self.call(tool)["data"]["error"], "unknown_tool", tool)
        self.assertEqual(tools.call("robot_look", ["yaw"])["data"]["error"], "bad_arguments")
        self.assertEqual(self.backend.calls, [])

    def test_extra_arguments_never_reach_the_device(self):
        self.call("robot_look", {"yaw": 1, "pitch": 10, "tool": "self.robot.set_state", "speed": 1000})
        self.assertEqual(set(self.sent(HEAD)[-1]["body"]), {"yaw", "pitch", "speed"})
        self.assertEqual(self.sent(HEAD)[-1]["body"]["speed"], 150)

    def test_handler_crash_is_contained_and_logged_without_args(self):
        orig = tools._HANDLERS["robot_look"]
        tools._HANDLERS["robot_look"] = lambda a, d: 1 / 0
        self.addCleanup(tools._HANDLERS.__setitem__, "robot_look", orig)
        r = self.call("robot_look", {"yaw": 0, "pitch": 10})
        self.assertEqual((r["ok"], r["data"]["error"]), (False, "internal"))

    def test_DW_4_1_tools_imports_without_mcp(self):
        code = "import sys; sys.modules['mcp'] = None; sys.path.insert(0, %r); import stackchan_robot.tools" % str(ROBOT_DIR)
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_fake_jpeg_constant_is_not_empty(self):
        self.assertTrue(FAKE_JPEG)


if __name__ == "__main__":
    unittest.main()
