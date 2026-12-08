# Pi image: Dotty's pinned xiaozhi image + only the layers the Pi voice loop needs.
# (Dotty's root Dockerfile also installs faster-whisper/ctranslate2 for GPU Whisper and sets CUDA
# library paths; neither is used here.) AI-drafted (Claude Sonnet 5.5); human review pending.
FROM ghcr.io/xinnan-tech/xiaozhi-esp32-server@sha256:3accd82a7d1a6c01c58f32f6199400a11655d607780b80219493123dedbb347e

RUN pip install --no-cache-dir piper-tts==1.8.0 scipy==1.15.3 numpy==1.26.4 mido==1.3.3 sherpa-onnx==1.13.2

COPY scripts/patch-tts-server-push.py /tmp/patch-tts-server-push.py
RUN python /tmp/patch-tts-server-push.py \
        /opt/xiaozhi-esp32-server/core/providers/tts \
        /opt/xiaozhi-esp32-server/core/handle/sendAudioHandle.py

COPY scripts/patch-asr-preroll.py /tmp/patch-asr-preroll.py
RUN python /tmp/patch-asr-preroll.py /opt/xiaozhi-esp32-server/core/providers/asr/base.py

# play_song / dances render MIDI through fluidsynth + the GM soundfont (~141 MB download).
# Last layer so Python-dependency iteration keeps it cached. Build with
# `--build-arg WITH_FLUIDSYNTH=0` to skip it (play_song then cannot render MIDI).
ARG WITH_FLUIDSYNTH=1
RUN if [ "$WITH_FLUIDSYNTH" = "1" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends fluidsynth fluid-soundfont-gm \
        && rm -rf /var/lib/apt/lists/*; \
    fi

# Send TTS audio 400 ms ahead of real time so WiFi jitter on the robot's link is not heard as stutter
# (last layer: changing it does not rebuild fluidsynth).
COPY scripts/patch-audio-lead.py /tmp/patch-audio-lead.py
RUN python /tmp/patch-audio-lead.py \
        /opt/xiaozhi-esp32-server/core/utils/audioRateController.py \
        /opt/xiaozhi-esp32-server/core/handle/sendAudioHandle.py
