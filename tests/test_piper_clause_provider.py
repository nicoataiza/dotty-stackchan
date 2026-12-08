"""LocalPiper's chunk chooser and FIRST-message reset (DW-2.4), loading piper_local.py against
stubbed xiaozhi/piper modules (the real ones only exist in the xiaozhi image)."""
import importlib.util
import queue
import sys
import threading
import types
from pathlib import Path

import pytest

PROVIDERS = Path(__file__).resolve().parent.parent / "custom-providers" / "piper_local"


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    return m


class _Base:
    def __init__(self, config, delete_audio_file):
        self.tts_text_queue = queue.Queue()
        self.tts_text_buff = []
        self.processed_chars = 0
        self.is_first_sentence = True
        self.tts_stop_request = False


class _Enum:
    FIRST, MIDDLE, LAST, TEXT, FILE = "FIRST", "MIDDLE", "LAST", "TEXT", "FILE"


def _strip(s):
    return "".join(c for c in s if c.isalnum() or c.isspace()).strip()


def _load_provider():
    spec = importlib.util.spec_from_file_location("clause_chunker_t", PROVIDERS / "clause_chunker.py")
    chunker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chunker)
    spec = importlib.util.spec_from_file_location("piper_filler_pcl", PROVIDERS / "filler.py")
    filler = importlib.util.module_from_spec(spec)
    sys.modules["piper_filler_pcl"] = filler   # dataclasses look their module up here
    spec.loader.exec_module(filler)
    stubs = {
        "numpy": _mod("numpy"),
        "scipy": _mod("scipy", signal=_mod("scipy.signal")),
        "scipy.signal": _mod("scipy.signal"),
        "piper": _mod("piper"),
        "piper.voice": _mod("piper.voice", PiperVoice=object, SynthesisConfig=object),
        "config": _mod("config"),
        "config.logger": _mod("config.logger", setup_logging=lambda: types.SimpleNamespace(
            bind=lambda **kw: types.SimpleNamespace(
                info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None))),
        "core": _mod("core"), "core.providers": _mod("core.providers"),
        "core.providers.tts": _mod("core.providers.tts"),
        "core.providers.tts.base": _mod("core.providers.tts.base", TTSProviderBase=_Base),
        "core.providers.tts.dto": _mod("core.providers.tts.dto"),
        "core.providers.tts.dto.dto": _mod(
            "core.providers.tts.dto.dto", ContentType=_Enum, InterfaceType=_Enum, SentenceType=_Enum),
        "core.providers.tts.piper_clause_chunker": chunker,
        "core.providers.tts.piper_filler": filler,
        "core.utils": _mod("core.utils", opus_encoder_utils=object,
                           textUtils=_mod("textUtils", get_string_no_punctuation_or_emoji=_strip)),
        "core.utils.tts": _mod("core.utils.tts", MarkdownCleaner=object),
    }
    saved = {k: sys.modules.get(k) for k in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location("piper_local_t", PROVIDERS / "piper_local.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return mod


@pytest.fixture
def tts():
    mod = _load_provider()
    obj = mod.TTSProvider.__new__(mod.TTSProvider)
    _Base.__init__(obj, {}, False)
    obj.before_stop_play_files = []
    obj.spoken = []
    obj.to_tts_single_stream = lambda text, is_last=False: obj.spoken.append((text, is_last))
    obj._process_remaining_text_stream = lambda is_last=False: None
    return obj


def feed(tts, *deltas):
    out = []
    for d in deltas:
        tts.tts_text_buff.append(d)
        seg = tts._get_segment_text()
        if seg:
            out.append(seg)
    return out


def test_DW_2_4_provider_first_chunk_is_first_clause_then_sentences():
    mod = _load_provider()
    t = mod.TTSProvider.__new__(mod.TTSProvider)
    _Base.__init__(t, {}, False)
    chunks = feed(t, "😊 Well", " I think", " so,", " and then", " more words", ". Next", " one.", " ")
    # the final "." is held until whitespace follows (could be a decimal point), then cut
    assert chunks == ["Well I think so", "and then more words", "Next one"]


def test_DW_2_4_provider_short_first_clause_waits_then_falls_back_to_sentence(tts):
    assert feed(tts, "Hi", " there,", " friend", ". ") == ["Hi there friend"]


def test_provider_no_boundary_returns_none(tts):
    assert feed(tts, "still", " going") == []
    assert tts._get_segment_text() is None


def test_provider_stop_request_flushes_remainder_and_rearms_first_clause(tts):
    feed(tts, "one two three, four")
    tts.tts_stop_request = True
    assert tts._get_segment_text() == " four"
    assert tts.is_first_sentence is True


def test_provider_first_flag_cleared_after_first_chunk(tts):
    feed(tts, "one two three, four five six")
    assert tts.is_first_sentence is False
    # second chunk must NOT cut at a clause mark
    assert feed(tts, ", seven eight") == []


def test_FIRST_message_resets_first_clause_state(tts):
    mod = sys.modules.get("piper_local_t")  # noqa: F841 (module kept alive by the fixture)
    tts.is_first_sentence = False
    tts.processed_chars = 99
    tts.tts_text_buff = ["old"]
    tts.conn = types.SimpleNamespace(stop_event=threading.Event())
    ctype = _Enum
    msg = types.SimpleNamespace(sentence_type=ctype.FIRST, content_type=ctype.TEXT,
                                content_detail="", content_file=None)
    tts.tts_text_queue.put(msg)

    orig_get = tts.tts_text_queue.get

    def get_once(timeout=1):
        item = orig_get(timeout=timeout)
        tts.conn.stop_event.set()  # stop after one message
        return item

    tts.tts_text_queue.get = get_once
    tts.tts_text_priority_thread()
    assert tts.is_first_sentence is True
    assert tts.processed_chars == 0 and tts.tts_text_buff == []
