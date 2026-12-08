import os
import queue
import threading
import traceback
from math import gcd

import numpy as np
from piper.voice import PiperVoice, SynthesisConfig
from scipy import signal

from config.logger import setup_logging
from core.providers.tts.base import TTSProviderBase
from core.providers.tts.dto.dto import ContentType, InterfaceType, SentenceType
from core.providers.tts.piper_clause_chunker import next_segment_end
from core.providers.tts.piper_filler import ThinkingFiller, parse_config, shared_clips
from core.utils import opus_encoder_utils, textUtils
from core.utils.tts import MarkdownCleaner

TAG = __name__
logger = setup_logging()

# One PiperVoice per model for the whole process. PiperVoice.load takes ~1.2 s and holds the GIL
# for all of it, so loading it per connection froze the event loop (and the server hello) for
# ~1.2 s every time the robot connected. The ONNX session is safe to share across connections.
_VOICES: dict = {}
_VOICES_LOCK = threading.Lock()


def load_voice(model_path, config_path):
    """The shared PiperVoice for this model, loaded on first use."""
    with _VOICES_LOCK:
        key = (str(model_path), str(config_path))
        if key not in _VOICES:
            _VOICES[key] = PiperVoice.load(model_path, config_path)
        return _VOICES[key]


def preload(config):
    """Load the configured voice at server start so no connection ever pays for it.

    A missing model or config is left for TTSProvider to report on the connection that needs it."""
    model_path, config_path = config.get("model_path"), config.get("config_path")
    if model_path and config_path and os.path.exists(model_path) and os.path.exists(config_path):
        load_voice(model_path, config_path)


def _synth_pcm24k(voice, syn_config, up, down, text):
    """Piper's speech for ``text`` as 24 kHz mono int16 bytes (empty when it produced nothing)."""
    raw_pcm = bytearray()
    for chunk in voice.synthesize(text, syn_config=syn_config):
        if chunk and chunk.audio_int16_bytes:
            raw_pcm.extend(chunk.audio_int16_bytes)
    if not raw_pcm or (up == 1 and down == 1):
        return bytes(raw_pcm)
    samples = np.frombuffer(bytes(raw_pcm), dtype=np.int16)
    resampled = signal.resample_poly(samples, up, down)
    return np.clip(resampled, -32768, 32767).astype(np.int16).tobytes()


def _encode_pcm(encoder, pcm, callback):
    """Whole 60 ms frames, then the remainder flagged end-of-stream (what text_to_speak always did)."""
    frame_bytes = int(encoder.sample_rate * encoder.channels * encoder.frame_size_ms / 1000 * 2)
    whole = len(pcm) - len(pcm) % frame_bytes
    for i in range(0, whole, frame_bytes):
        encoder.encode_pcm_to_opus_stream(pcm[i : i + frame_bytes], end_of_stream=False, callback=callback)
    if pcm[whole:]:
        encoder.encode_pcm_to_opus_stream(pcm[whole:], end_of_stream=True, callback=callback)


def _render_clip(voice, syn_config, up, down, text):
    """Opus packets for one filler phrase, from a private encoder so the live stream's state is untouched."""
    packets = []
    encoder = opus_encoder_utils.OpusEncoderUtils(sample_rate=24000, channels=1, frame_size_ms=60)
    try:
        _encode_pcm(encoder, _synth_pcm24k(voice, syn_config, up, down, text), packets.append)
    finally:
        encoder.close()
    return packets


class TTSProvider(TTSProviderBase):
    thinking_filler = None   # set in __init__ unless `filler.enabled` is false

    def __init__(self, config, delete_audio_file):
        super().__init__(config, delete_audio_file)
        self.interface_type = InterfaceType.SINGLE_STREAM
        self.voice = config.get("private_voice") or config.get(
            "voice", "en_GB-cori-medium"
        )
        self.audio_format = "pcm"
        self.before_stop_play_files = []

        # pitch_scale > 1.0 raises pitch (and shortens duration) via a resample trick.
        # length_scale is Piper's native speed knob: <1.0 faster, >1.0 slower, pitch preserved.
        self.pitch_scale = float(config.get("pitch_scale", 1.0))
        if self.pitch_scale <= 0:
            raise ValueError(
                f"piper_local: pitch_scale must be positive, got {self.pitch_scale}"
            )
        length_scale = config.get("length_scale")
        self.syn_config = (
            SynthesisConfig(length_scale=float(length_scale))
            if length_scale is not None
            else None
        )

        model_path = config.get("model_path")
        config_path = config.get("config_path")
        if not model_path or not os.path.exists(model_path):
            raise ValueError(
                f"piper_local: model_path missing or not found: {model_path!r}"
            )
        if not config_path or not os.path.exists(config_path):
            raise ValueError(
                f"piper_local: config_path missing or not found: {config_path!r}"
            )

        self.voice_obj = load_voice(model_path, config_path)

        self.opus_encoder = opus_encoder_utils.OpusEncoderUtils(
            sample_rate=24000, channels=1, frame_size_ms=60
        )

        src_rate = int(self.voice_obj.config.sample_rate)
        self._src_rate = src_rate
        # Tell scipy the source is faster than it really is — the polyphase resample
        # to 24000 Hz then produces fewer output samples, so playback ends up
        # shorter + higher-pitched ("chipmunk" trick).
        effective_rate = max(1, int(round(src_rate * self.pitch_scale)))
        if effective_rate == 24000:
            self._up = 1
            self._down = 1
        else:
            g = gcd(effective_rate, 24000)
            self._up = 24000 // g
            self._down = effective_rate // g

        logger.bind(tag=TAG).info(
            f"piper_local loaded voice={self.voice!r} src_rate={src_rate} "
            f"pitch_scale={self.pitch_scale} length_scale={length_scale} "
            f"resample={self._up}/{self._down}"
        )
        self.thinking_filler = self._build_filler(config, model_path, config_path, length_scale)

    def _build_filler(self, config, model_path, config_path, length_scale):
        """The "Hmm..." for slow replies (filler.py), or None when `filler.enabled` is false.

        Clips are rendered once per process in a background thread (never on the connection's
        path); `receiveAudioHandle.startToChat` arms it, the text thread below cancels it."""
        log = lambda message: logger.bind(tag=TAG).info(message)  # noqa: E731
        cfg = parse_config(config.get("filler"), log)
        if not cfg.enabled:
            return None
        voice, syn, up, down = self.voice_obj, self.syn_config, self._up, self._down
        key = (str(model_path), str(config_path), self.pitch_scale, length_scale, cfg.phrases)
        clips = shared_clips(key, cfg.phrases, lambda text: _render_clip(voice, syn, up, down, text), log)
        return ThinkingFiller(
            delay_s=cfg.delay_s, clips=clips, emit=self._emit_filler, log=log,
            is_aborted=lambda: bool(getattr(getattr(self, "conn", None), "client_abort", False)
                                    or getattr(getattr(self, "conn", None), "is_exiting", False)),
        )

    def _emit_filler(self, text, packets):
        """Queue a pre-rendered clip exactly as text_to_speak queues a sentence (FIRST, then packets)."""
        self.tts_audio_queue.put((SentenceType.FIRST, [], text))
        for packet in packets:
            self.handle_opus(packet)

    def tts_text_priority_thread(self):
        while not self.conn.stop_event.is_set():
            try:
                message = self.tts_text_queue.get(timeout=1)
                if self.thinking_filler is not None and message.sentence_type != SentenceType.FIRST:
                    self.thinking_filler.cancel()   # reply text (or the end of the turn) is here
                if message.sentence_type == SentenceType.FIRST:
                    self.tts_stop_request = False
                    self.processed_chars = 0
                    self.tts_text_buff = []
                    self.is_first_sentence = True  # base class resets this; this override did not
                    self.before_stop_play_files.clear()
                elif ContentType.TEXT == message.content_type:
                    self.tts_text_buff.append(message.content_detail)
                    segment_text = self._get_segment_text()
                    if segment_text:
                        self.to_tts_single_stream(segment_text)
                elif ContentType.FILE == message.content_type:
                    if message.content_file and os.path.exists(message.content_file):
                        self._process_audio_file_stream(
                            message.content_file,
                            callback=lambda audio_data: self.handle_audio_file(
                                audio_data, message.content_detail
                            ),
                        )

                if message.sentence_type == SentenceType.LAST:
                    self._process_remaining_text_stream(True)
            except queue.Empty:
                continue
            except Exception as e:
                logger.bind(tag=TAG).error(
                    f"Piper TTS text thread error: {e}\n{traceback.format_exc()}"
                )

    def _get_segment_text(self):
        """Next chunk to synthesise: the first clause of a reply, then sentence by sentence.

        Replaces the base class chooser (see clause_chunker.py for the rules)."""
        current_text = "".join(self.tts_text_buff)[self.processed_chars :]
        end = next_segment_end(current_text, self.is_first_sentence)
        if end:
            self.processed_chars += end
            self.is_first_sentence = False
            return textUtils.get_string_no_punctuation_or_emoji(current_text[:end])
        if self.tts_stop_request and current_text:
            self.is_first_sentence = True
            return current_text
        return None

    def _process_remaining_text_stream(self, is_last=False):
        full_text = "".join(self.tts_text_buff)
        remaining_text = full_text[self.processed_chars :]
        if remaining_text:
            segment_text = textUtils.get_string_no_punctuation_or_emoji(remaining_text)
            if segment_text:
                self.to_tts_single_stream(segment_text, is_last)
                self.processed_chars += len(full_text)
            else:
                self._process_before_stop_play_files()
        else:
            self._process_before_stop_play_files()

    def to_tts_single_stream(self, text, is_last=False):
        text = MarkdownCleaner.clean_markdown(text)
        try:
            self.text_to_speak(text, is_last)
        except Exception as e:
            logger.bind(tag=TAG).error(f"Piper synth failed for {text!r}: {e}")
        return None

    def text_to_speak(self, text, is_last):
        try:
            self.tts_audio_queue.put((SentenceType.FIRST, [], text))
            pcm = _synth_pcm24k(self.voice_obj, self.syn_config, self._up, self._down, text)
            if not pcm:
                logger.bind(tag=TAG).warning(
                    f"Piper returned no audio for {text!r}"
                )
                if is_last:
                    self._process_before_stop_play_files()
                return

            _encode_pcm(self.opus_encoder, pcm, self.handle_opus)

            if is_last:
                self._process_before_stop_play_files()

        except Exception as e:
            logger.bind(tag=TAG).error(
                f"Piper synth exception for {text!r}: {e}"
            )
            self.tts_audio_queue.put((SentenceType.LAST, [], None))

    async def close(self):
        if self.thinking_filler is not None:
            self.thinking_filler.cancel()
        await super().close()
        if hasattr(self, "opus_encoder"):
            self.opus_encoder.close()
