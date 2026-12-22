"""Replays synthetic halls through the real ears: Piper voices as the crowd and as a visitor. No microphone, no network."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ears
from sounds import RATE, Speaker

ROOT = Path(__file__).resolve().parents[1]
LINES = ["Hello robot, can you tell me what is the biggest planet in the solar system?", "I think the volcano project over there was much better than this one.",
         "Where is the canteen, I am really hungry and the queue is too long.", "Please come this way, the judges are waiting near the main stage.",
         "Did you see the match last night, it was completely unbelievable.", "My teacher said we have to finish the whole report before Monday."]


@pytest.fixture(scope="session")
def voices():
    piper = pytest.importorskip("piper_tts")
    v = piper.PiperVoice.load(str(ROOT / "assets/piper/en_US-lessac-low.onnx"))
    out = []
    still = piper.SynthesisConfig(noise_scale=0, noise_w_scale=0)          # the same voices on every run
    for line in LINES:
        x = np.concatenate([c.audio_float_array for c in v.synthesize(line, still)]).astype(np.float32)
        out.append(x / np.sqrt(np.mean(x[np.abs(x) > .01] ** 2)))
    return out


def crowd(voices, sec, rms, n=14, seed=0):
    """Many voices at different pitches, start points and distances, plus hall rumble."""
    r = np.random.default_rng(seed)
    out = np.zeros(int(16000 * sec), np.float32)
    for _ in range(n):
        pitch, gain, i = r.uniform(.75, 1.35), r.uniform(.3, 1), 0
        while i < len(out):
            x = voices[r.integers(1, len(voices))]
            x = np.interp(np.arange(0, len(x), pitch), np.arange(len(x)), x) * gain * r.uniform(.6, 1.2)
            k = min(len(x), len(out) - i)
            out[i:i + k] += x[:k]
            i += k + int(r.uniform(0, 16000))
    out += np.cumsum(r.normal(0, .02, len(out))) * 0 + r.normal(0, .25, len(out))
    return out / np.sqrt(np.mean(out ** 2)) * rms


class Log:
    def __init__(self):
        self.ev, self.t, self.sent = [], 0.0, 0
    def start(self, a): self.ev.append((round(self.t, 1), "start")); self.sent = len(a)
    def audio(self, a): self.sent += len(a)
    def end(self): self.ev.append((round(self.t, 1), "end"))
    def cancel(self): self.ev.append((round(self.t, 1), "cancel"))
    def barge_in(self): self.ev.append((round(self.t, 1), "barge"))
    def count(self, k): return sum(e[1] == k for e in self.ev)


class Quiet:
    speaking = False
    def loudest(self, a, b): return 0.0


def listen(audio, face=None, palm=None, speaker=None, enabled=True):
    log, now = Log(), [100.0]
    e = ears.Ears(log, speaker or Quiet(), face=lambda: face, palm=lambda: bool(palm and palm(now[0] - 100)), cfg={"speech_level_ref": 1800.0},
                  clock=lambda: now[0])
    e.set_enabled(enabled)
    x = np.clip(audio, -32767, 32767).astype(np.int16)
    for i in range(0, len(x) - 480, 480):
        now[0] = 100 + i / 16000
        log.t = i / 16000
        if speaker:
            speaker.tick(now[0])
        e.feed(x[i:i + 480], now[0])
    return log, e


def add(base, x, at, rms):
    i = int(at * 16000)
    base[i:i + len(x)] += x * rms
    return base


def test_quiet_room_hears_one_question(voices):
    a = add(np.random.default_rng(0).normal(0, 15, 16000 * 10).astype(np.float32), voices[0], 3, 1500)
    log, _ = listen(a)
    assert [e[1] for e in log.ev] == ["start", "end"], log.ev
    assert log.sent >= len(voices[0]) * .95                     # nothing clipped off


def test_crowd_alone_never_starts_a_turn_when_nobody_stands_there(voices):
    log, e = listen(crowd(voices, 90, 500), face=False)
    assert e.loud
    assert log.count("end") <= 1, log.ev                        # one is possible before loud mode is recognised


@pytest.mark.parametrize("seed", [1, 2])
def test_crowd_with_a_silent_visitor_rarely_starts_a_turn(voices, seed):
    log, e = listen(crowd(voices, 90, 500, seed=seed), face=True)
    assert log.count("end") <= 3, log.ev


def test_near_voice_over_the_crowd_is_heard_and_ends(voices):
    a = crowd(voices, 40, 450, seed=3)
    for at in (12, 24):
        add(a, voices[0], at, 2200)
    log, _ = listen(a, face=True)
    for at in (12, 24):
        assert any(k == "start" and at - .7 < t < at + 1.2 for t, k in log.ev), log.ev
        assert any(k == "end" and at + 3 < t < at + len(voices[0]) / 16000 + 2.5 for t, k in log.ev), log.ev


def test_hopeless_room_needs_the_palm(voices):
    a = crowd(voices, 30, 1500, seed=4)
    add(a, voices[0], 14, 2600)
    log, e = listen(a, face=True)
    assert e.wants_palm
    assert not any(t > 6 and k == "end" for t, k in log.ev), log.ev
    log, _ = listen(a, face=True, palm=lambda t: 13.6 < t < 19)
    assert [k for t, k in log.ev if t > 6] == ["start", "end"], log.ev


class Talking(Quiet):
    """A speaker playing `voice` from t=2 on, for the echo tests."""
    def __init__(self, voice): self.v, self.now = voice, 0.0
    def tick(self, t): self.now = t - 100
    def rms(self, t):
        i = int((t - 2) * 16000)
        return float(np.sqrt(np.mean(self.v[i:i + 480] ** 2))) if 0 <= i < len(self.v) - 480 else 0.0
    @property
    def speaking(self): return 2 <= self.now < 2 + len(self.v) / 16000
    def loudest(self, a, b): return max(self.rms(t) for t in np.arange(a - 100, b - 100, .03))


def test_he_does_not_interrupt_himself_but_a_visitor_can(voices):
    own = np.concatenate(voices[1:6]) * .12
    echo = np.r_[np.zeros(2 * 16000), own * 32768 * .35, np.zeros(16000 * 3)].astype(np.float32)
    echo += np.random.default_rng(1).normal(0, 20, len(echo))
    log, _ = listen(echo.copy(), face=True, speaker=Talking(own))
    assert log.ev == [], log.ev
    log, _ = listen(add(echo.copy(), voices[0], 9, 5200), face=True, speaker=Talking(own))
    assert log.ev and log.ev[0][1] == "barge" and 9 < log.ev[0][0] < 10.6, log.ev


def test_voice_effect_has_no_seams():
    from sounds import EvilVoice
    x = np.sin(2 * np.pi * 220 * np.arange(RATE) / RATE).astype(np.float32) * .5
    whole = EvilVoice()(x)
    fx = EvilVoice()
    parts = np.concatenate([fx(c) for c in np.array_split(x, 37)])
    n = min(len(whole), len(parts))
    assert abs(len(whole) - len(parts)) <= 2 and np.abs(whole[:n] - parts[:n]).max() < .02


def test_speaker_clock_follows_playback():
    s = Speaker(enabled=False)
    s.say((np.ones(4800) * 9000).astype("<i2").tobytes())
    s.held = True
    assert not s.pull(480).any()
    s.held = False
    assert s.pull(480).any() and s.total_out == 480
    s.flush()
    assert s.total_out == s.total_in and not s.pull(480).any()


@pytest.mark.parametrize("name", ["hum", "giggle", "purr", "hmm", "curious", "sigh", "sniff", "win", "wake", "yawn"])
def test_his_own_noises_are_not_a_visitor(name):
    from sounds import sfx
    x = np.interp(np.arange(0, len(sfx(name)), 1.5), np.arange(len(sfx(name))), sfx(name))
    room = np.random.default_rng(2).normal(0, 20, 16000 * 5).astype(np.float32)
    room[32000:32000 + len(x)] += (x * 32768 * .35)[:len(room) - 32000]

    class Noises(Talking):
        speaking = False
        def rms(self, t):
            i = int((t - 2) * 16000)
            return float(np.sqrt(np.mean(x[i:i + 480] ** 2))) if 0 <= i < len(x) - 480 else 0.0
    log, _ = listen(room, face=True, speaker=Noises(x))
    assert log.ev == [], log.ev


@pytest.mark.parametrize("n,rms", [(2, 500), (4, 900), (14, 500)])
def test_without_a_camera_the_crowd_still_does_not_reach_him(voices, n, rms):
    log, _ = listen(crowd(voices, 60, rms, n=n, seed=n), face=None)
    assert log.count("end") <= 1, log.ev


def test_without_a_camera_a_near_voice_does(voices):
    a = add(crowd(voices, 20, 300, seed=3), voices[0], 9, 2200)
    log, _ = listen(a, face=None)
    assert any(k == "start" and 8 < t < 11 for t, k in log.ev), log.ev
