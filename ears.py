"""Deciding when somebody is talking to Neurolis, in a hall where everybody is talking.

A visitor's turn opens only when the evidence agrees: the Silero network hears speech, it is clearly louder than the
rolling crowd level (Endpointer), and in a loud room somebody is standing in front of the camera. If the room is hopeless
he only listens to a raised palm. While he is speaking, only a voice clearly louder than his own echo gets through.
"""

import queue
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

from audio_frontend import ChannelMixer, Endpointer, Resampler, audio_rms, bandpass_frame, find_input_device, load_mic_config

FRAME = 480                     # 30 ms at 16 kHz


class Silero:
    """Neural speech detector. Drop-in for webrtcvad's is_speech(), fed with raw (not denoised) audio."""
    raw = True

    def __init__(self, path=Path(__file__).with_name("assets") / "vad" / "silero_vad.onnx", threshold=.5):
        import onnxruntime as ort
        o = ort.SessionOptions()
        o.intra_op_num_threads = o.inter_op_num_threads = 1
        self.net = ort.InferenceSession(str(path), o, providers=["CPUExecutionProvider"])
        self.threshold, self.prob = threshold, 0.0
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), np.float32)
        self.context = np.zeros(64, np.float32)
        self.buf = np.zeros(0, np.float32)

    def is_speech(self, frame, rate=16000):
        # The model takes exactly 512 new samples behind 64 old ones; our frames are 480, so re-block.
        self.buf = np.r_[self.buf, np.frombuffer(frame, "<i2").astype(np.float32) / 32768]
        while len(self.buf) >= 512:
            x, self.buf = self.buf[:512], self.buf[512:]
            p, self.state = self.net.run(None, {"input": np.r_[self.context, x][None], "state": self.state, "sr": np.array(16000, np.int64)})
            self.context, self.prob = x[-64:], float(p[0, 0])
        return self.prob >= self.threshold


class Mic:
    """16 kHz mono int16 frames of 480 samples from whatever microphone there is, into a queue. Reopens itself."""

    def __init__(self, cfg):
        self.cfg, self.frames, self.running = cfg, queue.Queue(maxsize=200), True
        self.last = 0.0
        threading.Thread(target=self._run, daemon=True, name="Mic").start()

    def _put(self, x):
        self.last = time.monotonic()
        try:
            self.frames.put_nowait((self.last, x))
        except queue.Full:                          # we fell seconds behind: old audio is worthless
            self.frames.queue.clear()

    def _run(self):
        told = False
        while self.running:
            try:
                (self._pipewire if sys.platform.startswith("linux") and shutil.which("pw-record") else self._portaudio)()
            except Exception as e:
                if not told:
                    print(f"[Mic] {e}. Retrying every 3 s.")
                    told = True
            if self.running:
                time.sleep(3)

    def _pipewire(self):
        cmd = ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "--latency", "480/16000"]
        if target := str(self.cfg.get("pw_target") or "").strip():
            cmd += ["--target", target]
        p = subprocess.Popen(cmd + ["-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        try:
            while self.running and len(raw := p.stdout.read(FRAME * 2)) == FRAME * 2:
                self._put(np.frombuffer(raw, "<i2"))
        finally:
            p.kill()
            p.wait()
        if self.running:
            raise OSError("pw-record stopped")

    def _portaudio(self):
        import sounddevice as sd
        dev = find_input_device(self.cfg)
        info = sd.query_devices(dev, "input")
        ch = max(1, min(int(self.cfg.get("input_channels", 1)), int(info["max_input_channels"])))
        try:
            sd.check_input_settings(device=dev, samplerate=16000, channels=ch, dtype="int16")
            rate = 16000
        except Exception:
            rate = int(info["default_samplerate"])
        mixer = ChannelMixer(self.cfg.get("channel_mode", "mono"), self.cfg.get("channel_index", 0), ch)
        down, carry = Resampler(rate), [np.zeros(0, np.int16)]

        def got(data, *_):
            x = np.r_[carry[0], down.process(mixer.mix(data))]
            for i in range(0, len(x) - FRAME + 1, FRAME):
                self._put(x[i:i + FRAME].copy())
            carry[0] = x[len(x) // FRAME * FRAME:]

        with sd.InputStream(device=dev, samplerate=rate, blocksize=int(rate * .03), channels=ch, dtype="int16", callback=got):
            self.last = time.monotonic()
            while self.running and time.monotonic() - self.last < 5:
                time.sleep(.2)
        if self.running:
            raise OSError("microphone went quiet")

    def close(self):
        self.running = False


class Ears:
    """Feed it frames; it calls start(audio), audio(chunk), end(), cancel() and barge_in() on `out`."""

    CONFIRM, CONFIRM_LOUD = 7, 11   # voiced 30 ms frames before a turn is real enough to send
    PALM_MAX = 12.0

    def __init__(self, out, speaker, face=lambda: None, palm=lambda: False, cfg=None, clock=time.monotonic, vad=None):
        self.out, self.speaker, self.face, self.palm, self.clock = out, speaker, face, palm, clock
        self.cfg = dict(cfg or load_mic_config())
        self.cfg["end_silence_sec"] = min(self.cfg.get("end_silence_sec", .8), .65)     # Silero does not need .8 s to be sure
        self.vad = vad or Silero()
        self.ep = Endpointer(self.cfg)
        self.ep.vad, self.ep.clock = self.vad, clock
        self.ep.begin_turn(0)
        self.enabled = False
        self.sent = False               # the current recording has been announced to the brain
        self.palm_since = None          # push-to-talk by raised hand
        self.recent = deque(maxlen=17)  # last half second, so the first word is never clipped
        self.echo = deque(maxlen=200)   # microphone level / speaker level while he talks
        self.barge = deque(maxlen=10)
        self.quiet_from = 0.0
        self.was_speaking = False
        self.level = 0.0

    # ---- judgement

    @property
    def loud(self):
        return self.ep.is_loud

    @property
    def extreme(self):
        """The crowd is nearly as loud at the microphone as a visitor would be."""
        ref = self.ep.speech_ref or 550.0
        return self.ep.is_loud and self.ep.live_floor_raw > .42 * ref

    @property
    def wants_palm(self):
        return self.extreme and not self.sent

    def _someone_there(self):
        """True / False, or None when there is no working camera to ask."""
        return self.face()

    def _convincing(self):
        """Enough voice, near enough, to bother the brain with. Without a camera the voice alone has to prove itself."""
        ep, blind = self.ep, self._someone_there() is None
        if ep.voiced_count < (self.CONFIRM_LOUD if ep.recording_loud or blind else self.CONFIRM):
            return False
        near = (.8 if ep.is_loud else .4) * ep.speech_ref
        return not blind or float(np.percentile(ep.voiced_rms_raw or [0], 90)) >= near

    def set_enabled(self, on):
        if on == self.enabled:
            return
        if not on:
            self._drop()
        self.enabled = on
        self.quiet_from = self.clock() + .25

    def _drop(self):
        if self.sent:
            self.out.cancel()
        self.sent, self.palm_since = False, None
        self.ep.begin_turn(0)

    # ---- one frame

    def feed(self, frame, t=None):
        t = self.clock() if t is None else t
        # His chirps and hums come back through the microphone just like his voice does.
        speaking = self.speaker.speaking or self.speaker.loudest(t - .35, t + .1) > .004
        if self.sent:
            self.was_speaking = False
        elif speaking:
            self.was_speaking = True
        elif self.was_speaking:                     # let the room's echo of him die before trusting the microphone
            self.was_speaking = False
            self.quiet_from = t + .35
            self.ep.begin_turn(0)
            self.barge.clear()
        self.recent.append(frame)

        if speaking and not self.sent:
            self._while_talking(frame, t)
            return
        if not self.enabled or t < self.quiet_from:
            self.level = 0.0
            self.ep.feed(frame, monitor_only=True, freeze_noise=t < self.quiet_from)
            return

        palm = self.ep.is_loud and self.palm()
        if self.palm_since is not None or (palm and not self.sent):
            self._palm_talk(frame, t, palm)
            return

        # In a loud room nobody in front of the camera means it is the crowd, however speech-like it sounds.
        allowed = self.ep.state == Endpointer.STATE_RECORDING or not self.ep.is_loud or (self._someone_there() is not False and not self.extreme)
        event = self.ep.feed(frame, monitor_only=not allowed)
        self.level = min(1.0, self.ep.live_rms / max(200.0, .8 * (self.ep.speech_ref or 550))) if self.ep.live_vad else 0.0
        if event == "ABORT":
            self._drop()
        elif event == "END":
            _, info = self.ep.result()
            if self.sent:
                self.out.end() if info.get("accepted") else self.out.cancel()
            self.sent = False
            self.ep.begin_turn(0)
        elif self.ep.state == Endpointer.STATE_RECORDING:
            if self.sent:
                self.out.audio(frame)
            elif self._convincing():
                self.sent = True
                self.out.start(np.concatenate(self.ep.frames))

    def _palm_talk(self, frame, t, palm):
        self.ep.feed(frame, monitor_only=True, freeze_noise=True)
        if self.palm_since is None:
            self.palm_since, self.palm_seen, self.sent, self.palm_voiced = t, t, True, 0
            self.out.start(np.concatenate(self.recent))
            return
        self.palm_seen = t if palm else self.palm_seen
        self.palm_voiced += self.ep.live_vad
        self.level = .6 if self.ep.live_vad else .1
        self.out.audio(frame)
        if t - self.palm_seen > .45 or t - self.palm_since > self.PALM_MAX:
            self.palm_since, self.sent = None, False
            self.out.end() if self.palm_voiced >= 8 else self.out.cancel()
            self.ep.begin_turn(0)

    def _while_talking(self, frame, t):
        """He is speaking. Learn how loud he sounds to himself; let a clearly louder voice cut in."""
        self.ep.feed(frame, monitor_only=True, freeze_noise=True)
        band = audio_rms(bandpass_frame(frame, 16000, 85.0, 4500.0))
        out = self.speaker.loudest(t - .28, t + .02) * 32768
        speech = self.vad.prob >= .6
        self.level = 0.0
        if out > 250:
            self.echo.append(band / out)
        if not self.enabled or len(self.echo) < 50 or self.extreme or self._someone_there() is False:
            return                                  # not sure what his own echo sounds like yet: fist only
        expect = float(np.percentile(self.echo, 75)) * out
        near = band > 2.0 * expect + 2.0 * self.ep.live_floor_raw and band > .35 * (self.ep.speech_ref or 550)
        self.barge.append(speech and near)
        if sum(self.barge) >= 8:                    # 240 ms of the last 300
            self.barge.clear()
            self.was_speaking = False
            self.out.barge_in()
            self.ep.begin_turn(0)
            self.ep.adopt(list(self.recent))
            self.sent = True
            self.out.start(np.concatenate(self.recent))

    def run(self, mic):
        """Consume a Mic forever."""
        while mic.running:
            try:
                t, frame = mic.frames.get(timeout=.5)
            except queue.Empty:
                if self.sent and time.monotonic() - mic.last > 1.5:
                    self._drop()                    # microphone died mid-sentence
                continue
            try:
                self.feed(frame, t)
            except Exception as e:
                print(f"[Ears] {type(e).__name__}: {e}")
