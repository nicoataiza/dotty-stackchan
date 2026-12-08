"""startToChat arms the TTS thinking filler only for turns worth it, before the chat is submitted.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import asyncio
import json
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.test_asr_name_corrections import _module


class Filler:
    def __init__(self, order, boom=False):
        self.order, self.boom, self.armed = order, boom, 0

    def arm(self):
        self.armed += 1
        self.order.append("arm")
        if self.boom:
            raise RuntimeError("timer failed")


def _turn(text, *, filler=True, injected=False, boom=False, tts=None, intent=False):
    order = []
    fl = Filler(order, boom)
    conn = types.SimpleNamespace(
        logger=MagicMock(), need_bind=False, max_output_size=0, client_is_speaking=False,
        current_state="idle", session_id="s", websocket=types.SimpleNamespace(send=AsyncMock()),
        executor=MagicMock(), chat=MagicMock(), _dotty_toggles_synced=True, client_abort=False,
        tts=tts if tts is not None else (types.SimpleNamespace(thinking_filler=fl) if filler else types.SimpleNamespace()),
    )
    conn.executor.submit.side_effect = lambda *a, **k: order.append("submit")
    with patch.object(_module, "handle_user_intent", new=AsyncMock(return_value=intent)), \
         patch.object(_module, "send_stt_message", new=AsyncMock()), \
         patch.object(_module, "_mcp_call_tool", new=AsyncMock()):
        asyncio.run(_module.startToChat(conn, json.dumps({"content": text}), injected=injected))
    return conn, fl, order


@pytest.mark.parametrize("text", ["what is the capital of France", "tell me a joke", "why is the sky blue"])
def test_plain_question_arms_the_filler_before_the_chat_is_submitted(text):
    _, fl, order = _turn(text)
    assert fl.armed == 1 and order == ["arm", "submit"]


@pytest.mark.parametrize("text", ["hey Jenny", "Hello", "good morning Dotty", "hi there", "ok", "Hey, you!"])
def test_greeting_only_turns_get_no_filler(text):
    _, fl, order = _turn(text)
    assert fl.armed == 0 and order == ["submit"]


def test_injected_turn_gets_no_filler():
    _, fl, order = _turn("what is the weather", injected=True)
    assert fl.armed == 0 and order == ["submit"]


def test_turn_answered_by_an_intent_never_reaches_the_filler():
    _, fl, order = _turn("what is the weather", intent=True)
    assert fl.armed == 0 and order == []


def test_state_phrase_turn_gets_no_filler():
    _, fl, order = _turn("go to sleep")
    assert fl.armed == 0 and order == ["submit"]


def test_tts_without_a_filler_is_fine():
    _, fl, order = _turn("what is the capital of France", filler=False)
    assert order == ["submit"]
    _, _, order = _turn("what is the capital of France", tts=types.SimpleNamespace(thinking_filler=None))
    assert order == ["submit"]


def test_connection_without_tts_is_fine():
    conn = types.SimpleNamespace()
    _module._arm_thinking_filler(conn)      # no attribute errors


def test_arm_failure_is_logged_and_the_turn_still_goes_out():
    conn, fl, order = _turn("what is the capital of France", boom=True)
    assert order == ["arm", "submit"]
    conn.logger.bind.return_value.warning.assert_called()


@pytest.mark.parametrize("text,injected,expected", [
    ("", False, False), ("   ", False, False), ("[STATE_WAKE] you woke", False, False),
    ("123 456", False, False), ("what time is it", False, True), ("what time is it", True, False),
    ("good question", False, True), ("hello hello", False, False), ("hello robot", False, True),
])
def test_wants_thinking_filler_table(text, injected, expected):
    assert _module._wants_thinking_filler(text, injected) is expected
