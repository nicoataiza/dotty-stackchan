"""Send TTS audio a little ahead of real time, so WiFi jitter does not become audible gaps.

Upstream ``core/utils/audioRateController.py`` releases each 60 ms Opus frame exactly when it is due,
so the robot's only cushion is the 5 frames (~300 ms) ``sendAudioHandle.py`` sends unpaced at the
start of a turn. After any pause inside a reply (the next sentence still rendering, a tool call) the
controller restarts at "now" and the cushion is ~0, so a WiFi hiccup longer than one frame is heard as
a stutter. On 2026-12-08 the robot's log showed exactly that ("2520 ms audio in 3050 ms").

This patch lets the controller release frames up to ``AUDIO_LEAD_MS`` early, at all times, and adds the
same amount to the end-of-reply wait so the server still waits for the robot to finish playing. The
robot's decode queue holds 1200 ms (``MAX_DECODE_PACKETS_IN_QUEUE`` in the firmware), so 300 ms of
pre-buffer plus a 400 ms lead stays well inside it. Barge-in is unchanged: the robot clears its queue.

Usage: patch-audio-lead.py <core/utils/audioRateController.py> <core/handle/sendAudioHandle.py>
AI-drafted (Claude Opus 5.5); human review pending.
"""

from pathlib import Path
import sys


AUDIO_LEAD_MS = 400

RATE_EDITS = (
    ("TAG = __name__\n",
     f"TAG = __name__\nAUDIO_LEAD_MS = {AUDIO_LEAD_MS}  # Dotty: send this far ahead of real time (jitter cushion)\n",
     "rate-controller TAG"),
    ("                    if elapsed_ms < output_ms:\n",
     "                    if elapsed_ms + AUDIO_LEAD_MS < output_ms:  # Dotty: jitter lead\n",
     "rate-controller due check"),
)

SEND_EDITS = (
    ("from core.utils.audioRateController import AudioRateController\n",
     "from core.utils.audioRateController import AudioRateController, AUDIO_LEAD_MS  # Dotty: jitter lead\n",
     "sendAudioHandle import"),
    ("        pre_buffer_playback_time = (PRE_BUFFER_COUNT + 2) * frame_duration_ms / 1000.0\n",
     "        pre_buffer_playback_time = (PRE_BUFFER_COUNT + 2) * frame_duration_ms / 1000.0"
     " + AUDIO_LEAD_MS / 1000.0  # Dotty: lead still playing\n",
     "sendAudioHandle completion wait"),
)


def _apply(source: str, edits) -> str:
    for old, new, what in edits:
        if new in source:
            continue
        if source.count(old) != 1:
            raise ValueError(f"{what} anchor not found exactly once")
        source = source.replace(old, new, 1)
    return source


def patch_rate_controller(source: str) -> str:
    return _apply(source, RATE_EDITS)


def patch_send_audio(source: str) -> str:
    return _apply(source, SEND_EDITS)


def main(rate_path: Path, send_path: Path) -> None:
    for path, fn in ((rate_path, patch_rate_controller), (send_path, patch_send_audio)):
        source = path.read_text(encoding="utf-8")
        try:
            updated = fn(source)
        except ValueError as exc:
            raise SystemExit(f"{path}: {exc}")
        if updated != source:
            path.write_text(updated, encoding="utf-8")
        print(f"patched {path.name}: audio lead {AUDIO_LEAD_MS} ms")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
