"""The thinking filler's timer, clip cache and config (custom-providers/piper_local/filler.py).

Pure module, loaded by path. Timers are fakes fired by hand, so nothing sleeps.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import importlib.util
import sys
import threading
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "piper_filler_t", Path(__file__).resolve().parent.parent / "custom-providers" / "piper_local" / "filler.py")
f = importlib.util.module_from_spec(_spec)
sys.modules["piper_filler_t"] = f   # dataclasses look their module up here
_spec.loader.exec_module(f)


class FakeTimer:
    made = []

    def __init__(self, interval, fn, args=()):
        self.interval, self.fn, self.args = interval, fn, args
        self.started = self.cancelled = False
        self.daemon = False
        FakeTimer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.fn(*self.args)


class Clips:
    def __init__(self, clip=("Hmm...", [b"a", b"b"])):
        self.clip = clip

    def pick(self):
        return self.clip


def make(clips=None, aborted=lambda: False, emit=None):
    FakeTimer.made = []
    out = []
    logs = []
    filler = f.ThinkingFiller(
        delay_s=0.6, clips=clips or Clips(), emit=emit or (lambda t, p: out.append((t, p))),
        is_aborted=aborted, log=logs.append, timer_factory=FakeTimer)
    return filler, out, logs


# ---- timer decision ------------------------------------------------------------------

def test_arm_starts_a_daemon_timer_with_the_delay_and_does_not_emit_yet():
    filler, out, _ = make()
    filler.arm()
    t = FakeTimer.made[0]
    assert (t.interval, t.started, t.daemon) == (0.6, True, True)
    assert out == []


def test_fires_when_no_reply_arrived():
    filler, out, logs = make()
    filler.arm()
    FakeTimer.made[0].fire()
    assert out == [("Hmm...", [b"a", b"b"])]
    assert any("played" in m for m in logs)


def test_reply_before_the_delay_means_no_filler():
    filler, out, _ = make()
    filler.arm()
    filler.cancel()
    assert FakeTimer.made[0].cancelled
    FakeTimer.made[0].fire()          # a timer thread that was already waking up
    assert out == []


def test_never_twice_for_one_arm():
    filler, out, _ = make()
    filler.arm()
    FakeTimer.made[0].fire()
    FakeTimer.made[0].fire()
    assert len(out) == 1


def test_cancel_after_fire_and_double_cancel_are_harmless():
    filler, out, _ = make()
    filler.arm()
    FakeTimer.made[0].fire()
    filler.cancel()
    filler.cancel()
    assert len(out) == 1


def test_rearm_supersedes_the_previous_timer():
    filler, out, _ = make()
    filler.arm()
    filler.arm()
    first, second = FakeTimer.made
    assert first.cancelled
    first.fire()
    assert out == []
    second.fire()
    assert len(out) == 1


def test_a_new_turn_can_fire_again_after_the_previous_one_fired():
    filler, out, _ = make()
    filler.arm()
    FakeTimer.made[0].fire()
    filler.arm()
    FakeTimer.made[1].fire()
    assert len(out) == 2


def test_abort_before_the_delay_keeps_it_silent():
    filler, out, logs = make(aborted=lambda: True)
    filler.arm()
    FakeTimer.made[0].fire()
    assert out == [] and any("aborted" in m for m in logs)


def test_unreadable_abort_state_counts_as_aborted():
    def boom():
        raise RuntimeError("no conn")
    filler, out, _ = make(aborted=boom)
    filler.arm()
    FakeTimer.made[0].fire()
    assert out == []


def test_clips_not_ready_is_skipped_and_logged():
    filler, out, logs = make(clips=Clips(clip=None))
    filler.arm()
    FakeTimer.made[0].fire()
    assert out == [] and any("no clip" in m for m in logs)


def test_emit_failure_is_swallowed_and_logged():
    def bad(text, packets):
        raise OSError("queue gone")
    filler, _, logs = make(emit=bad)
    filler.arm()
    FakeTimer.made[0].fire()
    assert any("queueing" in m and "OSError" in m for m in logs)


def test_cancel_waits_for_a_filler_that_is_mid_queue():
    """The reply's cancel() must not return until the filler is completely queued."""
    in_emit, release, order = threading.Event(), threading.Event(), []

    def slow_emit(text, packets):
        in_emit.set()
        release.wait(2)
        order.append("filler queued")

    filler, _, _ = make(emit=slow_emit)
    filler.arm()
    firing = threading.Thread(target=FakeTimer.made[0].fire)
    firing.start()
    assert in_emit.wait(2)
    cancelling = threading.Thread(target=lambda: (filler.cancel(), order.append("cancel returned")))
    cancelling.start()
    cancelling.join(0.2)
    assert cancelling.is_alive()       # blocked behind the filler
    release.set()
    firing.join(2)
    cancelling.join(2)
    assert order == ["filler queued", "cancel returned"]


def test_real_timer_fires_once_after_the_delay():
    out = []
    done = threading.Event()
    filler = f.ThinkingFiller(delay_s=0.01, clips=Clips(), is_aborted=lambda: False,
                              emit=lambda t, p: (out.append(t), done.set()))
    filler.arm()
    assert done.wait(2)
    assert out == ["Hmm..."]


# ---- clips cache ---------------------------------------------------------------------

def test_clips_render_once_in_the_background_and_skip_failures():
    calls, logs = [], []

    def render(phrase):
        calls.append(phrase)
        if phrase == "bad":
            raise RuntimeError("synth died")
        return [] if phrase == "silent" else [bytearray(b"x"), b"y"]

    clips = f.FillerClips(["Hmm", "bad", "silent", "Ok"], render, logs.append)
    assert clips.pick() is None                      # nothing rendered before start()
    clips.start()
    clips.start()                                    # idempotent
    for t in threading.enumerate():
        if t.name == "piper-filler-render":
            t.join(2)
    assert calls == ["Hmm", "bad", "silent", "Ok"]
    assert clips.pick(lambda ready: ready[-1]) == ("Ok", [b"x", b"y"])
    assert clips.pick()[0] in ("Hmm", "Ok")
    assert any("could not render 'bad'" in m for m in logs) and any("2/4" in m for m in logs)


def test_shared_clips_returns_one_instance_per_key_and_renders_once():
    calls = []
    key = ("model", "cfg", 1.0, None, ("Hmm",))
    f._SHARED.pop(key, None)
    a = f.shared_clips(key, ["Hmm"], lambda p: calls.append(p) or [b"p"])
    b = f.shared_clips(key, ["Hmm"], lambda p: calls.append(p) or [b"p"])
    assert a is b
    for t in threading.enumerate():
        if t.name == "piper-filler-render":
            t.join(2)
    assert calls == ["Hmm"]
    assert f.shared_clips(("other",), ["Hmm"], lambda p: [b"q"]) is not a


# ---- config --------------------------------------------------------------------------

def test_defaults_when_absent_or_garbage():
    for raw in (None, "yes", 7, [], {}):
        cfg = f.parse_config(raw)
        assert (cfg.enabled, cfg.delay_s, cfg.phrases) == (True, 0.6, f.DEFAULT_PHRASES)


def test_filler_false_shorthand_and_enabled_words():
    assert f.parse_config(False).enabled is False
    assert f.parse_config({"enabled": "off"}).enabled is False
    assert f.parse_config({"enabled": "No"}).enabled is False
    assert f.parse_config({"enabled": "yes"}).enabled is True


def test_unknown_enabled_value_stays_on_and_logs():
    logs = []
    assert f.parse_config({"enabled": "maybe"}, logs.append).enabled is True
    assert any("not understood" in m for m in logs)


def test_delay_is_clamped_and_bad_values_fall_back():
    assert f.parse_config({"delay_ms": 250}).delay_s == 0.25
    assert f.parse_config({"delay_ms": "900"}).delay_s == 0.9
    assert f.parse_config({"delay_ms": -5}).delay_s == 0.0
    assert f.parse_config({"delay_ms": 10**9}).delay_s == f.MAX_DELAY_MS / 1000
    logs = []
    for bad in ("soon", None, True, float("nan"), float("inf"), [1]):
        assert f.parse_config({"delay_ms": bad}, logs.append).delay_s == 0.6
    assert len(logs) == 6


def test_phrases_are_cleaned_deduped_and_capped():
    raw = {"phrases": ["  Hmm...  ", "Hmm...", "Let me   think …", "\U0001F914", "", 5, "x" * 61, "One sec"]}
    assert f.parse_config(raw).phrases == ("Hmm...", "Let me think", "One sec")
    many = {"phrases": [f"p{i}" for i in range(40)]}
    assert len(f.parse_config(many).phrases) == f.MAX_PHRASES


def test_no_usable_phrases_logs_and_uses_defaults_but_absent_is_quiet():
    logs = []
    assert f.parse_config({"phrases": ["\U0001F914", ""]}, logs.append).phrases == f.DEFAULT_PHRASES
    assert logs
    quiet = []
    f.parse_config({}, quiet.append)
    assert quiet == []


def test_default_phrases_are_short_ascii_and_emoji_free():
    for p in f.DEFAULT_PHRASES:
        assert p.isascii() and len(p) <= f.MAX_PHRASE_CHARS


@pytest.mark.parametrize("name", ["_quiet"])
def test_quiet_logger_accepts_anything(name):
    assert getattr(f, name)("x") is None


# ---- holding: mic ignored while the filler is out and the reply is not (2026-12-08) ----------

class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make_clocked(**kw):
    clock = Clock()
    FakeTimer.made = []
    out = []
    filler = f.ThinkingFiller(delay_s=0.6, clips=kw.get("clips") or Clips(),
                              emit=kw.get("emit") or (lambda t, p: out.append((t, p))),
                              is_aborted=kw.get("aborted", lambda: False), log=lambda m: None,
                              timer_factory=FakeTimer, clock=clock)
    return filler, clock, out


def test_not_holding_before_anything_fires():
    filler, _, _ = make_clocked()
    assert filler.holding() is False
    filler.arm()
    assert filler.holding() is False          # armed but not fired: the robot is not "speaking" yet


def test_holding_from_fire_until_the_reply_cancels_it():
    filler, _, out = make_clocked()
    filler.arm()
    FakeTimer.made[0].fire()
    assert out and filler.holding() is True
    filler.cancel()                           # reply text arrived
    assert filler.holding() is False


def test_a_new_turn_clears_the_hold():
    filler, _, _ = make_clocked()
    filler.arm()
    FakeTimer.made[0].fire()
    filler.arm()
    assert filler.holding() is False


def test_hold_expires_after_the_cap_so_the_user_can_speak_again():
    filler, clock, _ = make_clocked()
    filler.arm()
    FakeTimer.made[0].fire()
    clock.t += f.HOLD_MAX_S - 0.01
    assert filler.holding() is True
    clock.t += 0.02
    assert filler.holding() is False


@pytest.mark.parametrize("kw", [
    {"aborted": lambda: True},
    {"clips": Clips(clip=None)},
    {"emit": lambda t, p: (_ for _ in ()).throw(RuntimeError("queue gone"))},
])
def test_no_hold_when_nothing_was_played(kw):
    filler, _, _ = make_clocked(**kw)
    filler.arm()
    FakeTimer.made[0].fire()
    assert filler.holding() is False
