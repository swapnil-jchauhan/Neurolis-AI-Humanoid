"""Everything Neurolis can make you hear: one always-open speaker that mixes his streamed voice with synthesised
robot noises, and knows exactly what is audible right now (for lip sync, subtitles and echo rejection)."""

import math
import shutil
import subprocess
import sys
import threading
import time
import wave
from collections import deque
from pathlib import Path

import numpy as np

RATE = 24000                    # Gemini Live speaks 24 kHz mono
BLOCK = 480                     # 20 ms


# ---------------------------------------------------------------- robot noises, synthesised once on first use

def _t(sec):
    return np.arange(int(RATE * sec)) / RATE


def _env(n, attack=.008, release=.06):
    e = np.ones(n)
    a, r = min(n, int(RATE * attack)), min(n, int(RATE * release))
    e[:a] *= np.linspace(0, 1, a)
    e[n - r:] *= np.linspace(1, 0, r) ** 1.5
    return e


def _glide(*freqs, sec, vibrato=0.0, wobble=0.0, tone=.35):
    """A voiced chirp sliding through `freqs`; `tone` adds the reedy overtones that make it a creature, not a beep."""
    t = _t(sec)
    f = np.exp(np.interp(np.linspace(0, len(freqs) - 1, len(t)), range(len(freqs)), np.log(freqs)))
    f = f * (1 + vibrato * np.sin(2 * np.pi * 7 * t) + wobble * np.sin(2 * np.pi * 31 * t))
    p = 2 * np.pi * np.cumsum(f) / RATE
    s = np.sin(p) + tone * np.sin(2 * p + .4) + tone * .5 * np.sin(3 * p) + .1 * np.sin(.5 * p)
    return s * _env(len(t)) * .32


def _rest(sec):
    return np.zeros(int(RATE * sec))


def _noise(sec, lo, hi, seed=0):
    n = int(RATE * sec)
    f = np.fft.rfftfreq(n, 1 / RATE)
    s = np.fft.irfft(np.fft.rfft(np.random.default_rng(seed).normal(0, 1, n)) * (1 / (1 + (lo / np.maximum(f, 1)) ** 4)) * (1 / (1 + (f / hi) ** 4)), n)
    return s / (np.abs(s).max() + 1e-9)


def _seq(*parts):
    return np.concatenate(parts)


def _mix(*parts):
    out = np.zeros(max(int(RATE * at) + len(p) for at, p in parts))
    for at, p in parts:
        i = int(RATE * at)
        out[i:i + len(p)] += p
    return out


def _clank(seed, size=1.0):
    """A heavy plate locking home: a thud, inharmonic steel ringing, a rattle."""
    t = _t(1.1)
    r = np.random.default_rng(seed)
    ring = sum(a * np.sin(2 * np.pi * f * r.uniform(.96, 1.04) / size * t + r.uniform(0, 6)) * np.exp(-t * d)
               for f, a, d in ((187, .5, 9), (431, .5, 7), (733, .42, 9), (1187, .34, 12), (1861, .26, 15), (2903, .16, 21), (4177, .1, 30)))
    thud = np.sin(2 * np.pi * (46 + 70 * np.exp(-t * 30)) * t) * np.exp(-t * 11) * 1.3
    hit = _noise(1.1, 900, 7000, seed) * np.exp(-t * 60) * .9
    rattle = _noise(1.1, 1500, 6000, seed + 9) * np.exp(-t * 12) * (np.sin(2 * np.pi * 27 * t) > .55) * .16
    return np.tanh((ring * .75 + thud + hit + rattle) * 1.3) * .62


def _grind(sec=3.6):
    """Metal dragged over metal under a motor that is straining."""
    t = _t(sec)
    load = .6 + .4 * np.sin(2 * np.pi * 1.7 * t + 2 * np.sin(2 * np.pi * .6 * t))
    p = 2 * np.pi * np.cumsum(38 + 16 * load) / RATE
    motor = np.sign(np.sin(p)) * .25 + np.sin(p * 2.01) * .3 + np.sin(p * 5.03) * .16
    teeth = _noise(sec, 500, 3800, 3) * (np.maximum(0, np.sin(p * .5)) ** 3) * load
    return np.tanh((motor + teeth * 1.5) * 1.4) * np.minimum(1, t / .5) * np.minimum(1, (sec - t) / .6) * .36


def _growl(sec=2.6):
    """Low, throaty, not quite animal."""
    t = _t(sec)
    f = np.interp(t, (0, .5, 1.7, sec), (44, 62, 54, 33)) * (1 + .05 * np.sin(2 * np.pi * 5.3 * t))
    p = 2 * np.pi * np.cumsum(f) / RATE
    saw = sum(np.sin(p * k + .7 * math.sin(k)) / k ** .8 for k in range(1, 22))
    flutter = .55 + .45 * np.sin(2 * np.pi * 23 * t + 3 * np.sin(2 * np.pi * 2.1 * t))
    throat = np.sin(2 * np.pi * 310 * t) * saw * .22
    breath = _noise(sec, 200, 1600, 5) * .35
    return np.tanh((saw * .42 + throat + breath) * flutter * 1.6) * _env(len(t), .35, .9) * .72


def _glitch(sec=1.9):
    """Digital stutter: his own voice chopped to pieces."""
    r, out = np.random.default_rng(4), []
    while sum(map(len, out)) < RATE * sec:
        d = r.uniform(.018, .075)
        k = r.integers(0, 4)
        bit = (_glide(r.uniform(300, 2600), r.uniform(200, 3200), sec=d, tone=.9) if k == 0 else
               np.sign(np.sin(2 * np.pi * r.uniform(60, 900) * _t(d))) * .2 if k == 1 else
               _noise(d, 800, 9000, int(r.integers(99))) * .3 if k == 2 else _rest(d))
        bit = np.round(bit * 9) / 9
        out += [bit] * int(r.integers(1, 5))
    s = np.concatenate(out)[:int(RATE * sec)]
    return s * np.linspace(.6, 1, len(s)) * .8


def _infect():
    t = _t(2.9)
    crawl = _noise(2.9, 1800, 8000, 8) * (np.random.default_rng(2).random(len(t) // 240 + 1).repeat(240)[:len(t)] > .72) * .3
    drone = np.sin(2 * np.pi * np.cumsum(52 + 14 * t) / RATE) * .4 + np.sin(2 * np.pi * np.cumsum(55.5 + 14 * t) / RATE) * .4
    return (crawl + np.tanh(drone * 1.6) * .7) * np.minimum(1, t / 1.2) * np.minimum(1, (2.9 - t) / .5) * .55


def _servo(f0, f1, sec):
    t = _t(sec)
    p = 2 * np.pi * np.cumsum(np.interp(t, (0, .12 * sec, .85 * sec, sec), (f0, f1, f1 * 1.04, f0 * .8))) / RATE
    return (np.sin(p) * .5 + np.sin(p * 2.02) * .25 + np.sin(p * 7.1) * .08) * (.85 + .15 * np.sin(2 * np.pi * 44 * t)) * _env(len(t), .03, .08) * .16


def _ember():
    t = _t(1.3)
    return (np.sin(2 * np.pi * 41 * t) * np.exp(-t * 4) * 1.1 + _noise(1.3, 120, 900, 6) * np.exp(-t * 3) * np.minimum(1, t * 30) * .6) * .7


def _wav(name):
    with wave.open(str(Path(__file__).with_name("assets") / "sounds" / name)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, w.getnchannels()).mean(1) / 32768
        return np.interp(np.arange(0, len(x), w.getframerate() / RATE), np.arange(len(x)), x)


SFX = {
    # corruption
    "evil_glitch": _glitch, "infect": _infect, "ember": _ember, "grind": _grind, "growl": _growl,
    "power_down": lambda: _glide(900, 420, 130, 38, sec=1.3, wobble=.03, tone=.6) * 1.5,
    "clank": lambda: _clank(1), "clank2": lambda: _clank(2, .8) * .8,
    "servo": lambda: _seq(_servo(180, 420, .6), _servo(420, 250, .5), _servo(210, 560, .45)) * 2.2,
    "evil_exit": lambda: _mix((0, _glitch(.8)), (.3, _clank(7)), (.55, _clank(8, 1.2)), (.8, _glide(90, 260, 700, 1400, sec=1.6, tone=.5))),
    # him
    "wake": lambda: _seq(_glide(420, 640, sec=.12), _rest(.04), _glide(640, 980, sec=.12), _rest(.03), _glide(900, 1500, 1320, sec=.26, vibrato=.02)),
    "sleep": lambda: _seq(_glide(900, 700, sec=.18), _rest(.05), _glide(660, 460, sec=.2), _rest(.05), _glide(440, 220, sec=.5, vibrato=.03)),
    "chirp": lambda: _seq(_glide(900, 1500, sec=.09), _rest(.03), _glide(1300, 1750, 1500, sec=.12)),
    "curious": lambda: _seq(_glide(520, 600, sec=.12), _rest(.05), _glide(600, 1250, sec=.24, vibrato=.015)),
    "giggle": lambda: _seq(*[x for i in range(5) for x in (_glide(1150 - i * 60, 900 - i * 50, sec=.075), _rest(.035))]),
    "gasp": lambda: _mix((0, _noise(.32, 900, 6000, 2) * np.linspace(0, 1, int(RATE * .32)) ** 2 * .16), (.18, _glide(700, 1700, sec=.16))),
    "sigh": lambda: _glide(620, 560, 330, sec=.75, vibrato=.03, tone=.25) * .8,
    "sniff": lambda: _seq(_glide(520, 470, sec=.16, vibrato=.05), _rest(.08), _glide(480, 380, sec=.4, vibrato=.06)) * .8,
    "purr": lambda: _glide(150, 175, 150, 168, sec=1.3, tone=.7) * (.55 + .45 * np.sin(2 * np.pi * 24 * _t(1.3))) * 1.1,
    "hmm": lambda: _glide(300, 360, 340, 420, sec=.55, vibrato=.012, tone=.5) * .8,
    "huff": lambda: _seq(_glide(420, 300, sec=.12, wobble=.05, tone=.8), _rest(.05), _glide(380, 230, sec=.24, wobble=.06, tone=.8)),
    "boot": lambda: _wav("boot_loop.wav"),
    "yawn": lambda: _wav("yawn.wav"),
    "sneeze": lambda: _seq(_glide(500, 760, sec=.22), _rest(.12), _glide(640, 1050, sec=.25), _rest(.22),
                           _noise(.26, 900, 8000, 3) * _env(int(RATE * .26), .004, .2) * .5 + _glide(1500, 380, sec=.26) * .8),
    "hum": lambda: _seq(*[x for f, d in ((523, .2), (659, .2), (784, .3), (659, .2), (880, .45)) for x in (_glide(f, f, sec=d, vibrato=.012, tone=.2), _rest(.04))]) * .55,
    "whirr": lambda: _servo(340, 620, .38),
    "listen": lambda: _glide(880, 1180, sec=.07, tone=.1) * .5,
    "snap": lambda: _seq(_glide(1900, 1900, sec=.025, tone=.1), _rest(.05), _noise(.05, 2000, 9000, 4) * _env(int(RATE * .05), .002, .04) * .3),
    "tick": lambda: _glide(760, 740, sec=.06, tone=.1) * .8,
    "shoot": lambda: _glide(1100, 1500, sec=.22, tone=.2),
    "win": lambda: _seq(*[_glide(f, f * 1.01, sec=.11) for f in (523, 659, 784)], _glide(1047, 1060, sec=.4, vibrato=.015)),
    "lose": lambda: _seq(*[_glide(f, f * .96, sec=.2, vibrato=.02) for f in (494, 440, 392)], _glide(350, 250, sec=.6, vibrato=.05)),
    "oops": lambda: _seq(_glide(600, 420, sec=.16), _rest(.06), _glide(420, 260, sec=.34, vibrato=.03)),
}
_cache = {}


def sfx(name):
    if name not in _cache:
        _cache[name] = np.clip(SFX[name](), -1, 1).astype(np.float32)
    return _cache[name]


class EvilVoice:
    """Drops his voice into a steel chest: pitched down, doubled, ring-modulated. State carries across chunks so there
    are no clicks where one ends and the next begins."""
    SLOW = .87                  # playback speed, which is also the pitch

    def __init__(self):
        self.last, self.pos, self.n = 0.0, 0.0, 0
        self.tail = np.zeros(int(RATE * .031), np.float32)

    def __call__(self, x):
        buf = np.r_[self.last, x]                                   # continuous linear resampling
        at = np.arange(self.pos, len(buf) - 1, self.SLOW)
        y = np.interp(at, np.arange(len(buf)), buf).astype(np.float32)
        self.pos = (at[-1] + self.SLOW if len(at) else self.pos) - (len(buf) - 1)
        self.last = float(buf[-1])
        h = np.r_[self.tail, y]
        t = (self.n + np.arange(len(y))) / RATE
        self.n += len(y)
        D = len(self.tail)
        late = lambda ms: h[D - int(RATE * ms / 1000):len(h) - int(RATE * ms / 1000)]
        out = y * (.86 + .14 * np.sin(2 * np.pi * 47 * t)) + .34 * late(9) - .22 * late(17) + .20 * late(29)
        self.tail = h[-D:]
        return np.tanh(out * 1.25).astype(np.float32)


# ---------------------------------------------------------------- the speaker

class Speaker:
    PREBUFFER = int(RATE * .12)

    def __init__(self, enabled=True, volume=1.0):
        self.lock = threading.Lock()
        self.volume = volume
        self.voice, self.queued = deque(), 0    # float32 chunks not yet played
        self.total_in = self.total_out = 0      # samples of voice ever queued / played: the clock for subtitles
        self.playing = self.ended = False
        self.held = False                       # voice waits (the corruption finishes before he speaks)
        self.effects = []
        self.evil = None
        self.latency = .06
        self.track = deque(maxlen=400)          # (time audible, voice level, brightness, output rms, voice samples out)
        self.running = enabled
        if enabled:
            threading.Thread(target=self._run, daemon=True, name="Speaker").start()

    # ---- input

    def say(self, pcm16):
        """Queue voice: little-endian 16-bit bytes at 24 kHz."""
        x = np.frombuffer(pcm16[:len(pcm16) // 2 * 2], "<i2").astype(np.float32) / 32768
        with self.lock:
            if self.evil:
                x = self.evil(x)
            if len(x):
                self.voice.append(x)
                self.queued += len(x)
                self.total_in += len(x)
                self.ended = False

    def end_of_speech(self):
        self.ended = True

    def flush(self):
        """Shut up, now."""
        with self.lock:
            self.voice.clear()
            self.total_out += self.queued
            self.queued = 0
            self.playing = False

    def set_evil(self, on):
        with self.lock:
            self.evil = EvilVoice() if on else None

    def play(self, name, gain=1.0):
        x = sfx(name)
        with self.lock:
            self.effects.append([x, 0, gain])

    # ---- what is audible

    @property
    def speaking(self):
        """True until the last voice sample has actually left the speaker."""
        return self.queued > 0 or self.level_at(time.monotonic() - .03)[2]

    def level_at(self, t):
        """(mouth level 0..1, brightness 0..1, voice audible?, output rms, voice samples heard) at monotonic time t."""
        best = None
        for row in reversed(self.track):
            if row[0] <= t:
                best = row
                break
        if best is None or t - best[0] > .12:
            return 0.0, .5, False, 0.0, self.total_out
        return best[1], best[2], best[5], best[3], best[4]

    def loudest(self, since, until):
        """Loudest output rms between two moments: the most echo the microphone could be hearing."""
        return max((r[3] for r in list(self.track) if since <= r[0] <= until), default=0.0)

    # ---- output

    def pull(self, n):
        """Next n samples. Runs on the audio thread."""
        out = np.zeros(n, np.float32)
        with self.lock:
            if self.held or (not self.playing and self.queued < self.PREBUFFER and not (self.ended and self.queued)):
                ready = False
            else:
                ready = self.playing = self.queued > 0
            i = 0
            while ready and i < n and self.voice:
                c = self.voice[0]
                k = min(n - i, len(c))
                out[i:i + k] = c[:k]
                i += k
                if k == len(c):
                    self.voice.popleft()
                else:
                    self.voice[0] = c[k:]
            self.queued -= i
            self.total_out += i
            voiced = i > 0
            level = float(np.sqrt(np.mean(out * out)))
            diff = float(np.sqrt(np.mean(np.diff(out) ** 2)))
            bright = min(1.0, diff / (level + 1e-5) * 1.6) if level > .004 else .5
            for e in self.effects:
                k = min(n, len(e[0]) - e[1])
                out[:k] += e[0][e[1]:e[1] + k] * e[2]
                e[1] += k
            self.effects = [e for e in self.effects if e[1] < len(e[0])]
            heard = self.total_out
        out = np.clip(out * self.volume, -1, 1)
        self.track.append((time.monotonic() + self.latency, min(1.0, (level * 5.2) ** .75), bright,
                           float(np.sqrt(np.mean(out * out))), heard, voiced))
        return out

    def _run(self):
        for backend in (self._pipe, self._portaudio):
            try:
                if backend():
                    return
            except Exception as e:
                print(f"[Speaker] {backend.__name__[1:]}: {e}")
        print("[Speaker] No audio output. Neurolis will be silent.")
        while self.running:                         # keep time so lips and subtitles still work
            self.pull(BLOCK)
            time.sleep(BLOCK / RATE)

    def _pipe(self):
        """Raspberry Pi: stream raw audio into PipeWire/PulseAudio so it follows whatever output is selected."""
        if not sys.platform.startswith("linux"):
            return False
        cmd = None
        if shutil.which("pw-cat") and "--raw" in subprocess.run(["pw-cat", "--help"], capture_output=True, text=True).stdout:
            cmd = ["pw-cat", "-p", "--raw", "--rate", str(RATE), "--channels", "1", "--format", "s16", "--latency", "40ms", "-"]
        elif shutil.which("pacat"):
            cmd = ["pacat", "--playback", "--raw", f"--rate={RATE}", "--channels=1", "--format=s16le", "--latency-msec=60"]
        if not cmd:
            return False
        self.latency = .09
        fails = 0
        while self.running and fails < 3:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0)
            began = due = time.monotonic()
            try:
                while self.running:
                    p.stdin.write((self.pull(BLOCK) * 32767).astype("<i2").tobytes())
                    due += BLOCK / RATE             # stay ~60 ms ahead rather than filling the pipe
                    time.sleep(max(0, due - time.monotonic() - .06))
            except OSError:
                pass
            finally:
                p.kill()
                p.wait()
            fails = fails + 1 if time.monotonic() - began < 5 else 0
        return not self.running

    def _portaudio(self):
        import sounddevice as sd
        try:
            sd.check_output_settings(samplerate=RATE, channels=1)
            rate = RATE
        except Exception:
            rate = int(sd.query_devices(kind="output")["default_samplerate"])
        carry = [np.zeros(1, np.float32), 0.0]

        def fill(out, frames, _time, _status):
            if rate == RATE:
                out[:, 0] = self.pull(frames)
                return
            step = RATE / rate
            need = max(0, int(math.ceil(carry[1] + frames * step)) + 1 - len(carry[0]))
            buf = np.r_[carry[0], self.pull(need)] if need else carry[0]
            at = carry[1] + np.arange(frames) * step
            out[:, 0] = np.interp(at, np.arange(len(buf)), buf)
            nxt = carry[1] + frames * step
            carry[0], carry[1] = buf[int(nxt):], nxt - int(nxt)

        with sd.OutputStream(samplerate=rate, channels=1, dtype="float32", blocksize=int(rate * .02), latency="low", callback=fill) as st:
            self.latency = float(st.latency) + .02
            while self.running:
                time.sleep(.2)
        return True

    def close(self):
        self.running = False
