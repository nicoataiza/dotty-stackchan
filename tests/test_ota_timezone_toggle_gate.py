"""Two defects seen on the real stock V1.6.2 robot:
1. OTA `server_time.timezone_offset` was the string "+10" repeated 60 times (str * 60); it must be int minutes.
2. The server called Dotty-fork-only `self.robot.set_toggle` on reconnect ("Unknown tool"); device tools must
   only be called when the device advertised them."""
import asyncio
import importlib.util as _ilu
import pathlib
import sys
import types
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = pathlib.Path(__file__).parent.parent


def _ns(**attrs):
    return types.SimpleNamespace(**attrs)


@contextmanager
def _stubbed(**modules):
    missing = object()
    saved = {n: sys.modules.get(n, missing) for n in modules}
    try:
        sys.modules.update(modules)
        yield
    finally:
        for n, m in saved.items():
            if m is missing:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


class _Base:
    def __init__(self, *a, **k):
        pass


RAW_CALL = AsyncMock()
WARNINGS: list = []


class _Log:
    def bind(self, **_):
        return self

    def warning(self, msg):
        WARNINGS.append(msg)

    def __getattr__(self, _):
        return lambda *a, **k: None


_OTA_STUBS = {
    "config": _ns(), "config.logger": _ns(setup_logging=lambda: _Log()),
    "core": _ns(), "core.auth": _ns(AuthManager=object), "core.utils": _ns(),
    "core.utils.util": _ns(get_local_ip=lambda: "10.0.0.1"), "core.api": _ns(),
    "core.api.base_handler": _ns(BaseHandler=_Base),
}
with _stubbed(**_OTA_STUBS):
    _s = _ilu.spec_from_file_location("ota_handler_tz_under_test", ROOT / "custom-providers/xiaozhi-patches/ota_handler.py")
    ota = _ilu.module_from_spec(_s)
    _s.loader.exec_module(ota)

_RAH_STUBS = {
    "core": _ns(), "core.utils": _ns(), "core.handle": _ns(),
    "core.utils.util": _ns(audio_to_data=lambda *a, **k: None),
    "core.handle.abortHandle": _ns(handleAbortMessage=AsyncMock()),
    "core.handle.intentHandler": _ns(handle_user_intent=AsyncMock(return_value=False)),
    "core.utils.output_counter": _ns(check_device_output_limit=lambda *a: False),
    "core.handle.sendAudioHandle": _ns(send_stt_message=AsyncMock(), SentenceType=object),
    "core.utils.device_command": _ns(call_tool=RAW_CALL),
}
with _stubbed(**_RAH_STUBS):
    _s = _ilu.spec_from_file_location("rah_toggle_gate_under_test", ROOT / "receiveAudioHandle.py")
    rah = _ilu.module_from_spec(_s)
    _s.loader.exec_module(rah)


# ---- 1. timezone_offset -------------------------------------------------------------------

@pytest.mark.parametrize("raw,minutes", [
    (10, 600), ("+10", 600), ("-5", -300), (8, 480), (" 3 ", 180), (0, 0),
    (5.5, 330), (9.5, 570), (3.0, 180), ("+10.5", 630), ("-3.5", -210), (10.5, 630), ("9.5", 570), (5.75, 345),
])
def test_timezone_offset_is_integer_minutes(raw, minutes):
    out = ota._timezone_offset_minutes({"timezone_offset": raw})
    assert out == minutes and isinstance(out, int)


@pytest.mark.parametrize("raw", ["+10+10", "abc", None, [], ""])
def test_timezone_offset_garbage_falls_back_to_upstream_default(raw):
    assert ota._timezone_offset_minutes({"timezone_offset": raw}) == 480


def test_timezone_offset_garbage_logs_a_warning_but_valid_fraction_does_not():
    WARNINGS.clear()
    assert ota._timezone_offset_minutes({"timezone_offset": 10.5}) == 630 and not WARNINGS
    assert ota._timezone_offset_minutes({"timezone_offset": "abc"}) == 480
    assert len(WARNINGS) == 1 and "abc" in WARNINGS[0]


@pytest.mark.parametrize("raw", ["auto", " AUTO "])
def test_timezone_offset_auto_follows_the_process_timezone_across_dst(raw, monkeypatch):
    """Adelaide: +10:30 in the December summer, +9:30 in July. Same config value, no re-render."""
    import time as real_time
    import types
    monkeypatch.setenv("TZ", "Australia/Adelaide")
    real_time.tzset()
    try:
        summer = real_time.mktime((2026, 12, 4, 12, 0, 0, 0, 0, -1))
        winter = real_time.mktime((2026, 7, 4, 12, 0, 0, 0, 0, -1))
        config = {"timezone_offset": raw}
        monkeypatch.setattr(ota, "time", types.SimpleNamespace(localtime=lambda: real_time.localtime(summer)))
        assert ota._timezone_offset_minutes(config) == 630
        monkeypatch.setattr(ota, "time", types.SimpleNamespace(localtime=lambda: real_time.localtime(winter)))
        assert ota._timezone_offset_minutes(config) == 570
        monkeypatch.setenv("TZ", "Australia/Brisbane")       # no DST there: +10:00 all year
        real_time.tzset()
        assert ota._timezone_offset_minutes(config) == 600
    finally:
        monkeypatch.undo()
        real_time.tzset()


def test_timezone_offset_auto_uses_the_real_clock_by_default(monkeypatch):
    import time as real_time
    monkeypatch.setenv("TZ", "UTC")
    real_time.tzset()
    try:
        assert ota._timezone_offset_minutes({"timezone_offset": "auto"}) == 0
    finally:
        monkeypatch.undo()
        real_time.tzset()


@pytest.mark.parametrize("raw", ["nan", "inf", float("inf")])
def test_timezone_offset_non_finite_falls_back(raw):
    assert ota._timezone_offset_minutes({"timezone_offset": raw}) == 480


def test_timezone_offset_missing_uses_upstream_default():
    assert ota._timezone_offset_minutes({}) == 480


# ---- 2. only call advertised device tools ---------------------------------------------------

def _conn(advertised=None, ready=True, has_client=True):
    c = _ns(logger=MagicMock())
    if has_client:
        mapping = {n.replace(".", "_"): n for n in (advertised or [])}
        c.mcp_client = _ns(name_mapping=mapping, ready=ready, is_ready=AsyncMock(return_value=ready))
    return c


def setup_function(_):
    RAW_CALL.reset_mock()


def test_stock_device_never_receives_set_toggle():
    conn = _conn(["self.get_device_status", "self.robot.set_led_color"])
    asyncio.run(rah._sync_toggles_once(conn))
    assert not RAW_CALL.await_args_list
    conn.logger.bind.return_value.warning.assert_not_called()
    asyncio.run(rah._sync_toggles_once(conn))        # stays a silent no-op
    assert not RAW_CALL.await_args_list and conn._dotty_toggles_synced is True


def test_fork_device_still_gets_both_toggles_once():
    conn = _conn(["self.robot.set_toggle"])
    asyncio.run(rah._sync_toggles_once(conn))
    asyncio.run(rah._sync_toggles_once(conn))
    names = [(c.args[1], c.args[2]["name"]) for c in RAW_CALL.await_args_list]
    assert names == [("self.robot.set_toggle", "kid_mode"), ("self.robot.set_toggle", "smart_mode")]


def test_sync_waits_until_tools_list_has_arrived():
    conn = _conn([], ready=False)
    asyncio.run(rah._sync_toggles_once(conn))
    assert not RAW_CALL.await_args_list and not getattr(conn, "_dotty_toggles_synced", False)
    conn.mcp_client.name_mapping.update({"self_robot_set_toggle": "self.robot.set_toggle"})
    conn.mcp_client.ready = True                     # upstream: last tools/list page received
    asyncio.run(rah._sync_toggles_once(conn))
    assert len(RAW_CALL.await_args_list) == 2


def test_partial_tools_list_neither_drops_a_call_nor_gives_up_the_toggle_sync():
    # first page in (no set_toggle yet), more pages pending: upstream has not set ready
    conn = _conn(["self.get_device_status"], ready=False)
    asyncio.run(rah._mcp_call_tool(conn, "self.robot.set_state", {"state": "idle"}))
    assert [c.args[1] for c in RAW_CALL.await_args_list] == ["self.robot.set_state"]   # sent, not dropped
    RAW_CALL.reset_mock()
    asyncio.run(rah._sync_toggles_once(conn))
    assert not RAW_CALL.await_args_list and not getattr(conn, "_dotty_toggles_synced", False)
    conn.mcp_client.name_mapping.update({"self_robot_set_toggle": "self.robot.set_toggle"})
    conn.mcp_client.ready = True
    asyncio.run(rah._sync_toggles_once(conn))
    assert len(RAW_CALL.await_args_list) == 2


def test_call_gate_skips_unadvertised_tool_and_passes_advertised_one():
    conn = _conn(["self.robot.set_led_color"])
    assert asyncio.run(rah._mcp_call_tool(conn, "self.robot.set_state", {"state": "idle"})) is None
    assert not RAW_CALL.await_args_list
    asyncio.run(rah._mcp_call_tool(conn, "self.robot.set_led_color", {"red": 1, "green": 2, "blue": 3}))
    assert RAW_CALL.await_args_list[0].args[1] == "self.robot.set_led_color"


def test_unknown_tool_list_keeps_previous_behaviour():
    asyncio.run(rah._mcp_call_tool(_conn(has_client=False), "self.robot.set_state", {"state": "idle"}))
    assert len(RAW_CALL.await_args_list) == 1
    asyncio.run(rah._mcp_call_tool(MagicMock(), "self.camera.take_photo", {}))      # mocks are not a tool list
    assert len(RAW_CALL.await_args_list) == 2
