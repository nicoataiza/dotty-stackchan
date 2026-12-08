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
    # 2026-12-09 real turns that did not end before:
    "I think we're done", "Okay, I'm done guy.", "I'm done for the night.", "thanks and bye",
    "We are done for today.", "I'm finished", "Let's call it a night, Jenny.", "Let's stop here.",
])
def test_goodbye_phrases_match(text):
    assert _module._is_goodbye(text) is True


@pytest.mark.parametrize("text", [
    "", "   ", "...", "say bye to my mum", "what does goodbye mean in Spanish",
    "I said goodbye to him", "bye the way, what time is it", "thanks", "thank you very much", "okay",
    "Jenny", "tell me a story", "good morning", "stop", "that's all wrong", "see you in the mirror",
    "can you say goodbye in French", "goodbye kisses are nice", "don't say goodbye",
    "by the way", "by Jenny the way", "by " * 13,   # longer than the word cap
    "that's it", "yes that's it", "I think", "for today", "here", "I'm done with this card",
    "I'm done eating", "we're done with chapter one", "let's stop the timer", "and",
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


# ---- a goodbye that ends a longer utterance (2026-12-08) ---------------------------------------

@pytest.mark.parametrize("text", [
    "I just wanted to check on you, goodbye",          # the live case that kept listening
    "I just wanted to check on you, goodbye.",
    "Thanks for the story, bye Jenny!",
    "Remind me to call mum at five. Okay, bye.",
    "That was fun; see you later",
    "Great job today - goodbye",
    "No more questions, that's all for now.",
    "That's it, thanks and bye.",                       # 2026-12-09 real turns
    "Uh can we spread? I'm done for the night.",
])
def test_trailing_goodbye_matches(text):
    assert _module._trailing_goodbye(text) is True


@pytest.mark.parametrize("text", [
    "the movie Goodbye Eri",                            # the owner's example
    "I watched Goodbye Eri, it was sad",
    "Have you seen Goodbye Eri?",
    "How do you say goodbye?",
    "I said goodbye to him",
    "say bye to my mum",
    "I loved the movie, Goodbye Eri.",                  # last phrase is a title, not a goodbye
    "goodbye", "Thanks, bye",                           # whole-utterance goodbyes take the plain path
    "", None, "tell me a story",
    "Yes, that's it!",                                  # a flashcard answer, not a goodbye
    "Wait, I think", "O of n, I'm done with this card",
])
def test_trailing_goodbye_does_not_match(text):
    assert _module._trailing_goodbye(text) is False


def test_trailing_goodbye_answers_the_rest_then_closes():
    conn = _conn()
    abort = _turn(conn, "Remind me to call mum at five, bye")
    abort.assert_not_awaited()
    assert conn.close_after_chat is True and conn._dotty_goodbye_pending is True
    (fn, prompt), _ = conn.executor.submit.call_args
    assert fn is conn.chat and prompt.startswith("[GOODBYE]")
    assert "Remind me to call mum at five, bye" in prompt and "goodbye line" in prompt


def test_goodbye_inside_a_title_stays_a_normal_turn():
    conn = _conn()
    _turn(conn, "Tell me about the movie Goodbye Eri")
    assert conn.close_after_chat is False
    assert not getattr(conn, "_dotty_goodbye_pending", False)


def test_goodbye_after_prompt_is_bounded():
    prompt = _module._goodbye_after_prompt("x " * 500 + ", bye")
    assert len(prompt) < 700
