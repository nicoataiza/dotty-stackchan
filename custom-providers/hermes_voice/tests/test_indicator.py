"""Tool-use indicator (DW-7.3) and the "Let me check." filler: the ToolIndicator on its own, wired into
HermesVoiceLLM, and the files it writes for the dashboard chip.

LED, face and chip are all fakes here; the live check on the Pi is in docs/pi-bench/phase-7.md.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
import time
import types
from pathlib import Path

import pytest

CUSTOM_PROVIDERS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CUSTOM_PROVIDERS))
sys.path.insert(0, str(CUSTOM_PROVIDERS / "pi_voice"))

from hermes_voice import hermes_voice as hv  # noqa: E402
from hermes_voice import indicator as ind  # noqa: E402
from hermes_voice.hermes_client import HermesError, Text, ToolProgress  # noqa: E402
from hermes_voice.tests.test_hermes_voice import FakeClient, FakeTools, run, say  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DOTTY_KID_MODE_STATE", str(tmp_path / "kid-mode"))
    monkeypatch.setenv("API_SERVER_KEY", "test-key")
    monkeypatch.setenv("STACKCHAN_INDICATOR_LED", "0")
    monkeypatch.delenv("STACKCHAN_ACTIVE_TOOL_FILE", raising=False)
    monkeypatch.delenv("STACKCHAN_INDICATOR_RGB", raising=False)


class Rec:
    """Records LED and face calls with the time they happened."""

    def __init__(self, led_delay=0.0):
        self.leds, self.faces, self.led_delay = [], [], led_delay
        self.t0 = time.monotonic()

    def led(self, r, g, b):
        time.sleep(self.led_delay)
        self.leds.append(((r, g, b), time.monotonic() - self.t0))

    def face(self, session_id):
        self.faces.append((session_id, time.monotonic() - self.t0))


def wait_for(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def make_indicator(tmp_path, rec=None, **kw):
    rec = rec or Rec()
    chip = tmp_path / "state" / "active-tool.json"
    chip.parent.mkdir(exist_ok=True)
    i = ind.ToolIndicator(led=rec.led, face=rec.face, chip_file=chip, **kw)
    return i, rec, chip


def chip_tool(chip):
    return json.loads(chip.read_text())["tool"] if chip.exists() else None


# ---- DW-7.3: the indicator --------------------------------------------------------------------

def test_DW_7_3_first_tool_lights_led_shows_face_and_names_the_chip(tmp_path):
    i, rec, chip = make_indicator(tmp_path)
    started = time.monotonic()
    i.on_tool_started("s1", "mcp__calendar__calendar_today", "label with the user's words")
    assert wait_for(lambda: rec.leds)
    assert rec.leds[0][0] == ind.LED_ON_RGB and rec.leds[0][1] < 0.5          # within 0.5 s
    assert rec.faces == [("s1", pytest.approx(rec.faces[0][1]))] and rec.faces[0][1] < 0.5
    data = json.loads(chip.read_text())
    assert data["tool"] == "calendar_today" and abs(data["ts"] - time.time()) < 5
    assert time.monotonic() - started < 0.5
    assert "user's words" not in chip.read_text()                              # the label is never shown


def test_DW_7_3_reply_start_turns_everything_off(tmp_path):
    i, rec, chip = make_indicator(tmp_path)
    i.on_tool_started("s1", "web_search", "")
    assert chip.exists()
    i.on_reply_started("s1")
    assert wait_for(lambda: len(rec.leds) == 2)
    assert [rgb for rgb, _ in rec.leds] == [ind.LED_ON_RGB, ind.LED_OFF_RGB]
    assert not chip.exists() and not list(chip.parent.glob("*.tmp"))


def test_DW_7_3_two_tool_calls_in_one_turn_keep_it_on_until_the_reply(tmp_path):
    i, rec, chip = make_indicator(tmp_path)
    i.on_tool_started("s1", "web_search", "")
    i.on_tool_started("s1", "web_extract", "")
    time.sleep(0.05)
    assert len(rec.leds) == 1 and len(rec.faces) == 1                          # LED and face sent once
    assert chip_tool(chip) == "web_extract"                                    # the chip follows the newest tool
    i.on_tool_started("s1", "web_extract", "")                                 # same name again: no rewrite
    i.on_turn_ended("s1")
    assert wait_for(lambda: len(rec.leds) == 2) and not chip.exists()


def test_DW_7_3_tool_describe_may_light_the_led_but_never_names_itself(tmp_path):
    i, rec, chip = make_indicator(tmp_path)
    i.on_tool_started("s1", "tool_search", "")                                 # seen live on the Pi (Hermes v0.23.6)
    i.on_tool_started("s1", "tool_describe", "")                               # debounced
    assert wait_for(lambda: rec.leds)
    time.sleep(0.05)
    assert len(rec.leds) == 1 and len(rec.faces) == 1 and not chip.exists()
    i.on_tool_started("s1", "mcp__voice__memory_lookup", "")
    assert chip_tool(chip) == "memory_lookup" and len(rec.leds) == 1
    i.on_tool_started("s1", "tool_describe", "")
    assert chip_tool(chip) == "memory_lookup"                                  # a quiet tool does not replace it
    i.on_tool_started("s1", "_internal", "")
    i.on_tool_started("s1", "", "")
    assert chip_tool(chip) == "memory_lookup"


def test_DW_7_3_led_call_never_delays_the_caller_and_off_follows_on(tmp_path):
    i, rec, chip = make_indicator(tmp_path, Rec(led_delay=0.3))
    started = time.monotonic()
    i.on_tool_started("s1", "web_search", "")
    i.on_reply_started("s1")
    assert time.monotonic() - started < 0.15                                   # nothing waited for the LED
    assert wait_for(lambda: len(rec.leds) == 2, 3)
    assert [rgb for rgb, _ in rec.leds] == [ind.LED_ON_RGB, ind.LED_OFF_RGB]   # order kept


def test_DW_7_3_chip_file_is_world_readable_and_matches_the_dashboard_contract(tmp_path):
    i, rec, chip = make_indicator(tmp_path)
    i.on_tool_started("s1", "web_search", "")
    assert stat.S_IMODE(chip.stat().st_mode) == 0o644
    data = json.loads(chip.read_text())
    assert set(data) == {"tool", "ts"} and isinstance(data["tool"], str) and isinstance(data["ts"], float)
    # the dashboard (bridge/pi_dashboard.py) accepts it while fresh: same parse, 30 s window
    assert 0 <= time.time() - data["ts"] <= 30 and len(data["tool"]) <= 60


def test_clear_of_an_unknown_session_changes_nothing(tmp_path):
    i, rec, chip = make_indicator(tmp_path)
    i.on_reply_started("nobody")
    i.on_turn_ended("nobody")
    time.sleep(0.05)
    assert rec.leds == [] and not chip.exists()


def test_two_sessions_the_chip_waits_for_the_last_one(tmp_path):
    i, rec, chip = make_indicator(tmp_path)
    i.on_tool_started("a", "web_search", "")
    i.on_tool_started("b", "calendar_today", "")
    i.on_reply_started("b")
    assert chip_tool(chip) == "web_search"
    i.on_reply_started("a")
    assert not chip.exists()


def test_display_name_strips_the_mcp_prefix_and_junk():
    assert ind.display_name("mcp__voice__memory_lookup") == "memory_lookup"
    assert ind.display_name("web_search") == "web_search"
    assert ind.display_name("evil<script>\n x") == "evilscriptx"
    assert len(ind.display_name("a" * 200)) == ind.CHIP_NAME_MAX


def test_failures_in_led_face_and_chip_are_swallowed(tmp_path, caplog):
    def boom(*a):
        raise RuntimeError("down")

    gone = tmp_path / "no-such-dir" / "active-tool.json"
    i = ind.ToolIndicator(led=boom, face=boom, chip_file=gone)
    with caplog.at_level("WARNING"):
        i.on_tool_started("s1", "web_search", "")
        i.on_reply_started("s1")
        assert wait_for(lambda: "LED call failed" in caplog.text)
    assert "face frame failed" in caplog.text and "chip file not written" in caplog.text


def test_indicator_with_nothing_attached_is_a_quiet_no_op():
    i = ind.ToolIndicator()
    i.on_tool_started("s1", "web_search", "")
    i.on_reply_started("s1")
    i.close()


def test_led_after_close_is_dropped_quietly(tmp_path):
    i, rec, chip = make_indicator(tmp_path)
    i.close()
    i.on_tool_started("s1", "web_search", "")
    assert rec.leds == []


# ---- wired into the provider ----------------------------------------------------------------------

def make(client, tmp_path, **config):
    rec = Rec()
    i = ind.ToolIndicator(led=rec.led, face=rec.face, chip_file=tmp_path / "active-tool.json")
    provider = hv.LLMProvider(config, client=client, tools_call=FakeTools(), indicator=i)
    return provider, rec, tmp_path / "active-tool.json"


def test_DW_7_3_hermes_tool_turn_shows_the_indicator_and_clears_it_at_the_first_reply_chunk(tmp_path):
    seen = []
    client = FakeClient([ToolProgress("tool_describe", "running"),
                         ToolProgress("mcp__voice__memory_lookup", "running"),
                         ToolProgress("mcp__voice__memory_lookup", "completed"),
                         lambda: seen.append(("before reply", chip.exists())),
                         Text("\U0001F60A You like tea.")])
    provider, rec, chip = make(client, tmp_path, tool_filler=False)
    out = run(provider, "what do I like")
    assert "".join(out) == "\U0001F60A You like tea."
    assert seen == [("before reply", True)]
    assert wait_for(lambda: len(rec.leds) == 2) and not chip.exists()
    assert len(rec.faces) == 1


def test_DW_7_3_direct_tool_turn_shows_the_indicator_too(tmp_path):
    provider, rec, chip = make(FakeClient(), tmp_path)
    run(provider, "remember that my dog is called Rex")
    assert wait_for(lambda: len(rec.leds) == 2) and len(rec.faces) == 1 and not chip.exists()


def test_DW_7_3_a_turn_that_never_replies_still_clears_the_indicator(tmp_path):
    started = threading.Event()
    release = threading.Event()
    client = FakeClient([ToolProgress("web_search", "running"), lambda: (started.set(), release.wait(2))])
    provider, rec, chip = make(client, tmp_path, tool_filler=False)
    sid, dialogue = say("what is the news")
    gen = provider.response(sid, dialogue)
    t = threading.Thread(target=lambda: next(gen, None), daemon=True)
    t.start()
    assert started.wait(2) and chip.exists()
    release.set()
    t.join(2)
    gen.close()
    assert wait_for(lambda: not chip.exists()) and wait_for(lambda: len(rec.leds) == 2)


def test_DW_7_3_hermes_error_after_a_tool_clears_the_indicator(tmp_path):
    client = FakeClient([ToolProgress("web_search", "running")], error=HermesError("timeout"))
    provider, rec, chip = make(client, tmp_path, tool_filler=False)
    out = run(provider, "latest news")
    assert "thinking too slowly" in "".join(out)
    assert wait_for(lambda: len(rec.leds) == 2) and not chip.exists()


def test_a_direct_tool_that_crashes_clears_the_indicator(tmp_path):
    rec = Rec()
    i = ind.ToolIndicator(led=rec.led, face=rec.face, chip_file=tmp_path / "c.json")
    provider = hv.LLMProvider({}, client=FakeClient(), tools_call=FakeTools(exc=RuntimeError("x")), indicator=i)
    run(provider, "remember that tea is good")
    assert wait_for(lambda: len(rec.leds) == 2) and not (tmp_path / "c.json").exists()


def test_tool_indicator_can_be_switched_off(tmp_path):
    provider = hv.LLMProvider({"tool_indicator": False}, client=FakeClient([Text("\U0001F60A hi")]), tools_call=FakeTools())
    assert provider.indicator is None
    assert provider.on_tool_started is hv._noop and provider.on_turn_ended is hv._noop
    assert "".join(run(provider, "hello there")) == "\U0001F60A hi"


def test_default_indicator_is_built_from_the_environment(tmp_path, monkeypatch):
    chip = tmp_path / "active-tool.json"
    monkeypatch.setenv("STACKCHAN_ACTIVE_TOOL_FILE", str(chip))
    monkeypatch.setenv("STACKCHAN_INDICATOR_RGB", "1,2,3")
    provider = hv.LLMProvider({}, client=FakeClient([ToolProgress("web_search", "running"), Text("\U0001F60A ok")]),
                              tools_call=FakeTools())
    assert provider.indicator._led is None                                      # STACKCHAN_INDICATOR_LED=0
    assert provider.indicator._led_on == (1, 2, 3)
    seen = []
    provider.on_reply_started = lambda sid: seen.append(chip.exists())
    run(provider, "latest news")
    assert seen == [True] and not chip.exists()


def test_default_indicator_uses_the_robot_led_helper_when_enabled(monkeypatch):
    monkeypatch.setenv("STACKCHAN_INDICATOR_LED", "1")
    i = hv._default_indicator()
    assert i._led is hv.robot_tools.set_led


def test_default_indicator_without_the_robot_library_has_no_led(monkeypatch):
    monkeypatch.setenv("STACKCHAN_INDICATOR_LED", "1")
    monkeypatch.setattr(hv, "robot_tools", None)
    assert hv._default_indicator()._led is None


@pytest.mark.parametrize("raw,want", [("", ind.LED_ON_RGB), ("a,b,c", ind.LED_ON_RGB), ("1,2", ind.LED_ON_RGB),
                                      ("0, 10, 20", (0, 10, 20))])
def test_led_rgb_parsing(monkeypatch, raw, want):
    monkeypatch.setenv("STACKCHAN_INDICATOR_RGB", raw)
    assert hv._led_rgb() == want


# ---- "Let me check." filler -------------------------------------------------------------------------

def test_slow_tool_says_let_me_check_once_before_the_answer(tmp_path):
    client = FakeClient([ToolProgress("tool_describe", "running"), ToolProgress("web_search", "running"),
                         ToolProgress("web_extract", "running"), Text("\U0001F60A It is sunny.")])
    out = run(make(client, tmp_path)[0], "what is the weather in Adelaide")
    assert out[0] == hv.FILLER_SAY and out[0].startswith("\U0001F914") and "Let me check" in out[0]
    assert "".join(out).count("Let me check") == 1 and "It is sunny." in "".join(out)


def test_calendar_tool_triggers_the_filler(tmp_path):
    client = FakeClient([ToolProgress("mcp__calendar__calendar_today", "running"), Text("\U0001F60A Nothing today.")])
    assert run(make(client, tmp_path)[0], "what is on my calendar")[0] == hv.FILLER_SAY


@pytest.mark.parametrize("tool", ["mcp__voice__memory_lookup", "memory", "tool_describe", "tool_search", "mcp__robot__robot_look",
                                  "mcp__anki__anki_start", "mcp__anki__anki_check", "mcp__anki__anki_grade",
                                  "mcp__anki__anki_regrade_last", "mcp__anki__anki_skip", "mcp__anki__anki_stop"])
def test_fast_tools_have_no_filler(tmp_path, tool):
    client = FakeClient([ToolProgress(tool, "running"), Text("\U0001F60A ok")])
    assert run(make(client, tmp_path)[0], "do the thing please") == ["\U0001F60A ok"]


def test_the_flashcard_sync_says_let_me_check_but_no_other_anki_tool_does(tmp_path):
    client = FakeClient([ToolProgress("mcp__anki__anki_sync", "running"), Text("\U0001F60A Synced.")])
    out = run(make(client, tmp_path)[0], "sync my flashcards")
    assert out[0] == hv.FILLER_SAY and "".join(out).count("Let me check") == 1 and "Synced." in "".join(out)
    assert "anki_sync" in hv.DEFAULT_FILLER_TOOLS and not any(f in "mcp__anki__anki_status" for f in hv.DEFAULT_FILLER_TOOLS)


def test_filler_flag_off_and_custom_tool_list(tmp_path):
    client = FakeClient([ToolProgress("web_search", "running"), Text("\U0001F60A ok")])
    assert run(make(client, tmp_path, tool_filler=False)[0], "latest news") == ["\U0001F60A ok"]
    client = FakeClient([ToolProgress("mcp__voice__memory_lookup", "running"), Text("\U0001F60A ok")])
    assert run(make(client, tmp_path, tool_filler_tools=["memory_"])[0], "what do I like")[0] == hv.FILLER_SAY
    client = FakeClient([ToolProgress("web_search", "running"), Text("\U0001F60A ok")])
    assert run(make(client, tmp_path, tool_filler_tools="oops")[0], "latest news")[0] == hv.FILLER_SAY  # bad list: defaults


def test_no_filler_once_the_reply_has_started_and_not_on_completed_events(tmp_path):
    client = FakeClient([Text("\U0001F60A Let me see. "), ToolProgress("web_search", "running"), Text("Done.")])
    assert "".join(run(make(client, tmp_path)[0], "latest news")).count("Let me check") == 0
    client = FakeClient([ToolProgress("web_search", "completed"), Text("\U0001F60A ok")])
    assert run(make(client, tmp_path)[0], "latest news") == ["\U0001F60A ok"]


def test_filler_is_spoken_in_kid_mode_and_the_face_stays_first(tmp_path):
    Path(os.environ["DOTTY_KID_MODE_STATE"]).write_text("true")
    client = FakeClient([ToolProgress("web_search", "running"), Text("\U0001F60A It is sunny.")])
    out = run(make(client, tmp_path)[0], "weather please")
    assert out[0] == hv.FILLER_SAY and "".join(out).count("\U0001F914") == 1 and "It is sunny." in "".join(out)


def test_filler_then_hermes_failure_still_speaks_the_apology(tmp_path):
    client = FakeClient([ToolProgress("web_search", "running")], error=HermesError("timeout"))
    out = "".join(run(make(client, tmp_path)[0], "latest news"))
    assert "Let me check" in out and "thinking too slowly" in out


# ---- the thinking-face frame -----------------------------------------------------------------------

@pytest.fixture
def xiaozhi(monkeypatch):
    """Stand-ins for xiaozhi's core.portal_bridge and core.utils.device_command, with a real event loop."""
    sent = []
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    async def send_serialized(conn, frame):
        sent.append((conn, json.loads(frame)))

    bridge = types.ModuleType("core.portal_bridge")
    bridge.active_connections = {}
    command = types.ModuleType("core.utils.device_command")
    command.send_serialized = send_serialized
    for name, mod in (("core", types.ModuleType("core")), ("core.utils", types.ModuleType("core.utils")),
                      ("core.portal_bridge", bridge), ("core.utils.device_command", command)):
        monkeypatch.setitem(sys.modules, name, mod)
    yield types.SimpleNamespace(sent=sent, loop=loop, conns=bridge.active_connections)
    loop.call_soon_threadsafe(loop.stop)


def test_DW_7_3_thinking_frame_goes_to_the_connection_that_owns_the_session(xiaozhi):
    mine = types.SimpleNamespace(session_id="abc", loop=xiaozhi.loop)
    other = types.SimpleNamespace(session_id="zzz", loop=xiaozhi.loop)
    xiaozhi.conns.update({"dev-1": other, "dev-2": mine})
    hv._send_thinking_face("abc")
    assert wait_for(lambda: xiaozhi.sent)
    conn, frame = xiaozhi.sent[0]
    assert conn is mine and frame == {"type": "llm", "text": "\U0001F914", "emotion": "thinking", "session_id": "abc"}


def test_DW_7_3_robot_not_connected_means_no_frame(xiaozhi):
    xiaozhi.conns["dev-1"] = types.SimpleNamespace(session_id="other", loop=xiaozhi.loop)
    hv._send_thinking_face("abc")                                               # nobody owns "abc"
    xiaozhi.conns["dev-3"] = types.SimpleNamespace(session_id="abc", loop=None)  # connection without a loop yet
    hv._send_thinking_face("abc")
    time.sleep(0.05)
    assert xiaozhi.sent == []


def test_thinking_frame_outside_xiaozhi_is_a_no_op():
    hv._send_thinking_face("abc")                                               # core.* is not importable here


def test_DW_7_3_the_filler_does_not_clear_the_indicator_only_the_answer_does(tmp_path):
    client = FakeClient([ToolProgress("tool_describe", "running"), ToolProgress("web_search", "running"),
                         Text("\U0001F60A It is sunny.")])
    provider, rec, chip = make(client, tmp_path)
    sid, dialogue = say("what is the weather in Adelaide")
    gen = provider.response(sid, dialogue)
    first = next(gen)
    assert first == hv.FILLER_SAY
    time.sleep(0.1)
    assert chip.exists() and len(rec.leds) == 1                      # still lit after the filler
    assert provider.indicator._active != {}
    answer = next(gen)
    assert "sunny" in answer
    assert wait_for(lambda: len(rec.leds) == 2) and not chip.exists()  # the answer cleared it
    assert rec.leds[-1][0] == (0, 0, 0)
    list(gen)


def test_DW_7_3_two_tool_calls_with_a_filler_stay_lit_until_the_reply(tmp_path):
    seen = []
    client = FakeClient([ToolProgress("mcp__calendar__calendar_today", "running"),
                         ToolProgress("mcp__calendar__calendar_today", "completed"),
                         ToolProgress("web_search", "running"),
                         lambda: (wait_for(lambda: len(rec.leds) >= 1), seen.append((chip.exists(), len(rec.leds)))),   # the LED call is a background thread
                         Text("\U0001F60A Busy day.")])
    provider, rec, chip = make(client, tmp_path)
    out = run(provider, "what is on my calendar and the news")
    assert out[0] == hv.FILLER_SAY and "Busy day." in "".join(out)
    assert seen == [(True, 1)]
    assert wait_for(lambda: len(rec.leds) == 2) and not chip.exists()
