"""Live captions (custom-providers/asr/live_caption.py). AI-drafted (Claude Opus 5.5); human review pending."""
import asyncio
import importlib.util
import json
import sys
import threading
import types
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "live_caption_t", Path(__file__).resolve().parent.parent / "custom-providers" / "asr" / "live_caption.py")
lc = importlib.util.module_from_spec(_spec)
sys.modules["live_caption_t"] = lc
_spec.loader.exec_module(lc)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class WS:
    def __init__(self):
        self.sent = []

    async def send(self, raw):
        self.sent.append(json.loads(raw))


def conn(frames=12, voice=True, speaking=False):
    return types.SimpleNamespace(client_have_voice=voice, client_is_speaking=speaking, session_id="s1",
                                 asr_audio=[bytes([i]) for i in range(frames)], websocket=WS())


def make(text="hello there", clock=None):
    calls = []

    def decode(packets):
        calls.append(len(packets))
        return text if not callable(text) else text(packets)
    return lc.LiveCaptions(interval_s=0.7, decode=decode, clock=clock or Clock()), calls


async def settle():
    for _ in range(20):
        await asyncio.sleep(0.01)


def run(coro):
    return asyncio.run(coro)


def test_caption_sent_as_stt_with_ellipsis_while_the_user_talks():
    caps, calls = make()
    c = conn()

    async def go():
        caps.on_audio(c)
        await settle()
    run(go())
    assert calls == [12]
    assert c.websocket.sent == [{"type": "stt", "text": "hello there ...", "session_id": "s1"}]


@pytest.mark.parametrize("kw", [{"voice": False}, {"speaking": True}, {"frames": lc.MIN_FRAMES - 1}])
def test_no_caption_without_speech_while_she_speaks_or_too_short(kw):
    caps, calls = make()
    c = conn(**kw)

    async def go():
        caps.on_audio(c)
        await settle()
    run(go())
    assert calls == [] and c.websocket.sent == []


def test_rate_limited_to_one_per_interval_and_unchanged_text_not_resent():
    clock = Clock()
    caps, calls = make(clock=clock)
    c = conn()

    async def go():
        caps.on_audio(c)
        await settle()
        c.asr_audio.append(b"x")
        caps.on_audio(c)                 # too soon
        clock.t += 0.8
        caps.on_audio(c)                 # due, but the text is the same
        await settle()
    run(go())
    assert calls == [12, 13]
    assert len(c.websocket.sent) == 1


def test_one_decode_in_flight_per_connection():
    gate = threading.Event()
    clock = Clock()

    def slow(packets):
        gate.wait(2)
        return "hi"
    caps = lc.LiveCaptions(interval_s=0.7, decode=slow, clock=clock)
    c = conn()

    async def go():
        caps.on_audio(c)
        await asyncio.sleep(0.02)
        clock.t += 5
        caps.on_audio(c)                 # still busy: skipped
        gate.set()
        await settle()
    run(go())
    assert len(c.websocket.sent) == 1


def test_caption_finishing_after_the_utterance_ended_is_dropped():
    gate = threading.Event()

    def slow(packets):
        gate.wait(2)
        return "late words"
    caps = lc.LiveCaptions(interval_s=0.7, decode=slow, clock=Clock())
    c = conn()

    async def go():
        caps.on_audio(c)
        await asyncio.sleep(0.02)
        c.client_have_voice = False      # VAD stop: reset_audio_states
        c.asr_audio.clear()
        gate.set()
        await settle()
    run(go())
    assert c.websocket.sent == []


def test_new_utterance_resets_and_captions_again():
    clock = Clock()
    caps, _ = make(clock=clock)
    c = conn()

    async def go():
        caps.on_audio(c)
        await settle()
        c.asr_audio = [bytes([200 + i]) for i in range(10)]   # next utterance, new first frame
        caps.on_audio(c)                 # no interval wait for a new utterance, same text is new here
        await settle()
    run(go())
    assert len(c.websocket.sent) == 2


def test_decode_or_send_failure_is_logged_and_frees_the_slot():
    logs = []
    clock = Clock()

    def boom(packets):
        raise RuntimeError("model gone")
    caps = lc.LiveCaptions(interval_s=0.7, decode=boom, clock=clock, log=logs.append)
    c = conn()

    async def go():
        caps.on_audio(c)
        await settle()
        clock.t += 1
        caps.on_audio(c)
        await settle()
    run(go())
    assert len(logs) == 2 and "model gone" in logs[0]


def test_empty_text_sends_nothing():
    caps, _ = make(text="   ")
    c = conn()

    async def go():
        caps.on_audio(c)
        await settle()
    run(go())
    assert c.websocket.sent == []


def test_caption_text_keeps_the_newest_words():
    assert lc.caption_text("  a   b ") == "a b ..."
    long = " ".join(f"word{i}" for i in range(40))
    out = lc.caption_text(long)
    assert out.startswith("...") and out.endswith("word39 ...")
    assert len(out) <= lc.MAX_CHARS + len("...") + len(lc.SUFFIX)


def test_parse_config():
    assert lc.parse_config(None) == lc.DEFAULT_INTERVAL_S
    assert lc.parse_config(True) == lc.DEFAULT_INTERVAL_S
    assert lc.parse_config(False) is None
    assert lc.parse_config("off") is None
    assert lc.parse_config({"enabled": False}) is None
    assert lc.parse_config({"enabled": "no"}) is None
    assert lc.parse_config({"interval_ms": 1000}) == 1.0
    assert lc.parse_config({"interval_ms": 10}) == lc.MIN_INTERVAL_S
    assert lc.parse_config({"interval_ms": 10 ** 9}) == lc.MAX_INTERVAL_S
    logs = []
    for bad in ("soon", True, float("nan"), [1]):
        assert lc.parse_config({"interval_ms": bad}, logs.append) == lc.DEFAULT_INTERVAL_S
    assert lc.parse_config(7, logs.append) == lc.DEFAULT_INTERVAL_S
    assert len(logs) == 5


def test_mic_meter_reports_each_window():
    clock, logs = Clock(), []
    meter = lc.MicMeter(log=logs.append, clock=clock)
    c = types.SimpleNamespace(client_have_voice=True)
    meter.on_frame(c, have_voice=False)   # window starts
    for i in range(100):                  # 0.1 s frames with one 2 s stall: ~11.9 s, one full window
        clock.t += 2.0 if i == 50 else 0.1
        meter.on_frame(c, have_voice=i % 4 == 0)
    assert len(logs) == 1
    line = logs[0]
    assert line.startswith("mic 10.") and "/1" in line and " speech, " in line
    assert "longest gap 2.00s" in line and "in speech: yes" in line


def test_mic_meter_starts_fresh_after_a_long_pause():
    clock, logs = Clock(), []
    meter = lc.MicMeter(log=logs.append, clock=clock, window_s=1.0)
    c = types.SimpleNamespace(client_have_voice=False)
    meter.on_frame(c, False)
    clock.t += 60                         # next listening session
    meter.on_frame(c, False)
    assert logs == [] and c._dotty_mic_meter["frames"] == 1


def test_mic_meter_leaves_her_speaking_time_out():
    clock, logs = Clock(), []
    meter = lc.MicMeter(log=logs.append, clock=clock)
    c = types.SimpleNamespace(client_have_voice=False)
    meter.on_frame(c, False)
    for _ in range(50):                   # 3 s of listening
        clock.t += 0.06
        meter.on_frame(c, False)
    clock.t += 5.0                        # she talks for 5 s: no frames
    meter.note_speaking(c, 5.0)
    for _ in range(40):                   # 2.4 s more listening
        clock.t += 0.06
        meter.on_frame(c, False)
    assert len(logs) == 1
    line = logs[0]
    assert "85/84 frames" in line, line      # window closes at 10 s: 3 s + 5 s spoken + 2 s
    assert "longest gap 0.06s" in line and "she spoke 5.0s" in line


def test_mic_meter_sampler_counts_speaking_and_stops_on_exit():
    async def go():
        meter = lc.MicMeter(log=lambda m: None)
        c = types.SimpleNamespace(client_have_voice=False, client_is_speaking=True, is_exiting=False)
        meter.on_frame(c, False)
        await asyncio.sleep(0.35)
        spoke = c._dotty_mic_meter["spoke_s"]
        c.is_exiting = True
        await asyncio.sleep(0.15)
        return spoke, c._dotty_mic_sampler.done()
    spoke, done = asyncio.run(go())
    assert spoke >= 0.2 and done
