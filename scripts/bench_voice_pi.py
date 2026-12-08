#!/usr/bin/env python3
"""Benchmark the Pi's on-device speech models (STT + TTS) the way the voice server uses them.

Run INSIDE the xiaozhi container so the same libraries, model files and thread counts are measured:

    docker exec -i xiaozhi-esp32-server python3 - --runs 20 < scripts/bench_voice_pi.py

STT: sherpa-onnx SenseVoice (models/SenseVoiceSmall-onnx, num_threads=4, use_itn, language=en), the same
constructor custom-providers/asr/sensevoice_onnx.py uses; clips are synthesised by Piper from fixed sentences
(resampled to 16 kHz) plus the model's bundled en.wav. TTS: Piper en_GB-cori-medium via PiperVoice.synthesize,
timing the first audio chunk and the whole sentence. Prints one JSON object (medians, p90s, real-time factors,
CPU temperature and clock sampled during the runs) so stock and overclocked runs compare line by line.
AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import threading
import time
import wave

import numpy as np

ROOT = "/opt/xiaozhi-esp32-server"
ASR_DIR = os.path.join(ROOT, "models/SenseVoiceSmall-onnx")
PIPER_MODEL = os.path.join(ROOT, "models/piper/en_GB-cori-medium.onnx")

SENTENCES = [
    "How can I help?",
    "This is my happy face, see the big grin?",
    "Ecstatic, coming right up, this is as wide as my face can stretch.",
    "The timer is set for twenty five minutes, I will tell you when it is done.",
    "It is sunny in Adelaide today with a high of twenty eight degrees.",
    "Sure, here is a short story about a robot who learned to dance in the rain.",
]


def read_sys(path: str) -> int | None:
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


class Sampler(threading.Thread):
    """Samples CPU temperature (m°C) and cpu0 clock (kHz) every 0.25 s while the benchmark runs."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.temps: list[int] = []
        self.clocks: list[int] = []
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            t = read_sys("/sys/class/thermal/thermal_zone0/temp")
            c = read_sys("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
            if t is not None:
                self.temps.append(t)
            if c is not None:
                self.clocks.append(c)
            time.sleep(0.25)


def pct(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def summary(values: list[float]) -> dict:
    return {"median_ms": round(statistics.median(values) * 1000, 1), "p90_ms": round(pct(values, 0.9) * 1000, 1),
            "min_ms": round(min(values) * 1000, 1), "n": len(values)}


def resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    n = int(round(len(x) * dst / src))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=20, help="repetitions per sentence / clip")
    args = ap.parse_args()

    import sherpa_onnx
    from piper.voice import PiperVoice

    sampler = Sampler()
    sampler.start()

    t0 = time.perf_counter()
    voice = PiperVoice.load(PIPER_MODEL, PIPER_MODEL + ".json")
    tts_load = time.perf_counter() - t0
    rate = int(voice.config.sample_rate)

    # TTS: first-chunk latency, whole-sentence time, real-time factor
    first, total, rtf = [], [], []
    clips: list[np.ndarray] = []
    for i, text in enumerate(SENTENCES):
        voice_audio = None
        for r in range(args.runs + 1):              # run 0 is warm-up, not counted
            start = time.perf_counter()
            got_first = None
            parts = []
            for chunk in voice.synthesize(text):
                if got_first is None:
                    got_first = time.perf_counter() - start
                parts.append(chunk.audio_float_array)
            dur = time.perf_counter() - start
            audio = np.concatenate(parts)
            if r == 0:
                voice_audio = audio
                continue
            first.append(got_first)
            total.append(dur)
            rtf.append(dur / (len(audio) / rate))
        clips.append(resample(voice_audio, rate, 16000))

    # STT: decode each synthesised clip + the bundled en.wav
    t0 = time.perf_counter()
    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=os.path.join(ASR_DIR, "model.int8.onnx"), tokens=os.path.join(ASR_DIR, "tokens.txt"),
        num_threads=4, use_itn=True, language="en")
    asr_load = time.perf_counter() - t0
    with wave.open(os.path.join(ASR_DIR, "en.wav")) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
        clips.append(resample(pcm, w.getframerate(), 16000) if w.getframerate() != 16000 else pcm)

    def decode(x: np.ndarray) -> str:
        s = rec.create_stream()
        s.accept_waveform(16000, x)
        rec.decode_stream(s)
        return s.result.text

    decode(np.zeros(16000, dtype=np.float32))   # warm-up, as the provider does
    stt, stt_rtf, texts = [], [], []
    for clip in clips:
        for r in range(args.runs):
            start = time.perf_counter()
            text = decode(clip)
            d = time.perf_counter() - start
            stt.append(d)
            stt_rtf.append(d / (len(clip) / 16000))
        texts.append(text)

    sampler.stop.set()
    sampler.join()
    print(json.dumps({
        "runs": args.runs,
        "tts": {"load_s": round(tts_load, 2), "first_chunk": summary(first), "sentence": summary(total),
                "rtf_median": round(statistics.median(rtf), 3)},
        "stt": {"load_s": round(asr_load, 2), "decode": summary(stt), "rtf_median": round(statistics.median(stt_rtf), 3),
                "sample_text": texts[1]},
        "cpu": {"temp_c_max": round(max(sampler.temps) / 1000, 1) if sampler.temps else None,
                "temp_c_median": round(statistics.median(sampler.temps) / 1000, 1) if sampler.temps else None,
                "clock_mhz_median": round(statistics.median(sampler.clocks) / 1000) if sampler.clocks else None,
                "clock_mhz_max": round(max(sampler.clocks) / 1000) if sampler.clocks else None},
    }, indent=1))


if __name__ == "__main__":
    main()
