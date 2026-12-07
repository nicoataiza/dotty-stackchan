"""Goodbye intent: whole-utterance matcher and the close-after-reply routing.

The close itself is xiaozhi's `close_after_chat` (sendAudioMessage closes after the last TTS
sentence); here we pin that startToChat sets it, never aborts, and clears a stale one.
"""

import asyncio
import json
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.test_asr_name_corrections import _module


@pytest.mark.parametrize("text", [
    "goodbye", "Goodbye.", "Good bye.", "Bye-bye!", "bye bye", "Byebye", "bye", "Bye Jenny",
    "goodbye Jenny", "Goodnight", "good night", "Good night, Jenny.", "see you", "See you later!",
    "see ya", "that's all", "That’s all for now.", "that is all", "that will be all", "stop listening",
    "Stop listening, please.", "Thanks, bye", "okay bye", "Okay, bye bye Jenny!", "thank you very much, goodbye",
    "Thanks, that's all. Bye!", "talk to you later", "see you next time", "Cheerio",
    "Okay, by Jenny", "by", "by by",   # ASR mishearings of "bye"
])
def test_goodbye_phrases_match(text):
    assert _module._is_goodbye(text) is True


@pytest.mark.parametrize("text", [
    "", "   ", "...", "say bye to my mum", "what does goodbye mean in Spanish",
    "I said goodbye to him", "bye the way, what time is it", "thanks", "thank you very much", "okay",
    "Jenny", "tell me a story", "good morning", "stop", "that's all wrong", "see you in the mirror",
    "can you say goodbye in French", "goodbye kisses are nice", "don't say goodbye",
    "by the way", "by Jenny the way", "by " * 13,   # longer than the word cap
])
def test_non_goodbyes_do_not_match(text):
    assert _module._is_goodbye(text) is False


def _conn(**extra):
    return types.SimpleNamespace(
        logger=MagicMock(), need_bind=False, max_output_size=0, client_is_speaking=False,
        current_state="idle", session_id="fixture", close_after_chat=False,
        websocket=types.SimpleNamespace(send=AsyncMock()), executor=MagicMock(), chat=MagicMock(),
        _dotty_toggles_synced=True, **extra,
    )


def _turn(conn, text, injected=False):
    abort = AsyncMock()
    with patch.object(_module, "handle_user_intent", new=AsyncMock(return_value=False)), \
         patch.object(_module, "send_stt_message", new=AsyncMock()), \
         patch.object(_module, "handleAbortMessage", new=abort), \
         patch.object(_module, "_mcp_call_tool", new=AsyncMock()):
        asyncio.run(_module.startToChat(conn, json.dumps({"content": text}), injected=injected))
    return abort


def test_goodbye_turn_replies_then_closes_without_aborting():
    conn = _conn()
    abort = _turn(conn, "Okay, bye Jenny!")
    abort.assert_not_awaited()
    assert conn.close_after_chat is True
    conn.executor.submit.assert_called_once_with(conn.chat, _module.GOODBYE_PROMPT)
    assert "one short" in _module.GOODBYE_PROMPT.lower()


def test_ordinary_turn_does_not_close():
    conn = _conn()
    _turn(conn, "say bye to my mum")
    assert conn.close_after_chat is False
    assert conn.executor.submit.call_args.args[1] == "say bye to my mum"


def test_goodnight_dotty_still_goes_to_sleep_not_close():
    conn = _conn()
    _turn(conn, "Good night, Dotty.")
    assert conn.close_after_chat is False


def test_next_user_turn_clears_a_goodbye_whose_reply_never_finished():
    conn = _conn()
    _turn(conn, "bye")
    assert conn.close_after_chat is True
    _turn(conn, "what is your name")
    assert conn.close_after_chat is False
    assert conn._dotty_goodbye_pending is False


def test_injected_turn_keeps_the_goodbye_close():
    conn = _conn()
    _turn(conn, "bye")
    _turn(conn, "server prompt", injected=True)
    assert conn.close_after_chat is True


def test_soul_tells_jenny_how_to_answer_a_goodbye():
    from pathlib import Path
    soul = (Path(__file__).parent.parent / "hermes-profile" / "stackchan" / "SOUL.md").read_text()
    assert "Say Hey Jenny when you need me" in soul
