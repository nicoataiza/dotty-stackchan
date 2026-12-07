"""HermesVoiceLLM provider tests: routing (DW-5.1), face-first output (DW-5.2), failure paths
(DW-5.3), Kid Mode filter (DW-5.4), plus turn serialisation, abort, hooks and ownership repair.

Hermes is a fake client here; tests/test_hermes_client.py covers the real HTTP client, and the
`real client` tests below run the provider end to end against a loopback server.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import threading
import time
from pathlib import Path

import pytest

CUSTOM_PROVIDERS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CUSTOM_PROVIDERS))
sys.path.insert(0, str(CUSTOM_PROVIDERS / "pi_voice"))

import textUtils  # noqa: E402
from hermes_voice import hermes_voice as hv  # noqa: E402
from hermes_voice.hermes_client import HermesError, Text, ToolProgress  # noqa: E402
from hermes_voice.tests.test_hermes_client import FakeHermes, chunk  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "pi_voice_intent_cases", CUSTOM_PROVIDERS / "pi_voice" / "tests" / "test_voice_intents.py")
_cases = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_cases)
ROUTED, LEFT_TO_THE_MODEL = _cases.ROUTED, _cases.LEFT_TO_THE_MODEL

BLOCKED = "I once met a man who sold cocaine."   # alert tier of the shared filter


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DOTTY_KID_MODE_STATE", str(tmp_path / "kid-mode"))
    monkeypatch.setenv("API_SERVER_KEY", "test-key")
    monkeypatch.setenv("STACKCHAN_INDICATOR_LED", "0")        # never call the real LED helper from tests
    monkeypatch.delenv("STACKCHAN_ACTIVE_TOOL_FILE", raising=False)
    monkeypatch.delenv("STACKCHAN_MEMORY_DIR", raising=False)


class FakeClient:
    """Stands in for HermesClient: replays a script, records what it was asked."""

    def __init__(self, script=(), error=None):
        self.script, self.error = list(script), error
        self.calls: list[dict] = []
        self.closed = 0

    def stream(self, messages, session_id=None, **params):
        self.calls.append({"messages": messages, "session_id": session_id, "params": params})
        try:
            for item in self.script:
                if callable(item):
                    item()
                    continue
                yield item
            if self.error:
                raise self.error
        finally:
            self.closed += 1


class FakeTools:
    def __init__(self, result=None, exc=None):
        self.result = {"ok": True, "say": "Got it.", "data": {}} if result is None else result
        self.exc, self.calls = exc, []

    def __call__(self, tool, args, timeout_s=8.0):
        self.calls.append((tool, args, timeout_s))
        if self.exc:
            raise self.exc
        return self.result


def make(client=None, tools=None, **config):
    return hv.LLMProvider(config, client=client or FakeClient([Text("\U0001F60A Hi.")]),
                          tools_call=tools or FakeTools())


def say(text, session="s1", system="You are a robot."):
    dialogue = [{"role": "system", "content": system}] if system else []
    return session, dialogue + [{"role": "user", "content": text}]


def run(provider, text, **kw):
    sid, dialogue = say(text, **kw)
    return list(provider.response(sid, dialogue))


def starts_with_face(chunks):
    return bool(chunks) and chunks[0][0] in textUtils.ALLOWED_EMOJIS


# ---- DW-5.1 routing -------------------------------------------------------------------

EXPECTED_ARG = {"remember": "fact", "memory_lookup": "query", "think_hard": "question",
                "play_song": "name", "recall_person": "name"}


@pytest.mark.parametrize("text,intent", ROUTED, ids=[t for t, _ in ROUTED])
def test_routed_cases_call_exactly_one_tool_and_never_hermes(text, intent):
    client, tools = FakeClient(), FakeTools()
    out = run(make(client, tools), text)
    assert len(tools.calls) == 1 and client.calls == []
    tool, args, timeout_s = tools.calls[0]
    assert tool == intent.tool
    assert args == ({} if intent.tool == "take_photo" else {EXPECTED_ARG[intent.tool]: intent.argument})
    assert starts_with_face(out) and "Got it." in "".join(out) and timeout_s >= 8.0


@pytest.mark.parametrize("text", [t for t in LEFT_TO_THE_MODEL if t.strip()])
def test_everything_else_streams_from_hermes_with_no_direct_tool(text):
    client, tools = FakeClient([Text("\U0001F60A Sure.")]), FakeTools()
    out = run(make(client, tools), text)
    assert tools.calls == [] and len(client.calls) == 1 and "".join(out) == "\U0001F60A Sure."


def test_room_view_marker_is_stripped_before_routing():
    client, tools = FakeClient(), FakeTools()
    text = "[ROOM_VIEW]\na cat on a sofa\nmia\nremember that my dog is called Rex"
    run(make(client, tools), text)
    assert tools.calls == [("remember", {"fact": "my dog is called Rex"}, 8.0)] and client.calls == []


def test_room_view_goes_to_hermes_in_the_system_message_not_the_user_turn():
    client = FakeClient([Text("ok")])
    run(make(client), "[ROOM_VIEW]\na cat on a sofa\n\nwhat is up")
    system, user = client.calls[0]["messages"]
    assert user == {"role": "user", "content": "what is up"}
    assert "a cat on a sofa" in system["content"] and "ROOM VIEW" in system["content"]


def test_hermes_request_shape_session_and_rules():
    client = FakeClient([Text("ok")])
    run(make(client, max_tokens=99, temperature=0.2), "tell me about frogs", session="abc/123")
    call = client.calls[0]
    assert call["session_id"] == "stackchan-abc-123"
    assert call["params"] == {"max_tokens": 99, "temperature": 0.2}
    system, user = call["messages"]
    assert system["content"].startswith("You are a robot.")
    assert textUtils.build_turn_suffix(False).strip() in system["content"]
    assert user["content"] == "tell me about frogs"


def test_dialogue_without_a_system_message_still_carries_the_rules():
    client = FakeClient([Text("ok")])
    run(make(client), "hello there", system=None)
    assert client.calls[0]["messages"][0]["content"] == textUtils.build_turn_suffix(False).strip()


@pytest.mark.parametrize("content,expected", [
    ('{"speaker": "x", "content": "hello robot"}', "hello robot"),
    ({"content": "hello robot"}, "hello robot"),
    ({"other": 1}, "{'other': 1}"),
    ('{"content": 5}', '{"content": 5}'),
    ("{broken", "{broken"),
    ("{not json}", "{not json}"),
    (None, ""),
    (42, "42"),
])
def test_user_text_extraction(content, expected):
    assert hv._user_text(content) == expected


def test_last_user_text_uses_the_newest_user_turn():
    dialogue = [{"role": "user", "content": "one"}, {"role": "assistant", "content": "x"},
                {"role": "user", "content": "two"}]
    assert hv._last_user_text(dialogue) == "two"
    assert hv._last_user_text([{"role": "system", "content": "s"}]) == ""


def test_direct_tool_timeouts_and_think_hard_preamble():
    tools = FakeTools({"ok": True, "say": "It is 42.", "data": {}})
    out = run(make(FakeClient(), tools), "Think hard about: what is six times seven?")
    assert tools.calls[0][2] == 30.0
    assert out[0].startswith("\U0001F914 Let me think hard") and isinstance(out[0], hv.ProviderText)
    assert "It is 42." in out[1]


# ---- DW-5.2 face first ----------------------------------------------------------------

def test_face_first_normal_with_whitespace_only_first_delta():
    out = run(make(FakeClient([Text("  "), Text("\n\n\U0001F60A"), Text("Hello"), Text(" you.")])), "hi")
    assert starts_with_face(out) and "".join(out) == "\U0001F60A Hello you."


def test_face_first_when_hermes_forgets_the_emoji():
    out = run(make(FakeClient([Text("Frogs are amphibians.")])), "tell me about frogs")
    assert starts_with_face(out) and out[0].endswith("Frogs are amphibians.")


@pytest.mark.parametrize("text", [
    "Remember that my dog is Rex", "Do you remember my favourite colour?", "Take a photo",
    "Think hard about: why is the sky blue?", "Please put on the song called tetris.",
])
def test_face_first_on_the_tool_paths(text):
    assert starts_with_face(run(make(), text))


def test_face_first_when_the_tool_fails():
    out = run(make(tools=FakeTools({"ok": False, "say": "My memory is full.", "data": {}})), "Remember that x y")
    assert starts_with_face(out) and out[0].startswith("\U0001F610")


@pytest.mark.parametrize("kind", sorted(hv.HERMES_DOWN_LINES))
def test_face_first_on_each_fallback(kind):
    out = run(make(FakeClient(error=HermesError(kind, "x"))), "hello")
    assert starts_with_face(out) and hv.HERMES_DOWN_LINES[kind] in "".join(out)


@pytest.mark.parametrize("text", ["", "   ", "\n"])
def test_empty_asr_text_gets_a_face_and_never_reaches_hermes(text):
    client = FakeClient()
    out = run(make(client), text)
    assert out == [hv.EMPTY_TURN_LINE] and starts_with_face(out) and client.calls == []


def test_no_user_turn_at_all_is_an_empty_turn():
    out = list(make().response("s", [{"role": "system", "content": "x"}]))
    assert out == [hv.EMPTY_TURN_LINE]


def test_empty_hermes_reply_is_spoken_honestly():
    out = run(make(FakeClient([ToolProgress("t", "running"), Text("  ")])), "hello")
    assert out[-1] == hv.NOTHING_TO_SAY_LINE or hv.NOTHING_TO_SAY_LINE in out


def test_unknown_router_tool_falls_through_to_hermes(monkeypatch):
    monkeypatch.setattr(hv, "match_voice_intent", lambda text: _cases.VoiceIntent("mystery", "x"))
    client = FakeClient([Text("ok")])
    run(make(client), "hello")
    assert len(client.calls) == 1


# ---- DW-5.3 failures ------------------------------------------------------------------

def test_failed_tool_is_never_claimed_as_success():
    tools = FakeTools({"ok": False, "say": "I don't know a song called zork.", "data": {}})
    out = "".join(run(make(tools=tools), "Please put on the song called zork."))
    assert "I don't know a song called zork." in out and "\U0001F60A" not in out


def test_tool_raising_is_an_honest_failure():
    out = run(make(tools=FakeTools(exc=RuntimeError("boom"))), "Remember that the sky is blue")
    assert out == [f"\U0001F610 {hv.TOOL_FAILED_SAY}"]


@pytest.mark.parametrize("result,line", [
    ("garbage", hv.TOOL_FAILED_SAY),
    ({"ok": False}, hv.TOOL_FAILED_SAY),
    ({"ok": "yes", "say": "Done it!"}, "Done it!"),   # only a real True counts as success
    ({"ok": True, "say": None}, "Done."),
    ({"ok": True, "say": "  spaced \n out  "}, "spaced out"),
])
def test_tool_results_are_validated(result, line):
    out = run(make(tools=FakeTools(result)), "Remember that the sky is blue")
    assert out[0][2:] == line
    assert (out[0][0] == "\U0001F60A") == (result != "garbage" and isinstance(result, dict) and result.get("ok") is True)


def test_long_say_is_capped():
    out = run(make(tools=FakeTools({"ok": True, "say": "word " * 500})), "Remember that the sky is blue")
    assert len(out[0]) <= hv.SAY_MAX + 3


def test_hermes_failing_after_some_text_adds_no_fallback_line():
    out = run(make(FakeClient([Text("\U0001F60A Half an")], error=HermesError("stream", "cut"))), "hello")
    assert "".join(out) == "\U0001F60A Half an"


def test_unknown_error_kind_uses_the_generic_line():
    out = run(make(FakeClient(error=HermesError("weird"))), "hello")
    assert hv.HERMES_DOWN_LINES["hermes"] in out[0]


def test_real_client_refused_port_speaks_a_fallback_within_timeout():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    provider = hv.LLMProvider({"base_url": f"http://127.0.0.1:{port}/v1", "timeout_s": 2},
                              tools_call=FakeTools())
    started = time.monotonic()
    out = run(provider, "hello")
    assert starts_with_face(out) and hv.HERMES_DOWN_LINES["unreachable"] in out[0]
    assert time.monotonic() - started < 2


def test_real_client_timeout_and_500_speak_fallbacks():
    slow = FakeHermes(script=[3.0, chunk("late")])
    broken = FakeHermes(status=500, script=["{}"])
    try:
        started = time.monotonic()
        out = run(hv.LLMProvider({"base_url": slow.url, "timeout_s": 0.5}, tools_call=FakeTools()), "hello")
        assert hv.HERMES_DOWN_LINES["timeout"] in out[0] and time.monotonic() - started < 1.5
        out = run(hv.LLMProvider({"base_url": broken.url, "timeout_s": 2}, tools_call=FakeTools()), "hello")
        assert hv.HERMES_DOWN_LINES["http"] in out[0]
    finally:
        slow.close()
        broken.close()


def test_real_client_end_to_end_streams_and_keeps_one_conversation():
    hermes = FakeHermes(script=[chunk("\n\n\U0001F60A"), chunk("Frogs"), chunk(" jump."), "data: [DONE]\n\n"])
    try:
        provider = hv.LLMProvider({"base_url": hermes.url}, tools_call=FakeTools())
        out = run(provider, "tell me about frogs", session="conn-1")
        run(provider, "and toads", session="conn-1")
    finally:
        hermes.close()
    assert "".join(out) == "\U0001F60A Frogs jump."
    ids = {r["headers"]["X-Hermes-Session-Id"] for r in hermes.requests}
    assert ids == {"stackchan-conn-1"}
    assert hermes.requests[0]["headers"]["Authorization"] == "Bearer test-key"


# ---- DW-5.4 Kid Mode filter -----------------------------------------------------------

def test_kid_mode_is_off_by_default_and_blocked_words_pass():
    out = "".join(run(make(FakeClient([Text("\U0001F60A " + BLOCKED)])), "hello"))
    assert "cocaine" in out


def test_kid_mode_on_blocks_the_configured_words(tmp_path):
    (tmp_path / "kid-mode").write_text("true\n")
    provider = make(FakeClient([Text("\U0001F60A " + BLOCKED)]))
    out = "".join(run(provider, "hello"))
    assert "cocaine" not in out and out.startswith(textUtils.FALLBACK_EMOJI)


def test_kid_mode_off_file_overrides_an_on_default(tmp_path):
    (tmp_path / "kid-mode").write_text("false")
    out = "".join(run(make(FakeClient([Text(BLOCKED)]), kid_mode_default=True), "hello"))
    assert "cocaine" in out


@pytest.mark.parametrize("default,expected", [(True, True), ("true", True), ("false", False), (False, False),
                                              ("maybe", True)])
def test_kid_mode_default_without_a_state_file(default, expected):
    assert hv._read_kid_mode(hv.LLMProvider({"kid_mode_default": default}, client=FakeClient(),
                                            tools_call=FakeTools())._kid_default) is expected


def test_unreadable_state_file_fails_closed_on_a_directory(tmp_path):
    (tmp_path / "kid-mode").mkdir()
    assert hv._read_kid_mode(False) is True
    out = "".join(run(make(FakeClient([Text(BLOCKED)])), "hello"))
    assert "cocaine" not in out


@pytest.mark.parametrize("payload", [b"\xff\xfe\x00bad", b"", b"maybe", b"2"])
def test_unreadable_or_garbled_state_file_fails_closed(tmp_path, payload):
    (tmp_path / "kid-mode").write_bytes(payload)
    assert hv._read_kid_mode(False) is True


@pytest.mark.parametrize("payload,expected", [("true", True), (" YES\n", True), ("1", True),
                                              ("false", False), ("off", False), ("0", False)])
def test_state_file_values(tmp_path, payload, expected):
    (tmp_path / "kid-mode").write_text(payload)
    assert hv._read_kid_mode(not expected) is expected


def test_kid_mode_filters_a_blocked_direct_tool_line(tmp_path):
    (tmp_path / "kid-mode").write_text("true")
    tools = FakeTools({"ok": True, "say": BLOCKED, "data": {}})
    out = "".join(run(make(tools=tools), "Do you remember my favourite colour?"))
    assert "cocaine" not in out


def test_kid_mode_refuses_the_camera_without_calling_the_tool(tmp_path):
    (tmp_path / "kid-mode").write_text("true")
    tools = FakeTools()
    out = run(make(tools=tools), "Take a photo")
    assert tools.calls == [] and out == [hv.CAMERA_OFF_LINE]


def test_kid_mode_buffers_the_whole_reply_and_sends_the_rules():
    client = FakeClient([Text("\U0001F60A One."), Text(" Two.")])
    provider = make(client)
    (Path(os.environ["DOTTY_KID_MODE_STATE"])).write_text("true")
    assert "".join(run(provider, "hello")) == "\U0001F60A One. Two."
    assert textUtils.build_turn_suffix(True).strip() in client.calls[0]["messages"][0]["content"]


# ---- serialisation, supersede, abort --------------------------------------------------

def test_newer_turn_supersedes_a_running_one_and_a_queued_one():
    gate, started = threading.Event(), threading.Event()
    first = FakeClient([Text("\U0001F60A start "), lambda: (started.set(), gate.wait(5)), Text("never")])
    third = FakeClient([Text("\U0001F60A newest.")])
    clients = iter([first, third])      # the queued second turn must never ask Hermes anything

    class Router:
        def stream(self, *a, **k):
            return next(clients).stream(*a, **k)

    provider = hv.LLMProvider({}, client=Router(), tools_call=FakeTools())
    results = {}

    def go(name, text):
        results[name] = run(provider, text)

    t1 = threading.Thread(target=go, args=("a", "first question"))
    t1.start()
    assert started.wait(5)
    t2 = threading.Thread(target=go, args=("b", "second question"))
    t2.start()
    time.sleep(0.1)
    t3 = threading.Thread(target=go, args=("c", "third question"))
    t3.start()
    time.sleep(0.1)
    gate.set()
    for t in (t1, t2, t3):
        t.join(5)
    assert results["a"] == ["\U0001F60A start "]          # stopped at its next chunk, "never" not spoken
    assert results["b"] == []                              # skipped: superseded while queued
    assert results["c"] == ["\U0001F60A newest."]
    assert next(clients, None) is None
    assert provider._turns._latest == {} and provider._turns._locks == {}


def test_different_sessions_do_not_block_each_other():
    gate, started = threading.Event(), threading.Event()
    slow = FakeClient([lambda: (started.set(), gate.wait(5)), Text("slow")])
    fast = FakeClient([Text("fast")])
    clients = {"slow": slow, "fast": fast}

    class Router:
        def stream(self, messages, *a, **k):
            return clients[messages[-1]["content"]].stream(messages, *a, **k)

    provider = hv.LLMProvider({}, client=Router(), tools_call=FakeTools())
    t = threading.Thread(target=lambda: run(provider, "slow", session="A"))
    t.start()
    assert started.wait(5)
    assert "".join(run(provider, "fast", session="B")).endswith("fast")
    gate.set()
    t.join(5)


def test_closing_the_reply_midstream_closes_the_hermes_stream():
    client = FakeClient([Text("\U0001F60A one "), Text("two "), Text("three")])
    provider = make(client)
    sid, dialogue = say("hello")
    gen = provider.response(sid, dialogue)
    assert next(gen) == "\U0001F60A one "
    gen.close()
    assert client.closed == 1
    assert provider._turns._latest == {} and provider._turns._locks == {}


# ---- Phase 7 hooks --------------------------------------------------------------------

def test_hooks_fire_for_hermes_tools_and_the_first_chunk_once():
    events = []
    client = FakeClient([ToolProgress("tool_describe", "running", "Reading"), ToolProgress("tool_describe", "completed"),
                         ToolProgress("mcp__voice__memory_lookup", "running", "colour"),
                         Text("\U0001F60A a"), Text("b")])
    provider = make(client)
    provider.on_tool_started = lambda *a: events.append(("tool", *a))
    provider.on_reply_started = lambda *a: events.append(("reply", *a))
    run(provider, "hello", session="S")
    assert events == [("tool", "S", "tool_describe", "Reading"),
                      ("tool", "S", "mcp__voice__memory_lookup", "colour"), ("reply", "S")]


def test_hooks_fire_for_direct_tools_and_a_failing_hook_cannot_break_the_turn():
    calls = []

    def boom(*args):
        calls.append(args)
        raise RuntimeError("led broke")

    provider = make()
    provider.on_tool_started = provider.on_reply_started = boom
    out = run(provider, "Remember that the sky is blue")
    assert starts_with_face(out) and len(calls) == 2


# ---- memory ownership -----------------------------------------------------------------

class _Stat:
    def __init__(self, uid, gid):
        self.st_uid, self.st_gid = uid, gid


def test_memory_writers_restore_ownership_to_the_directory_owner(tmp_path, monkeypatch):
    mem = tmp_path / "memories"
    mem.mkdir()
    (mem / "MEMORY.md").write_text("x")
    (mem / "USER.md").write_text("y")
    monkeypatch.setenv("STACKCHAN_MEMORY_DIR", str(mem))
    monkeypatch.setattr(hv.os, "geteuid", lambda: 0)
    chowned = []
    monkeypatch.setattr(hv.os, "chown", lambda p, u, g, follow_symlinks=True: chowned.append((Path(p).name, u, g)))
    real_stat = Path.stat
    monkeypatch.setattr(Path, "stat", lambda self, **k: _Stat(1000, 1000) if self == mem else real_stat(self, **k))
    monkeypatch.setattr(Path, "lstat", lambda self: _Stat(0, 0) if self.name == "MEMORY.md" else _Stat(1000, 1000))
    run(make(), "Remember that the sky is blue")
    assert chowned == [("MEMORY.md", 1000, 1000)]
    chowned.clear()
    run(make(), "Do you remember my favourite colour?")      # a read: nothing to repair
    assert chowned == []


def test_ownership_repair_is_skipped_unless_root_and_configured(tmp_path, monkeypatch):
    monkeypatch.setattr(hv.os, "chown", lambda *a, **k: pytest.fail("must not chown"))
    monkeypatch.setattr(hv.os, "geteuid", lambda: 0)
    hv._restore_memory_ownership()                                # no STACKCHAN_MEMORY_DIR
    monkeypatch.setenv("STACKCHAN_MEMORY_DIR", str(tmp_path))
    monkeypatch.setattr(hv.os, "geteuid", lambda: 1000)
    hv._restore_memory_ownership()                                # not root


def test_ownership_repair_failure_is_logged_not_raised(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKCHAN_MEMORY_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(hv.os, "geteuid", lambda: 0)
    hv._restore_memory_ownership()


# ---- construction ---------------------------------------------------------------------

def test_defaults_come_from_the_documented_config():
    provider = hv.LLMProvider({}, tools_call=FakeTools())
    client = provider._client
    assert client._url == "http://127.0.0.1:8650/v1/chat/completions" and client._api_key == "test-key"
    assert client._timeout_s == 60.0 and provider._kid_default is False


def test_api_key_env_names_the_variable(monkeypatch):
    monkeypatch.setenv("MY_HERMES_KEY", " other-key ")
    provider = hv.LLMProvider({"api_key_env": "MY_HERMES_KEY", "base_url": "http://h:1/v1", "timeout_s": 7},
                              tools_call=FakeTools())
    assert provider._client._api_key == "other-key" and provider._client._timeout_s == 7.0


def test_a_missing_key_still_constructs(monkeypatch):
    monkeypatch.delenv("API_SERVER_KEY")
    assert hv.LLMProvider({}, tools_call=FakeTools())._client._api_key == ""


def test_default_tools_call_is_the_voice_tools_library():
    assert hv.LLMProvider({}, client=FakeClient())._call is hv.voice_tools.call


def test_a_direct_tool_turn_superseded_during_the_call_is_not_spoken():
    sid = "s1"
    provider = make()

    def newer_utterance_arrives(tool, args, timeout_s=8.0):
        provider._turns._latest[sid] = 10_000        # what a newer claim does
        return {"ok": True, "say": "late answer", "data": {}}

    provider._call = newer_utterance_arrives
    out = run(provider, "Think hard about: why is the sky blue?", session=sid)
    assert out == ["\U0001F914 Let me think hard about that. "]   # only what was spoken before the call
    provider._turns._latest.clear()


def test_router_and_tools_are_found_next_to_the_package_when_not_on_the_path(monkeypatch):
    """The container puts pi_voice/ and hermes-mcp/voice/ on PYTHONPATH; a workstation falls back to
    the sibling directories."""
    monkeypatch.setattr(sys, "path", [p for p in sys.path
                                      if not p.endswith(("pi_voice", os.path.join("hermes-mcp", "voice")))])
    for name in [m for m in sys.modules if m == "stackchan_voice" or m.startswith("stackchan_voice.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.delitem(sys.modules, "voice_intents", raising=False)
    spec = importlib.util.spec_from_file_location("hermes_voice.hermes_voice_copy", hv.__file__)
    copy = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, copy)
    spec.loader.exec_module(copy)
    assert copy.match_voice_intent("Take a photo").tool == "take_photo"
    assert copy.split_room_view("[ROOM_VIEW]\nx\n\nhi") == ("x", "hi")
    assert callable(copy.voice_tools.call)


def test_first_reply_chunk_latency_is_logged_once_per_turn(caplog):
    caplog.set_level("INFO")
    run(make(FakeClient([Text("\U0001F60A Hi, "), Text("there.")])), "hello there")
    lines = [r.getMessage() for r in caplog.records if "first reply chunk after" in r.getMessage()]
    assert len(lines) == 1 and lines[0].endswith(" ms")


def test_a_filler_is_not_timed_as_the_first_reply_chunk(caplog):
    caplog.set_level("INFO")
    client = FakeClient([ToolProgress("web_search", "running"), Text("\U0001F60A Found it.")])
    run(make(client), "what is the news today")
    assert sum("first reply chunk after" in r.getMessage() for r in caplog.records) == 1


# ---- conversation continuity across robot reconnects -------------------------------------
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def continuity(devices, window_s=180.0):
    """A provider whose sessions map to devices through ``devices`` (session -> device id)."""
    clock, client = Clock(), FakeClient([Text("\U0001F60A Ok.")])
    convs = hv._Conversations(window_s, device_of=devices.get, clock=clock)
    provider = hv.LLMProvider({}, client=client, tools_call=FakeTools(), conversations=convs)
    return provider, client, clock


def keys(client):
    return [c["session_id"] for c in client.calls]


def test_a_reconnect_within_the_window_continues_the_conversation():
    provider, client, clock = continuity({"s1": "robot-a", "s2": "robot-a"})
    run(provider, "help me study my flash cards", session="s1")
    clock.t += 53                       # the robot reconnects before the user answers the card
    run(provider, "four billion", session="s2")
    assert keys(client) == ["stackchan-s1", "stackchan-s1"]


def test_a_reconnect_after_the_window_starts_fresh():
    provider, client, clock = continuity({"s1": "robot-a", "s2": "robot-a"})
    run(provider, "hello", session="s1")
    clock.t += 181
    run(provider, "hello again", session="s2")
    assert keys(client) == ["stackchan-s1", "stackchan-s2"]


def test_the_window_counts_from_the_end_of_the_last_turn_and_chains():
    provider, client, clock = continuity({"s1": "robot-a", "s2": "robot-a", "s3": "robot-a"})
    run(provider, "one", session="s1")
    clock.t += 170
    run(provider, "two", session="s2")
    clock.t += 170                      # 340 s after s1, but only 170 s after the last turn
    run(provider, "three", session="s3")
    assert keys(client) == ["stackchan-s1"] * 3


def test_a_goodbye_ends_the_conversation():
    provider, client, clock = continuity({"s1": "robot-a", "s2": "robot-a"})
    run(provider, "hello", session="s1")
    run(provider, "[GOODBYE] The user just said goodbye.", session="s1")
    clock.t += 5
    run(provider, "hey", session="s2")
    assert keys(client) == ["stackchan-s1", "stackchan-s1", "stackchan-s2"]


def test_another_robot_or_an_unknown_device_never_continues():
    provider, client, clock = continuity({"s1": "robot-a", "s2": "robot-b"})
    run(provider, "hello", session="s1")
    run(provider, "hi", session="s2")
    run(provider, "hi", session="s3")   # no device known
    assert keys(client) == ["stackchan-s1", "stackchan-s2", "stackchan-s3"]


def test_the_session_map_stays_bounded():
    convs = hv._Conversations(180.0, device_of=lambda _s: None)
    for i in range(hv._Conversations.MAX_SESSIONS + 10):
        convs.key_for(f"s{i}")
    assert len(convs._keys) == hv._Conversations.MAX_SESSIONS


# ---- live camera stream (plan 2026-12-07; AI-drafted, Claude Opus 5.5) -------------------

class FakeRobot:
    def __init__(self, result=None):
        self.result = result or {"ok": True, "say": "The camera is on for 5 minutes.", "data": {}}
        self.calls = []

    def call(self, tool, args, timeout_s=8.0):
        self.calls.append((tool, args, timeout_s))
        return self.result


@pytest.mark.parametrize("text,on", [("Turn on the camera", True), ("Hey Dotty, stop the camera", False)])
def test_camera_phrases_go_straight_to_the_robot_library(monkeypatch, text, on):
    robot, client, tools = FakeRobot(), FakeClient(), FakeTools()
    monkeypatch.setattr(hv, "robot_tools", robot)
    out = "".join(run(make(client, tools), text))
    assert client.calls == [] and tools.calls == []
    assert [(t, a) for t, a, _ in robot.calls] == [("robot_camera", {"on": on})]
    assert robot.calls[0][2] >= (20.0 if on else 6.0)
    assert out.startswith(hv.FACE_OK) and "camera is on" in out


def test_kid_mode_refuses_the_camera_stream_but_still_lets_it_be_stopped(monkeypatch, tmp_path):
    (tmp_path / "kid-mode").write_text("true")
    robot = FakeRobot({"ok": True, "say": "The camera is off.", "data": {}})
    monkeypatch.setattr(hv, "robot_tools", robot)
    assert run(make(), "Turn on the camera") == [hv.CAMERA_OFF_LINE] and robot.calls == []
    assert "camera is off" in "".join(run(make(), "Stop the camera"))
    assert robot.calls[0][1] == {"on": False}


def test_camera_failure_is_spoken_as_a_failure(monkeypatch):
    monkeypatch.setattr(hv, "robot_tools", FakeRobot({"ok": False, "say": "My camera didn't start.", "data": {}}))
    out = "".join(run(make(), "Start the camera"))
    assert out.startswith(hv.FALLBACK_EMOJI) and "didn't start" in out


def test_camera_without_the_robot_library_fails_safely(monkeypatch):
    monkeypatch.setattr(hv, "robot_tools", None)
    out = "".join(run(make(), "Turn on the camera"))
    assert hv.TOOL_FAILED_SAY in out
