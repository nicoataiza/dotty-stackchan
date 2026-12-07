"""scripts/pi-bench/voice_bench.py + ttft.py: pure helpers and the Hermes stream client (fake HTTP)."""
import importlib.util
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

BENCH_DIR = Path(__file__).resolve().parent.parent / "scripts" / "pi-bench"
sys.path.insert(0, str(BENCH_DIR))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, BENCH_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


vb = _load("voice_bench")
ttft = _load("ttft")


def sse(*deltas, usage=None):
    lines = [b"data: " + json.dumps({"choices": [{"delta": {"content": d}}]}).encode() + b"\n" for d in deltas]
    if usage is not None:
        lines.append(b"data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": usage}}).encode() + b"\n")
    lines.append(b"data: [DONE]\n")
    return lines


class FakeResp(io.BytesIO):
    def __init__(self, lines):
        super().__init__(b"".join(lines))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(monkeypatch, lines=None, error=None, json_body=None):
    def _open(req, timeout=None):
        if error is not None:
            raise urllib.error.HTTPError(req.full_url, error, "boom", {}, None)
        if json_body is not None:
            return FakeResp([json.dumps(json_body).encode()])
        return FakeResp(lines)
    monkeypatch.setattr(vb.urllib.request, "urlopen", _open)


# ---- DW-1.3: 40 unique prompts, short clips ---------------------------------

def test_DW_1_3_repo_prompts_are_40_unique_and_short():
    prompts = vb.load_prompts(BENCH_DIR / "prompts.txt", 40)
    assert len(prompts) == len(set(prompts)) == 40
    assert all(len(p.split()) <= 8 for p in prompts)  # ~1-3 s when spoken


def test_load_prompts_rejects_too_few_unique(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("a\na\n\nb\n")
    with pytest.raises(ValueError, match="2 unique prompts, need 3"):
        vb.load_prompts(f, 3)
    assert vb.load_prompts(f, 2) == ["a", "b"]


def test_load_prompts_rejects_zero_turns(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("a\n")
    with pytest.raises(ValueError):
        vb.load_prompts(f, 0)


def test_DW_1_3_percentile_and_summary():
    vals = [float(i) for i in range(1, 41)]
    assert vb.percentile(vals, 95) == 38.0
    assert vb.percentile([5.0], 95) == 5.0
    s = vb.summarize(vals)
    assert s == {"median": 20.5, "p95": 38.0, "max": 40.0}
    with pytest.raises(ValueError):
        vb.percentile([], 50)


def test_DW_1_3_cache_hits_excluded_from_aggregate():
    stages = ["asr", "llm_first_token", "llm_first_sentence", "llm_first_clause", "tts_sentence",
              "tts_clause", "first_audio_sentence", "first_audio_clause"]
    row = lambda v, hit: {**{s: v for s in stages}, "cache_hit": hit}  # noqa: E731
    agg = vb.aggregate([row(1.0, False), row(3.0, False), row(99.0, True)])
    assert agg["first_audio_clause"]["max"] == 3.0
    assert agg["asr"]["median"] == 2.0
    with pytest.raises(vb.BenchAbort):
        vb.aggregate([row(1.0, True)])


def test_cache_hit_detection_is_case_and_space_insensitive():
    seen = {vb.norm_reply("😊 Hello   there.")}
    assert vb.is_cache_hit("😊 hello there.", seen)
    assert not vb.is_cache_hit("😊 Hello again.", seen)


# ---- text chunking (clause-level projection, DW-1.4) -------------------------

@pytest.mark.parametrize("text,sentence,clause", [
    ("😊The sky is blue, but it varies.", "The sky is blue, but it varies.", "The sky is blue,"),
    ("😊Yes, it is.", "Yes, it is.", "Yes, it is."),          # comma at 1 word: falls back to sentence
    ("😊Hi there, friend. More", "Hi there, friend.", "Hi there, friend."),  # 2 words before comma
    ("😊 I love music — it is fun.", "I love music — it is fun.", "I love music —"),
    ("😊The sky is blue", None, None),                          # still streaming
    ("😊The sky is blue, and", None, "The sky is blue,"),      # clause closes before sentence does
    ("", None, None),
    ("😊", None, None),
])
def test_first_sentence_and_clause(text, sentence, clause):
    assert vb.first_sentence(text) == sentence
    assert vb.first_clause(text) == clause


def test_speakable_drops_leading_emoji_only():
    assert vb.speakable("😊 Hello 😊") == "Hello 😊"


# ---- SSE parsing --------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    (b'data: {"choices":[{"delta":{"content":"hi"}}]}\n', ("hi", None)),
    (b'data: {"choices":[],"usage":{"prompt_tokens":3104}}\n', (None, 3104)),
    (b"data: [DONE]\n", (None, None)),
    (b": keepalive\n", (None, None)),
    (b"data: {not json}\n", (None, None)),
    (b"data: [1,2]\n", (None, None)),
    (b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n', (None, None)),
    (b'data: {"choices":"x","usage":{"prompt_tokens":"7"}}\n', (None, None)),
])
def test_parse_sse_line(raw, expected):
    assert vb.parse_sse_line(raw) == expected


# ---- stream client: errors are reported, never retried -----------------------

def test_stream_turn_collects_reply_and_usage(monkeypatch):
    fake_urlopen(monkeypatch, lines=sse("😊The sky ", "is blue, ", "ok.", usage=3104))
    r = vb.stream_turn("http://x", "k", "q")
    assert r["reply"] == "😊The sky is blue, ok."
    assert r["prompt_tokens"] == 3104
    assert r["t_token"] <= r["t_clause"] <= r["t_sentence"]


def test_stream_turn_without_boundary_uses_end_time(monkeypatch):
    fake_urlopen(monkeypatch, lines=sse("😊no punctuation"))
    r = vb.stream_turn("http://x", "k", "q")
    assert r["t_sentence"] >= r["t_token"] and r["t_clause"] >= r["t_token"]


def test_stream_turn_empty_reply_has_timestamps(monkeypatch):
    fake_urlopen(monkeypatch, lines=sse())
    r = vb.stream_turn("http://x", "k", "q")
    assert r["reply"] == "" and r["t_token"] is not None


@pytest.mark.parametrize("code", [401, 403, 429])
def test_DW_1_3_auth_and_rate_limit_abort_without_retry(monkeypatch, code):
    calls = []
    def _open(req, timeout=None):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, code, "no", {}, None)
    monkeypatch.setattr(vb.urllib.request, "urlopen", _open)
    with pytest.raises(vb.BenchAbort, match=str(code)):
        vb.stream_turn("http://x", "k", "q")
    assert len(calls) == 1


def test_stream_turn_other_http_errors_propagate(monkeypatch):
    fake_urlopen(monkeypatch, error=500)
    with pytest.raises(urllib.error.HTTPError):
        vb.stream_turn("http://x", "k", "q")


def test_DW_1_2_probe_prompt_tokens_reads_usage(monkeypatch):
    fake_urlopen(monkeypatch, json_body={"usage": {"prompt_tokens": 3094}})
    assert vb.probe_prompt_tokens("http://x", "k") == 3094
    fake_urlopen(monkeypatch, json_body={"usage": {}})
    assert vb.probe_prompt_tokens("http://x", "k") is None


def test_probe_prompt_tokens_aborts_on_429_and_propagates_500(monkeypatch):
    fake_urlopen(monkeypatch, error=429)
    with pytest.raises(vb.BenchAbort):
        vb.probe_prompt_tokens("http://x", "k")
    fake_urlopen(monkeypatch, error=500)
    with pytest.raises(urllib.error.HTTPError):
        vb.probe_prompt_tokens("http://x", "k")


# ---- system probes ------------------------------------------------------------

def test_mem_snapshot_and_peak_rss_are_positive():
    snap = vb.mem_snapshot()
    assert snap["avail"] > 0 and snap["swap_used"] >= 0
    assert vb.peak_rss_mb() > 0


# ---- ttft.py ------------------------------------------------------------------

def test_ttft_main_requires_key(monkeypatch, capsys):
    monkeypatch.delenv("API_SERVER_KEY", raising=False)
    assert ttft.main() == 2
    assert "API_SERVER_KEY" in capsys.readouterr().err


def test_ttft_main_prints_summary(monkeypatch, capsys):
    monkeypatch.setenv("API_SERVER_KEY", "k")
    monkeypatch.setenv("TURNS", "3")
    monkeypatch.setattr(ttft.vb, "stream_turn", lambda *a, **k: {
        "t_token": 0.5, "t_sentence": 0.7, "t_clause": 0.6, "reply": "😊Hi there.", "prompt_tokens": 1})
    assert ttft.main() == 0
    assert "t_sentence" in capsys.readouterr().out


# ---- run_turns / print_report (the benchmark loop, injected ASR/TTS/stream) ------

def _reply(text, tok=0.5, sent=0.6, clause=0.55, tokens=3100):
    return {"reply": text, "t_token": tok, "t_sentence": sent, "t_clause": clause, "prompt_tokens": tokens}


def _run(prompts, stream, **kw):
    logs = []
    rows, mem = vb.run_turns(
        prompts, url="u", key="k", vad_s=0.7, make_clip=lambda p: (16000, [0.0] * 16000),
        transcribe=kw.get("transcribe", lambda sr, a: "heard"), synth_first=lambda t: 0.25,
        stream=stream, log=logs.append)
    return rows, mem, logs


def test_run_turns_computes_first_audio_and_flags_cache_hits():
    replies = iter(["😊Same answer.", "😊Same answer.", "😊Other, answer here."])
    rows, mem, logs = _run(["a", "b", "c"], lambda *a: _reply(next(replies)))
    assert [r["cache_hit"] for r in rows] == [False, True, False]
    r = rows[0]
    assert r["clip_s"] == 1.0
    assert r["first_audio_sentence"] == pytest.approx(0.7 + r["asr"] + 0.6 + 0.25)
    assert r["first_audio_clause"] == pytest.approx(0.7 + r["asr"] + 0.55 + 0.25)
    assert any("CACHE-HIT" in line for line in logs)
    assert mem["swap_max"] >= 0 and mem["mem_min"] > 0
    agg = vb.aggregate(rows)  # cache hit excluded from stats
    assert agg["asr"]["max"] <= max(r["asr"] for r in rows)


def test_run_turns_sends_transcript_and_falls_back_to_prompt_when_asr_empty():
    sent = []
    def stream(url, key, text):
        sent.append(text)
        return _reply("😊Ok.")
    _run(["hello there"], stream, transcribe=lambda sr, a: "  what colour  ")
    _run(["fallback prompt"], stream, transcribe=lambda sr, a: "")
    assert sent[0].startswith("what colour Answer") and sent[1].startswith("fallback prompt Answer")


def test_run_turns_skips_empty_reply():
    rows, _, logs = _run(["a"], lambda *a: _reply("😊"))
    assert rows == [] and any("empty reply" in line for line in logs)


def test_run_turns_aborts_after_three_consecutive_failures_and_names_auth_cause():
    def boom(*a):
        raise urllib.error.HTTPError("u", 500, "err", {}, None)
    with pytest.raises(vb.BenchAbort) as ei:
        _run(["a", "b", "c", "d"], boom)
    assert "3 consecutive failures" in str(ei.value) and "401/429" in str(ei.value)


def test_run_turns_failure_counter_resets_after_success():
    seq = iter(["fail", "fail", "ok", "fail", "fail", "ok"])
    def stream(*a):
        if next(seq) == "fail":
            raise TimeoutError("slow")
        return _reply("😊Fine.", tok=0.1)
    rows, _, logs = _run(["a", "b", "c", "d", "e", "f"], stream)
    assert len(rows) == 2 and sum("FAILED" in line for line in logs) == 4


@pytest.mark.parametrize("code", [401, 403, 429])
def test_run_turns_aborts_immediately_on_auth_or_rate_limit(code):
    calls = []
    def stream(*a):
        calls.append(1)
        raise vb.BenchAbort(f"HTTP {code}")
    with pytest.raises(vb.BenchAbort, match=str(code)):
        _run(["a", "b"], stream)
    assert len(calls) == 1


def test_print_report_summarises_stages_tokens_and_memory():
    replies = iter(["😊One.", "😊One.", "😊Two."])
    rows, mem, _ = _run(["a", "b", "c"], lambda *a: _reply(next(replies)))
    out = []
    vb.print_report(rows, mem, 0.7, 3094, log=out.append)
    text = "\n".join(out)
    assert "cache hits excluded 1" in text and "first_audio_clause" in text
    assert "prompt tokens per turn: median 3100" in text and "probe: 3094" in text
    assert "RSS peak" in text and "swap used max" in text


def test_print_report_without_token_usage_omits_token_line():
    rows, mem, _ = _run(["a"], lambda *a: _reply("😊One.", tokens=None))
    out = []
    vb.print_report(rows, mem, 0.7, None, log=out.append)
    assert "prompt tokens per turn" not in "\n".join(out)
