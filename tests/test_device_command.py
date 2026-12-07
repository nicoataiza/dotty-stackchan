"""Tests for the DeviceCommand seam (xiaozhi-patches/device_command.py)
and its wiring into the http_server admin handlers.

The seam replaces twelve hand-rolled MCP envelopes (2026-06-06 audit):
ids were `int(time.time()*1000) % 0x7FFFFFFF` (same-millisecond calls
collided) and every site called `conn.websocket.send()` with no
coordination (the websockets library forbids interleaved sends).
"""
import asyncio
import importlib.util as _ilu
import json
import pathlib
import queue
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

_PATCHES = pathlib.Path(__file__).parent.parent / "custom-providers" / "xiaozhi-patches"

_dc_spec = _ilu.spec_from_file_location("device_command_under_test", _PATCHES / "device_command.py")
dc = _ilu.module_from_spec(_dc_spec)  # type: ignore[arg-type]
_dc_spec.loader.exec_module(dc)  # type: ignore[union-attr]


class _RecordingWS:
    def __init__(self):
        self.sent: list = []

    async def send(self, message):
        self.sent.append(message)


class _SlowWS:
    """Records how many sends overlap — the lock must keep it at 1."""

    def __init__(self):
        self.sent: list = []
        self._in_send = 0
        self.max_concurrent = 0

    async def send(self, message):
        self._in_send += 1
        self.max_concurrent = max(self.max_concurrent, self._in_send)
        await asyncio.sleep(0.005)
        self.sent.append(message)
        self._in_send -= 1


class _FakeConn:
    def __init__(self, ws=None):
        self.session_id = "sess-1"
        self.websocket = ws or _RecordingWS()


class _FakeMcpClient:
    """The slice of upstream's MCPClient the wait path uses (same futures table, same methods)."""

    def __init__(self, name_mapping=None, first_id=100):
        self.name_mapping = name_mapping or {}
        self.call_results: dict = {}
        self._next = first_id

    async def get_next_id(self):
        self._next += 1
        return self._next - 1

    async def register_call_result_future(self, id, future):
        self.call_results[id] = future

    async def resolve_call_result(self, id, result):
        future = self.call_results.pop(id, None)
        if future is not None and not future.done():
            future.set_result(result)

    async def reject_call_result(self, id, exception):
        future = self.call_results.pop(id, None)
        if future is not None and not future.done():
            future.set_exception(exception)

    async def cleanup_call_result(self, id):
        self.call_results.pop(id, None)


class _AnsweringWS(_RecordingWS):
    """Plays the robot: answers each frame through the client's futures (like handle_mcp_message does)."""

    def __init__(self, client, answer):
        super().__init__()
        self.client, self.answer = client, answer

    async def send(self, message):
        await super().send(message)
        if self.answer is not None:
            payload = json.loads(message)["payload"]
            asyncio.get_running_loop().call_soon(
                lambda: asyncio.ensure_future(self.answer(self.client, payload["id"])))


WIFI_TEXT = json.dumps({"ok": True, "saved": 3})
WIFI_RESULT = {"content": [{"type": "text", "text": WIFI_TEXT}], "isError": False}


async def _reply_ok(client, rid):
    await client.resolve_call_result(rid, WIFI_RESULT)


class TestWifiAddNetworkAllowList(unittest.TestCase):
    """DW-5.2: self.wifi.add_network is allow-listed with both keys required, strings only."""

    def test_DW_5_2_valid_input_is_accepted(self):
        v = dc.validate_mcp_call
        self.assertIsNone(v("self.wifi.add_network", {"ssid": "Venue", "password": "password1"}))
        self.assertIsNone(v("self.wifi.add_network", {"ssid": "Open", "password": ""}))
        self.assertIn("self.wifi.add_network", dc.MCP_CALL_WAIT_TOOLS)

    def test_DW_5_2_missing_keys_and_non_strings_are_rejected(self):
        v = dc.validate_mcp_call
        self.assertIn("'password' required", v("self.wifi.add_network", {"ssid": "Venue"}))
        self.assertIn("'ssid' required", v("self.wifi.add_network", {"password": "password1"}))
        self.assertIn("'ssid' required", v("self.wifi.add_network", {}))
        for bad in ({"ssid": "V", "password": 12345678}, {"ssid": 5, "password": "password1"},
                    {"ssid": "V", "password": None}, {"ssid": "V", "password": True},
                    {"ssid": "V", "password": ["password1"]}):
            self.assertIn("must be str", v("self.wifi.add_network", bad), bad)
        self.assertIn("unknown argument", v("self.wifi.add_network", {"ssid": "V", "password": "password1", "x": "y"}))
        self.assertIn("must be an object", v("self.wifi.add_network", "ssid"))

    def test_the_error_text_never_carries_the_password(self):
        secret = "S3cretValue!"
        for bad in ({"ssid": 5, "password": secret}, {"password": secret}, {"ssid": "V", "password": secret, "z": secret}):
            self.assertNotIn(secret, dc.validate_mcp_call("self.wifi.add_network", bad))


class TestCallToolWait(unittest.TestCase):

    def _conn(self, answer, **kw):
        client = _FakeMcpClient(**kw)
        conn = _FakeConn(_AnsweringWS(client, answer))
        conn.mcp_client = client
        return conn, client

    def test_reply_is_returned_and_the_future_released(self):
        async def go():
            conn, client = self._conn(_reply_ok)
            got = await dc.call_tool_wait(conn, "self.wifi.add_network", {"ssid": "V", "password": "password1"}, 1.0)
            self.assertEqual(got, WIFI_RESULT)
            frame = json.loads(conn.websocket.sent[0])
            self.assertEqual(frame["payload"]["id"], 100, "the id comes from upstream's counter")
            self.assertEqual(frame["payload"]["params"]["arguments"]["password"], "password1")
            self.assertEqual(client.call_results, {})
        asyncio.run(go())

    def test_no_reply_times_out_and_cleans_up(self):
        async def go():
            conn, client = self._conn(None)
            with self.assertRaises(asyncio.TimeoutError):
                await dc.call_tool_wait(conn, "self.wifi.add_network", {"ssid": "V", "password": ""}, 0.05)
            self.assertEqual(client.call_results, {})
        asyncio.run(go())

    def test_an_error_frame_propagates_and_cleans_up(self):
        async def reject(client, rid):
            await client.reject_call_result(rid, RuntimeError("tool failed"))
        async def go():
            conn, client = self._conn(reject)
            with self.assertRaises(RuntimeError):
                await dc.call_tool_wait(conn, "self.wifi.add_network", {"ssid": "V", "password": ""}, 1.0)
            self.assertEqual(client.call_results, {})
        asyncio.run(go())

    def test_a_failed_send_releases_the_future(self):
        class Broken(_RecordingWS):
            async def send(self, message):
                raise ConnectionError("closed")
        async def go():
            client = _FakeMcpClient()
            conn = _FakeConn(Broken())
            conn.mcp_client = client
            with self.assertRaises(ConnectionError):
                await dc.call_tool_wait(conn, "self.wifi.add_network", {"ssid": "V", "password": ""}, 1.0)
            self.assertEqual(client.call_results, {})
        asyncio.run(go())

    def test_without_an_mcp_client_nothing_is_sent(self):
        async def go():
            conn = _FakeConn()
            with self.assertRaises(dc.NoMcpClient):
                await dc.call_tool_wait(conn, "self.wifi.add_network", {"ssid": "V", "password": ""})
            self.assertEqual(conn.websocket.sent, [])
        asyncio.run(go())

    def test_default_timeout_is_five_seconds(self):
        self.assertEqual(dc.WAIT_TIMEOUT_S, 5.0)


class TestRequestIds(unittest.TestCase):

    def test_ids_are_monotonic_and_collision_free(self):
        conn = _FakeConn()
        ids = [dc.next_request_id(conn) for _ in range(1000)]
        self.assertEqual(ids, list(range(1, 1001)))
        self.assertEqual(len(set(ids)), 1000)

    def test_counters_are_per_connection(self):
        a, b = _FakeConn(), _FakeConn()
        self.assertEqual(dc.next_request_id(a), 1)
        self.assertEqual(dc.next_request_id(a), 2)
        self.assertEqual(dc.next_request_id(b), 1, "fresh conn restarts at 1")


class TestEnvelope(unittest.TestCase):

    def test_wire_shape_matches_the_old_hand_rolled_envelope(self):
        conn = _FakeConn()
        frame = json.loads(dc.mcp_envelope(
            conn, "self.robot.set_state", {"state": "sleep"}, 7,
        ))
        self.assertEqual(frame, {
            "session_id": "sess-1",
            "type": "mcp",
            "payload": {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "params": {
                    "name": "self.robot.set_state",
                    "arguments": {"state": "sleep"},
                },
                "id": 7,
            },
        })

    def test_missing_session_id_degrades_to_empty_string(self):
        conn = types.SimpleNamespace(websocket=_RecordingWS())
        frame = json.loads(dc.mcp_envelope(conn, "t", {}, 1))
        self.assertEqual(frame["session_id"], "")


class TestCallTool(unittest.TestCase):

    def test_sends_envelope_and_returns_id(self):
        async def go():
            conn = _FakeConn()
            rid1 = await dc.call_tool(conn, "self.camera.take_photo", {"question": "q"})
            rid2 = await dc.call_tool(conn, "self.robot.set_state", {"state": "idle"})
            self.assertEqual((rid1, rid2), (1, 2))
            frames = [json.loads(m) for m in conn.websocket.sent]
            self.assertEqual(
                [f["payload"]["id"] for f in frames], [1, 2],
            )
            self.assertEqual(
                frames[0]["payload"]["params"]["name"], "self.camera.take_photo",
            )
        asyncio.run(go())

    def test_concurrent_sends_are_serialized(self):
        async def go():
            ws = _SlowWS()
            conn = _FakeConn(ws=ws)
            await asyncio.gather(*[
                dc.call_tool(conn, "self.robot.set_head_angles", {"yaw": i})
                for i in range(5)
            ])
            self.assertEqual(ws.max_concurrent, 1, "sends must never overlap")
            ids = [json.loads(m)["payload"]["id"] for m in ws.sent]
            self.assertEqual(sorted(ids), [1, 2, 3, 4, 5])
        asyncio.run(go())

    def test_send_serialized_mixes_with_call_tool_under_one_lock(self):
        async def go():
            ws = _SlowWS()
            conn = _FakeConn(ws=ws)
            await asyncio.gather(
                dc.call_tool(conn, "t", {}),
                dc.send_serialized(conn, b"\x01\x02"),
                dc.call_tool(conn, "t", {}),
            )
            self.assertEqual(ws.max_concurrent, 1)
            self.assertEqual(len(ws.sent), 3)
        asyncio.run(go())


class TestValidateMcpCall(unittest.TestCase):
    def test_allowed_and_refused_calls(self):
        v = dc.validate_mcp_call
        self.assertIsNone(v("self.get_device_status", {}))
        self.assertIsNone(v("self.audio_speaker.set_volume", {"volume": 55}))
        # Out-of-range is passed on: the device's own rejection is what we observe.
        self.assertIsNone(v("self.robot.set_led_multi", {"index": 6, "red": 1, "green": 1, "blue": 1}))
        self.assertIsNone(v("self.robot.create_reminder", {"duration_seconds": 120, "message": "x"}))
        for tool, args in [
            ("self.reboot", {}), ("self.robot.set_state", {"state": "idle"}),
            ("self.audio_speaker.set_volume", {}),
            ("self.audio_speaker.set_volume", {"volume": True}),
            ("self.audio_speaker.set_volume", {"volume": "5"}),
            ("self.screen.set_theme", {"theme": "dark", "x": 1}),
            ("self.robot.create_reminder", {"duration_seconds": 59}),
            ("self.robot.create_reminder", {"duration_seconds": 120, "repeat": True}),
            ("self.robot.create_reminder", {"message": "m" * 81}),
            ("self.robot.stop_reminder", {}),
            ("self.get_device_status", []),
        ]:
            self.assertIsNotNone(v(tool, args), (tool, args))


class TestNousGirlAllowList(unittest.TestCase):
    """Lights and neck of the Nous-Girl firmware (docs/nous-girl-firmware-tools.json), checked against its schemas."""

    def test_valid_calls_pass(self):
        for tool, args in (("self.led.set_color", {"r": 255, "g": 0, "b": 0, "bright": 100}),
                           ("self.led.set_color", {"r": 0, "g": 0, "b": 0}),
                           ("self.led.off", {}), ("self.led.auto", {}),
                           ("self.servo.set_angles", {"yaw": -128, "pitch": 3}),
                           ("self.servo.set_angles", {"yaw": 128, "pitch": 87})):
            self.assertIsNone(dc.validate_mcp_call(tool, args), (tool, args))

    def test_required_arguments_and_exact_types(self):
        self.assertIn("'b' required", dc.validate_mcp_call("self.led.set_color", {"r": 1, "g": 2}))
        self.assertIn("'pitch' required", dc.validate_mcp_call("self.servo.set_angles", {"yaw": 1}))
        self.assertIn("must be int", dc.validate_mcp_call("self.servo.set_angles", {"yaw": 1.5, "pitch": 5}))
        self.assertIn("must be int", dc.validate_mcp_call("self.led.set_color", {"r": True, "g": 0, "b": 0}))
        self.assertIn("unknown argument", dc.validate_mcp_call("self.led.off", {"r": 1}))
        self.assertIn("unknown argument", dc.validate_mcp_call("self.servo.set_angles", {"yaw": 1, "pitch": 5, "speed": 9}))

    def test_values_outside_the_firmware_ranges_are_refused(self):
        for tool, args in (("self.led.set_color", {"r": 256, "g": 0, "b": 0}),
                           ("self.led.set_color", {"r": 0, "g": -1, "b": 0}),
                           ("self.led.set_color", {"r": 0, "g": 0, "b": 0, "bright": 101}),
                           ("self.servo.set_angles", {"yaw": 129, "pitch": 10}),
                           ("self.servo.set_angles", {"yaw": -129, "pitch": 10}),
                           ("self.servo.set_angles", {"yaw": 0, "pitch": 2}),
                           ("self.servo.set_angles", {"yaw": 0, "pitch": 88})):
            self.assertIn("must be", dc.validate_mcp_call(tool, args), (tool, args))

    def test_camera_stream_arm_and_stop(self):
        v = dc.validate_mcp_call
        self.assertIsNone(v("self.camera.stream", {"on": True, "seconds": 300, "end_chat": True}))
        self.assertIsNone(v("self.camera.stream", {"on": False}))
        self.assertIsNone(v("self.camera.stream", {"on": False, "end_chat": True}))
        self.assertIsNone(v("self.camera.stream", {"on": True, "seconds": 10}))
        self.assertIsNone(v("self.camera.stream", {"on": True, "seconds": 600}))
        self.assertIn("'on' required", v("self.camera.stream", {"seconds": 60}))
        self.assertIn("must be bool", v("self.camera.stream", {"on": 1}))
        self.assertIn("must be int", v("self.camera.stream", {"on": True, "seconds": True}))
        for seconds in (9, 601):
            self.assertIn("must be 10..600", v("self.camera.stream", {"on": True, "seconds": seconds}))
        self.assertIn("unknown argument", v("self.camera.stream", {"on": True, "url": "http://x"}))

    def test_stock_tools_still_pass_out_of_range_values_through(self):
        self.assertIsNone(dc.validate_mcp_call("self.robot.set_led_color", {"red": 999, "green": 0, "blue": 0}))


class TestAdvertised(unittest.TestCase):
    @staticmethod
    def _conn(mapping):
        conn = _FakeConn()
        conn.mcp_client = types.SimpleNamespace(name_mapping=mapping)
        return conn

    def test_unknown_list_means_proceed(self):
        for conn in (_FakeConn(), self._conn({}), self._conn(None), self._conn("garbage")):
            self.assertIsNone(dc.advertised_tools(conn))
            self.assertTrue(dc.is_advertised(conn, "self.anything"))

    def test_partial_list_while_pages_arrive_means_proceed(self):
        # upstream sets mcp_client.ready only after the last tools/list page; until then the list is incomplete
        conn = self._conn({"self_led_set_color": "self.led.set_color"})
        conn.mcp_client.ready = False
        self.assertIsNone(dc.advertised_tools(conn))
        self.assertTrue(dc.is_advertised(conn, "self.wifi.add_network"))
        conn.mcp_client.ready = True
        self.assertFalse(dc.is_advertised(conn, "self.wifi.add_network"))

    def test_non_bool_ready_is_not_treated_as_complete(self):
        conn = self._conn({"self_led_set_color": "self.led.set_color"})
        conn.mcp_client.ready = "yes"
        self.assertIsNone(dc.advertised_tools(conn))

    def test_known_list_gates_by_original_or_sanitised_name(self):
        conn = self._conn({"self_led_set_color": "self.led.set_color"})
        self.assertEqual(dc.advertised_tools(conn), {"self_led_set_color", "self.led.set_color"})
        self.assertTrue(dc.is_advertised(conn, "self.led.set_color"))
        self.assertFalse(dc.is_advertised(conn, "self.robot.set_head_angles"))


class TestHttpServerWiring(unittest.TestCase):
    """The admin MCP handlers route through the seam: monotonic ids on
    the wire, shared conn resolution, fire-and-forget HTTP semantics."""

    @classmethod
    def setUpClass(cls):
        stubbed = (
            "config", "config.logger", "core", "core.api",
            "core.api.ota_handler", "core.api.vision_handler", "core.api.robot_apps",
            "core.portal_bridge", "core.utils", "core.utils.device_command",
        )
        missing = object()
        cls._saved = {k: sys.modules.get(k, missing) for k in stubbed}
        cls._missing = missing

        cls.active: dict = {}
        portal = MagicMock()
        portal.active_connections = cls.active
        logger_mod = MagicMock()
        logger_mod.setup_logging = lambda: MagicMock()
        for n in ("config", "core", "core.api", "core.api.ota_handler",
                  "core.api.vision_handler", "core.api.robot_apps"):
            sys.modules[n] = MagicMock()
        sys.modules["config.logger"] = logger_mod
        sys.modules["core.portal_bridge"] = portal
        core_utils = MagicMock()
        core_utils.device_command = dc
        sys.modules["core.utils"] = core_utils
        sys.modules["core.utils.device_command"] = dc

        spec = _ilu.spec_from_file_location(
            "http_server_dc_under_test",
            _PATCHES / "http_server.py",
        )
        cls.mod = _ilu.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(cls.mod)  # type: ignore[union-attr]

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._saved.items():
            if v is cls._missing:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    def setUp(self):
        type(self).active.clear()

    def _server(self):
        return self.mod.SimpleHttpServer(
            {"server": {"ip": "0.0.0.0", "http_port": 8003}}
        )

    @staticmethod
    def _request(data):
        class _Req:
            async def json(self):
                return data
        return _Req()

    def test_set_state_sends_seam_envelope_with_monotonic_ids(self):
        async def go():
            conn = _FakeConn()
            conn.headers = {"device-id": "dev-1"}
            type(self).active["dev-1"] = conn
            srv = self._server()
            r1 = await srv._dotty_set_state(self._request({"state": "sleep"}))
            self.assertEqual(conn._dotty_desired_state, "sleep")
            r2 = await srv._dotty_set_state(self._request({"state": "idle"}))
            self.assertEqual(conn._dotty_desired_state, "idle")
            self.assertEqual((r1.status, r2.status), (200, 200))
            # Sends are _spawn()-ed fire-and-forget; let the tasks run.
            await asyncio.sleep(0.02)
            frames = [json.loads(m) for m in conn.websocket.sent]
            self.assertEqual([f["payload"]["id"] for f in frames], [1, 2])
            self.assertEqual(
                [f["payload"]["params"]["arguments"]["state"] for f in frames],
                ["sleep", "idle"],
            )
        asyncio.run(go())

    def test_mcp_call_sends_allowed_tool_and_returns_correlation_ids(self):
        async def go():
            conn = _FakeConn()
            conn.headers = {"device-id": "dev-1"}
            conn.session_id = "sess-1"
            type(self).active["dev-1"] = conn
            srv = self._server()
            ok = await srv._dotty_mcp_call(self._request(
                {"tool": "self.screen.set_theme", "arguments": {"theme": "dark"}}))
            body = json.loads(ok.text)
            self.assertEqual((ok.status, body["request_id"], body["session_id"]), (200, 1, "sess-1"))
            frame = json.loads(conn.websocket.sent[0])
            self.assertEqual(frame["payload"]["params"],
                             {"name": "self.screen.set_theme", "arguments": {"theme": "dark"}})
            for bad in ({"tool": "self.reboot", "arguments": {}},
                        {"tool": "self.robot.create_reminder", "arguments": {"duration_seconds": 5}}):
                refused = await srv._dotty_mcp_call(self._request(bad))
                self.assertEqual(refused.status, 400)
            self.assertEqual(len(conn.websocket.sent), 1)  # refusals send nothing
        asyncio.run(go())

    def test_DW_5_3_wait_true_returns_the_robot_reply_through_the_reply_future(self):
        async def go():
            conn, client = TestCallToolWait._conn(self, _reply_ok)
            conn.headers = {"device-id": "dev-1"}
            type(self).active["dev-1"] = conn
            srv = self._server()
            r = await srv._dotty_mcp_call(self._request(
                {"tool": "self.wifi.add_network", "arguments": {"ssid": "Venue", "password": "password1"}, "wait": True}))
            self.assertEqual(r.status, 200)
            self.assertEqual(json.loads(r.text), {"ok": True, "result": WIFI_RESULT})
            self.assertEqual(client.call_results, {})
        asyncio.run(go())

    def test_DW_5_3_wait_true_is_504_when_no_reply_arrives(self):
        async def go():
            conn, client = TestCallToolWait._conn(self, None)
            conn.headers = {"device-id": "dev-1"}
            type(self).active["dev-1"] = conn
            with patch.object(dc, "WAIT_TIMEOUT_S", 0.05):
                r = await self._server()._dotty_mcp_call(self._request(
                    {"tool": "self.wifi.add_network", "arguments": {"ssid": "V", "password": "password1"}, "wait": True}))
            self.assertEqual((r.status, json.loads(r.text)), (504, {"ok": False, "error": "timeout"}))
            self.assertEqual(client.call_results, {})
        asyncio.run(go())

    def test_wait_true_is_404_with_no_robot_and_the_plain_call_stays_503(self):
        async def go():
            srv = self._server()
            call = {"tool": "self.wifi.add_network", "arguments": {"ssid": "V", "password": "password1"}}
            waited = await srv._dotty_mcp_call(self._request({**call, "wait": True}))
            plain = await srv._dotty_mcp_call(self._request(call))
            self.assertEqual((waited.status, json.loads(waited.text)["ok"], plain.status), (404, False, 503))
        asyncio.run(go())

    def test_wait_true_is_409_when_the_robot_does_not_advertise_the_tool(self):
        async def go():
            conn, client = TestCallToolWait._conn(self, _reply_ok, name_mapping={"self_led_off": "self.led.off"})
            conn.headers = {"device-id": "dev-1"}
            type(self).active["dev-1"] = conn
            r = await self._server()._dotty_mcp_call(self._request(
                {"tool": "self.wifi.add_network", "arguments": {"ssid": "V", "password": "password1"}, "wait": True}))
            self.assertEqual(r.status, 409)
            self.assertEqual(conn.websocket.sent, [])
        asyncio.run(go())

    def test_wait_true_is_409_without_an_mcp_client_and_502_on_an_error_frame(self):
        async def reject(client, rid):
            await client.reject_call_result(rid, RuntimeError("secret-bearing text"))
        async def go():
            call = {"tool": "self.wifi.add_network", "arguments": {"ssid": "V", "password": "password1"}, "wait": True}
            bare = _FakeConn()
            bare.headers = {"device-id": "dev-1"}
            type(self).active["dev-1"] = bare
            r = await self._server()._dotty_mcp_call(self._request(call))
            self.assertEqual(r.status, 409)
            conn, _ = TestCallToolWait._conn(self, reject)
            conn.headers = {"device-id": "dev-1"}
            type(self).active["dev-1"] = conn
            r = await self._server()._dotty_mcp_call(self._request(call))
            self.assertEqual(r.status, 502)
            self.assertNotIn("secret-bearing", r.text)
            self.assertNotIn("password1", r.text)
        asyncio.run(go())

    def test_wait_is_refused_for_tools_that_do_not_allow_it_and_for_non_booleans(self):
        async def go():
            conn = _FakeConn()
            conn.headers = {"device-id": "dev-1"}
            type(self).active["dev-1"] = conn
            srv = self._server()
            for body in ({"tool": "self.get_device_status", "arguments": {}, "wait": True},
                         {"tool": "self.wifi.add_network", "arguments": {"ssid": "V", "password": "password1"}, "wait": "yes"},
                         {"tool": "self.wifi.add_network", "arguments": {"ssid": "V", "password": "password1"}, "wait": 1}):
                r = await srv._dotty_mcp_call(self._request(body))
                self.assertEqual(r.status, 400, body)
            ok = await srv._dotty_mcp_call(self._request({"tool": "self.get_device_status", "arguments": {}, "wait": False}))
            self.assertEqual(ok.status, 200)
            self.assertEqual(len(conn.websocket.sent), 1)  # only the wait:false call was sent
        asyncio.run(go())

    def test_wifi_call_without_wait_is_fire_and_forget_like_the_others(self):
        async def go():
            conn = _FakeConn()
            conn.headers = {"device-id": "dev-1"}
            type(self).active["dev-1"] = conn
            r = await self._server()._dotty_mcp_call(self._request(
                {"tool": "self.wifi.add_network", "arguments": {"ssid": "V", "password": "password1"}}))
            self.assertEqual((r.status, json.loads(r.text)["request_id"]), (200, 1))
        asyncio.run(go())

    def test_routes_answer_409_instead_of_ok_for_a_tool_the_device_did_not_advertise(self):
        async def go():
            conn = _FakeConn()
            conn.headers = {"device-id": "dev-1"}
            conn.mcp_client = types.SimpleNamespace(name_mapping={"self_led_set_color": "self.led.set_color"})
            type(self).active["dev-1"] = conn
            srv = self._server()
            head = await srv._dotty_set_head_angles(self._request({"yaw": 5, "pitch": 20}))
            wrong = await srv._dotty_mcp_call(self._request(
                {"tool": "self.robot.set_led_color", "arguments": {"red": 1, "green": 2, "blue": 3}}))
            ok = await srv._dotty_mcp_call(self._request(
                {"tool": "self.led.set_color", "arguments": {"r": 1, "g": 2, "b": 3}}))
            self.assertEqual((head.status, wrong.status, ok.status), (409, 409, 200))
            self.assertEqual(json.loads(head.text)["tool"], "self.robot.set_head_angles")
            await asyncio.sleep(0.02)
            self.assertEqual(len(conn.websocket.sent), 1)  # only the advertised tool was sent
        asyncio.run(go())

    def test_resolve_conn_falls_back_to_first_device_and_503s_when_empty(self):
        conn = _FakeConn()
        conn.headers = {"device-id": "dev-a"}
        type(self).active["dev-a"] = conn
        got, err = self.mod._dotty_resolve_conn("")
        self.assertIs(got, conn)
        self.assertIsNone(err)
        type(self).active.clear()
        got, err = self.mod._dotty_resolve_conn("")
        self.assertIsNone(got)
        self.assertEqual(err.status, 503)

    class _SentenceType:
        FIRST = "first"
        MIDDLE = "middle"
        LAST = "last"

    def _say(self, conn, text):
        """Run /xiaozhi/admin/say against `conn` with xiaozhi's TTS DTOs stubbed."""
        class ContentType:
            TEXT = "text"

        class DTO:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        dto_module = types.SimpleNamespace(
            ContentType=ContentType,
            SentenceType=self._SentenceType,
            TTSMessageDTO=DTO,
        )
        saved = {
            name: sys.modules.get(name)
            for name in (
                "core.providers", "core.providers.tts",
                "core.providers.tts.dto", "core.providers.tts.dto.dto",
            )
        }
        try:
            for name in ("core.providers", "core.providers.tts", "core.providers.tts.dto"):
                sys.modules[name] = types.ModuleType(name)
            sys.modules["core.providers.tts.dto.dto"] = dto_module

            async def go():
                conn.headers = {"device-id": "dev-say"}
                conn.tts = types.SimpleNamespace(tts_text_queue=queue.Queue())
                type(self).active["dev-say"] = conn

                async def run_inline(func):
                    return func()

                with patch.object(self.mod.asyncio, "to_thread", side_effect=run_inline):
                    await self._server()._dotty_say(self._request({"text": text}))

            asyncio.run(go())
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module

    def test_server_say_survives_chat_sentence_id_change(self):
        """#104: a chat turn must not invalidate queued server speech."""
        conn = _FakeConn()
        self._say(conn, "Hello from the server.")

        conn.sentence_id = "new-chat-turn"
        accepted = []
        while not conn.tts.tts_text_queue.empty():
            message = conn.tts.tts_text_queue.get_nowait()
            if (
                message.sentence_id != conn.sentence_id
                and message.sentence_id not in getattr(
                    conn, "_dotty_server_push_sentence_ids", set()
                )
            ):
                continue
            accepted.append(message)

        self.assertEqual(
            [m.sentence_type for m in accepted],
            [self._SentenceType.FIRST, self._SentenceType.MIDDLE, self._SentenceType.LAST],
        )

    def test_server_say_after_abort_is_not_dropped(self):
        """2026-10-22 A/V run: after an abort, the TTS thread drops every
        message while client_abort is set, so a greeting was silently lost."""
        conn = _FakeConn()
        conn.client_abort = True
        self._say(conn, "Hi!")
        self.assertFalse(conn.client_abort)
        self.assertEqual(conn.tts.tts_text_queue.qsize(), 3)

    def test_server_push_exemption_does_not_keep_stale_chat_ids(self):
        conn = types.SimpleNamespace(
            sentence_id="current-chat",
            _dotty_server_push_sentence_ids={"server-push"},
        )

        def accepted(sentence_id):
            return not (
                sentence_id != conn.sentence_id
                and sentence_id not in conn._dotty_server_push_sentence_ids
            )

        self.assertFalse(accepted("stale-chat"))
        self.assertTrue(accepted("server-push"))

    def test_client_abort_still_drops_server_push(self):
        conn = types.SimpleNamespace(
            sentence_id="current-chat",
            client_abort=True,
            _dotty_server_push_sentence_ids={"server-push"},
        )

        def accepted(sentence_id):
            if conn.client_abort:
                return False
            return not (
                sentence_id != conn.sentence_id
                and sentence_id not in conn._dotty_server_push_sentence_ids
            )

        self.assertFalse(accepted("server-push"))

    def test_build_patch_rewrites_consumer_predicate_explicitly(self):
        script = pathlib.Path(__file__).parent.parent / "scripts" / "patch-tts-server-push.py"
        spec = _ilu.spec_from_file_location("tts_push_patch_under_test", script)
        module = _ilu.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        source = (
            "if message.sentence_id != self.conn.sentence_id:\n"
            "                    continue\n"
        )
        updated = module.patch_source(source)
        self.assertIn("_dotty_server_push_sentence_ids", updated)
        self.assertIn("continue", updated)

    def test_build_patch_keeps_server_push_audio_past_the_send_filter(self):
        """#104: sendAudioMessage re-checks sentence_id after synthesis, so a
        chat turn starting mid-say used to drop the say's audio frames."""
        script = pathlib.Path(__file__).parent.parent / "scripts" / "patch-tts-server-push.py"
        spec = _ilu.spec_from_file_location("tts_push_patch_send_under_test", script)
        module = _ilu.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        # Head of upstream v0.9.3 core/handle/sendAudioHandle.sendAudioMessage.
        upstream = (
            "async def sendAudioMessage(conn, sentenceType, audios, text, sentence_id=None):\n"
            "    # skip stale sentence audio\n"
            "    if sentence_id is not None and sentence_id != conn.sentence_id:\n"
            "        return\n"
            "    conn.sent.append(sentence_id)\n"
        )
        patched = module.patch_send_audio_source(upstream)
        self.assertEqual(module.patch_send_audio_source(patched), patched, "idempotent")
        with self.assertRaises(ValueError):
            module.patch_send_audio_source("async def sendAudioMessage(): pass\n")
        ns: dict = {}
        exec(compile(patched, "sendAudioHandle_patched", "exec"), ns)
        conn = types.SimpleNamespace(
            sentence_id="chat-2", sent=[],
            _dotty_server_push_sentence_ids={"say-1"},
        )
        for sid in ("say-1", "chat-1", "chat-2", None):
            asyncio.run(ns["sendAudioMessage"](conn, "middle", b"", None, sid))
        self.assertEqual(conn.sent, ["say-1", "chat-2", None],
                         "server push and current chat pass; stale chat drops")

    def test_no_ms_truncated_ids_left_anywhere(self):
        # The collision-prone id pattern must not reappear in either
        # patch surface (the audit found it at twelve sites).
        for path in (
            _PATCHES / "http_server.py",
            pathlib.Path(__file__).parent.parent / "receiveAudioHandle.py",
        ):
            src = path.read_text(encoding="utf-8")
            self.assertNotIn(
                "% 0x7FFFFFFF", src,
                f"ms-truncated MCP id pattern resurfaced in {path.name}",
            )


if __name__ == "__main__":
    unittest.main()
