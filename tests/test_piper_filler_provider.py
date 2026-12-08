"""LocalPiper's thinking-filler wiring: clip rendering, queueing, cancelling and the text_to_speak
refactor it shares code with. piper_local.py is loaded against stubbed xiaozhi/piper modules.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import importlib.util
import queue
import sys
import threading
import types
from pathlib import Path

import numpy as np
import pytest

PROVIDERS = Path(__file__).resolve().parent.parent / "custom-providers" / "piper_local"
FRAME = 24000 * 60 // 1000 * 2    # bytes in one 60 ms frame


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    return m


class _Base:
    def __init__(self, config, delete_audio_file):
        self.tts_text_queue = queue.Queue()
        self.tts_audio_queue = queue.Queue()
        self.tts_text_buff = []
        self.processed_chars = 0
        self.is_first_sentence = True
        self.tts_stop_request = False

    def handle_opus(self, opus_data):
        self.tts_audio_queue.put((_Enum.MIDDLE, opus_data, None))

    def _process_before_stop_play_files(self):
        self.tts_audio_queue.put((_Enum.LAST, [], None))

    async def close(self):
        pass


class _Enum:
    FIRST, MIDDLE, LAST, TEXT, FILE, SINGLE_STREAM = "FIRST", "MIDDLE", "LAST", "TEXT", "FILE", "SS"


class FakeEncoder:
    """Records what it was asked to encode; 'packets' are tagged bytes."""
    instances = []

    def __init__(self, sample_rate, channels, frame_size_ms):
        self.sample_rate, self.channels, self.frame_size_ms = sample_rate, channels, frame_size_ms
        self.calls, self.closed = [], False
        FakeEncoder.instances.append(self)

    def encode_pcm_to_opus_stream(self, pcm, end_of_stream, callback):
        self.calls.append((len(pcm), end_of_stream))
        callback(b"op%d" % len(self.calls))

    def close(self):
        self.closed = True


class FakeVoice:
    config = types.SimpleNamespace(sample_rate=24000)
    loads = 0

    def __init__(self, samples=FRAME // 2 * 2 + 100):
        self.samples, self.spoken = samples, []

    @classmethod
    def load(cls, model_path, config_path):
        return cls()

    def synthesize(self, text, syn_config=None):
        self.spoken.append(text)
        if text == "boom":
            raise RuntimeError("onnx died")
        n = 0 if text == "silence" else self.samples
        yield types.SimpleNamespace(audio_int16_bytes=b"\x01\x00" * n)
        yield None


def _load(tmp_path):
    for name in ("clause_chunker_f", "piper_filler_f"):
        sys.modules.pop(name, None)
    FakeEncoder.instances = []

    def load(name, fname):
        spec = importlib.util.spec_from_file_location(name, PROVIDERS / fname)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    chunker, filler = load("clause_chunker_f", "clause_chunker.py"), load("piper_filler_f", "filler.py")
    logs = []
    log = types.SimpleNamespace(info=logs.append, warning=logs.append, error=logs.append)
    sig = _mod("scipy.signal", resample_poly=lambda x, up, down: np.repeat(x, 2)[: len(x) * up // down])
    stubs = {
        "numpy": np,
        "scipy": _mod("scipy", signal=sig),
        "scipy.signal": sig,
        "piper": _mod("piper"),
        "piper.voice": _mod("piper.voice", PiperVoice=FakeVoice, SynthesisConfig=lambda **kw: kw),
        "config": _mod("config"),
        "config.logger": _mod("config.logger", setup_logging=lambda: types.SimpleNamespace(bind=lambda **kw: log)),
        "core": _mod("core"), "core.providers": _mod("core.providers"),
        "core.providers.tts": _mod("core.providers.tts"),
        "core.providers.tts.base": _mod("core.providers.tts.base", TTSProviderBase=_Base),
        "core.providers.tts.dto": _mod("core.providers.tts.dto"),
        "core.providers.tts.dto.dto": _mod(
            "core.providers.tts.dto.dto", ContentType=_Enum, InterfaceType=_Enum, SentenceType=_Enum),
        "core.providers.tts.piper_clause_chunker": chunker,
        "core.providers.tts.piper_filler": filler,
        "core.utils": _mod("core.utils", opus_encoder_utils=_mod("oeu", OpusEncoderUtils=FakeEncoder),
                           textUtils=_mod("textUtils", get_string_no_punctuation_or_emoji=lambda s: s.strip())),
        "core.utils.tts": _mod("core.utils.tts", MarkdownCleaner=types.SimpleNamespace(clean_markdown=lambda s: s)),
    }
    saved = {k: sys.modules.get(k) for k in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location("piper_local_f", PROVIDERS / "piper_local.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    model = tmp_path / "m.onnx"
    cfgp = tmp_path / "m.onnx.json"
    model.write_text("x")
    cfgp.write_text("{}")
    return mod, filler, logs, str(model), str(cfgp)


def _join_render():
    for t in threading.enumerate():
        if t.name == "piper-filler-render":
            t.join(3)


@pytest.fixture
def env(tmp_path):
    mod, filler, logs, model, cfgp = _load(tmp_path)
    filler._SHARED.clear()
    mod._VOICES.clear()
    yield types.SimpleNamespace(mod=mod, filler=filler, logs=logs, model=model, cfg=cfgp, tmp=tmp_path)
    filler._SHARED.clear()
    mod._VOICES.clear()


def make(env, **extra):
    config = {"model_path": env.model, "config_path": env.cfg, **extra}
    tts = env.mod.TTSProvider(config, False)
    tts.conn = types.SimpleNamespace(client_abort=False, stop_event=threading.Event())
    return tts


def drain(q):
    out = []
    while not q.empty():
        out.append(q.get())
    return out


# ---- wiring --------------------------------------------------------------------------

def test_enabled_by_default_and_renders_clips_once_across_connections(env):
    a = make(env)
    b = make(env)
    _join_render()
    assert a.thinking_filler is not None and b.thinking_filler is not None
    assert a.thinking_filler._clips is b.thinking_filler._clips      # one shared cache
    assert env.mod._VOICES                                           # voice shared too
    voice = next(iter(env.mod._VOICES.values()))
    assert voice.spoken == list(env.filler.DEFAULT_PHRASES)         # each phrase synthesised exactly once
    assert len(a.thinking_filler._clips._clips) == len(env.filler.DEFAULT_PHRASES)


def test_disabled_gives_no_filler_and_no_rendering(env):
    tts = make(env, filler={"enabled": False})
    _join_render()
    assert tts.thinking_filler is None
    assert next(iter(env.mod._VOICES.values())).spoken == []


def test_config_phrases_and_delay_reach_the_filler(env):
    tts = make(env, filler={"delay_ms": 250, "phrases": ["Hold on"]})
    _join_render()
    assert tts.thinking_filler._delay_s == 0.25
    assert [c[0] for c in tts.thinking_filler._clips._clips] == ["Hold on"]


def test_filler_without_a_conn_never_counts_as_aborted(env):
    tts = make(env)
    del tts.conn
    assert tts.thinking_filler._is_aborted() is False


def test_abort_and_exiting_flags_count_as_aborted(env):
    tts = make(env)
    tts.conn.client_abort = True
    assert tts.thinking_filler._is_aborted() is True
    tts.conn.client_abort, tts.conn.is_exiting = False, True
    assert tts.thinking_filler._is_aborted() is True


# ---- queueing ------------------------------------------------------------------------

def test_emit_queues_first_then_every_packet_like_a_sentence(env):
    tts = make(env)
    tts._emit_filler("Hmm...", [b"a", b"b"])
    assert drain(tts.tts_audio_queue) == [("FIRST", [], "Hmm..."), ("MIDDLE", b"a", None), ("MIDDLE", b"b", None)]


def test_fired_filler_is_fully_queued_before_the_reply_sentence(env):
    tts = make(env, filler={"phrases": ["Hmm..."]})
    _join_render()
    tts.thinking_filler._fire(tts.thinking_filler._gen)   # the timer firing
    tts.thinking_filler.cancel()                          # reply text arrives
    tts.text_to_speak("The answer", True)
    items = drain(tts.tts_audio_queue)
    firsts = [i for i, it in enumerate(items) if it[0] == "FIRST"]
    assert [items[i][2] for i in firsts] == ["Hmm...", "The answer"]
    assert all(it[0] == "MIDDLE" for it in items[firsts[0] + 1:firsts[1]])   # filler packets stay together
    assert items[-1][0] == "LAST"


def test_arm_then_timer_puts_the_clip_on_the_audio_queue(env):
    tts = make(env, filler={"phrases": ["One sec..."], "delay_ms": 0})
    _join_render()
    tts.thinking_filler.arm()
    item = tts.tts_audio_queue.get(timeout=2)
    assert item == ("FIRST", [], "One sec...")


def test_rendered_clip_uses_a_private_encoder_and_closes_it(env):
    tts = make(env, filler={"phrases": ["Hmm..."]})
    _join_render()
    live = tts.opus_encoder
    private = [e for e in FakeEncoder.instances if e is not live and e.calls]
    assert len(private) == 1 and private[0].closed and not live.calls
    assert (private[0].sample_rate, private[0].channels, private[0].frame_size_ms) == (24000, 1, 60)


# ---- text thread cancels -------------------------------------------------------------

def _msg(kind, ctype="TEXT", detail="hi"):
    return types.SimpleNamespace(sentence_type=kind, content_type=ctype, content_detail=detail, content_file=None)


def _run_one_message(tts, message):
    tts.tts_text_queue.put(message)
    tts.to_tts_single_stream = lambda text, is_last=False: None
    t = threading.Thread(target=tts.tts_text_priority_thread, daemon=True)
    t.start()
    for _ in range(100):
        if tts.tts_text_queue.empty():
            break
        threading.Event().wait(0.02)
    threading.Event().wait(0.05)
    tts.conn.stop_event.set()
    t.join(3)


@pytest.mark.parametrize("kind", ["MIDDLE", "LAST"])
def test_non_first_text_messages_cancel_the_filler(env, kind):
    tts = make(env)
    calls = []
    tts.thinking_filler.cancel = lambda: calls.append(kind)
    _run_one_message(tts, _msg(kind))
    assert calls == [kind]


def test_first_message_does_not_cancel_the_filler(env):
    """FIRST arrives right after arm(): cancelling on it would kill every filler."""
    tts = make(env)
    calls = []
    tts.thinking_filler.cancel = lambda: calls.append(1)
    _run_one_message(tts, _msg("FIRST", "ACTION", ""))
    assert calls == []


def test_text_thread_works_without_a_filler(env):
    tts = make(env, filler=False)
    _run_one_message(tts, _msg("MIDDLE"))
    assert tts.thinking_filler is None


def test_close_cancels_the_pending_timer(env):
    import asyncio
    tts = make(env)
    calls = []
    tts.thinking_filler.cancel = lambda: calls.append(1)
    asyncio.run(tts.close())
    assert calls == [1]
    off = make(env, filler=False)
    asyncio.run(off.close())          # no filler: nothing to cancel


# ---- shared synth/encode helpers (text_to_speak refactor) -----------------------------

def test_text_to_speak_encodes_whole_frames_then_flagged_remainder(env):
    tts = make(env, filler=False)
    voice = tts.voice_obj
    voice.samples = FRAME // 2 * 2 + 100            # two whole frames + 200 bytes
    tts.text_to_speak("Hello", True)
    assert tts.opus_encoder.calls == [(FRAME, False), (FRAME, False), (200, True)]
    items = drain(tts.tts_audio_queue)
    assert items[0] == ("FIRST", [], "Hello")
    assert [i[0] for i in items[1:-1]] == ["MIDDLE"] * 3 and items[-1][0] == "LAST"


def test_exact_frame_multiple_has_no_end_of_stream_packet(env):
    tts = make(env, filler=False)
    tts.voice_obj.samples = FRAME // 2
    tts.text_to_speak("Hello", False)
    assert tts.opus_encoder.calls == [(FRAME, False)]
    assert drain(tts.tts_audio_queue)[-1][0] == "MIDDLE"          # no LAST when not the last sentence


def test_no_audio_warns_and_still_closes_the_turn_when_last(env):
    tts = make(env, filler=False)
    tts.text_to_speak("silence", True)
    assert [i[0] for i in drain(tts.tts_audio_queue)] == ["FIRST", "LAST"]
    tts.text_to_speak("silence", False)
    assert [i[0] for i in drain(tts.tts_audio_queue)] == ["FIRST"]
    assert any("no audio" in str(m) for m in env.logs)


def test_synth_failure_ends_the_turn_with_last(env):
    tts = make(env, filler=False)
    tts.text_to_speak("boom", True)
    assert [i[0] for i in drain(tts.tts_audio_queue)] == ["FIRST", "LAST"]
    assert any("synth exception" in str(m) for m in env.logs)


def test_resampling_path_is_used_when_the_voice_rate_differs(env):
    tts = make(env, filler=False, pitch_scale=2.0)           # effective 48000 -> 24000: down 2
    assert (tts._up, tts._down) == (1, 2)
    pcm = env.mod._synth_pcm24k(tts.voice_obj, None, 1, 2, "x")
    assert pcm and len(pcm) % 2 == 0


def test_clip_that_will_not_render_is_logged_and_skipped(env):
    tts = make(env, filler={"phrases": ["boom", "Fine"]})
    _join_render()
    assert [c[0] for c in tts.thinking_filler._clips._clips] == ["Fine"]
    assert any("could not render 'boom'" in str(m) for m in env.logs)
