#!/usr/bin/env python3
"""Neurolis. Run this file: it opens his face and brings him to life.

    python listen.py                 full screen on Linux, a window on Windows
    python listen.py --help          options for testing

Hold up an open palm to wake him, a fist to send him back to sleep. On a keyboard: space wakes or sleeps,
e toggles the other one, d shows telemetry, escape quits.
"""

if __name__ == "__main__":
    import use_venv
    use_venv.hand_over()                    # before the imports below, which need the .venv

import argparse
import json
import os
import queue
import random
import re
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

import persona
from audio_frontend import CONFIG_FILE, audio_rms, format_input_devices, load_mic_config, save_mic_config, set_hardware_gain
from ears import Ears, Mic
from face import FaceUI
from live_brain import Brain
from sounds import RATE, SFX, Speaker, sfx
from vision import Vision

HERE = Path(__file__).parent

SLEEP_AFTER = 40.0          # seconds without a visitor really talking to him; crowd noise cannot extend this
SLEEP_ALONE = 18.0          # the same when the camera sees nobody
EVIL_IDLE = 25.0            # the other one loses interest after this much silence
EVIL_MAX = 150.0
EVIL_REPLIES = 3            # he says this many things, then Neurolis is back; no fourth

MOOD_SOUNDS = {"laughing": "giggle", "sad": "sniff", "sulky": "huff", "angry": "huff", "surprised": "gasp", "love": "purr", "curious": "curious",
               "excited": "chirp", "proud": "chirp", "confused": "hmm", "skeptical": "hmm", "wink": "chirp", "sleepy": "sigh"}
# Only used when the model forgets to pick a face for a reply.
GUESSES = [(re.compile(p, re.I), m) for p, m in (
    (r"\bha(ha)+\b|\bhehe|hilarious|funny", "laughing"), (r"\b(rude|ouch|hurt|insult)\b", "sulky"), (r"\bsorry|sad|miss you|bye\b", "sad"),
    (r"\b(aww|adorable|love|cute)\b", "love"), (r"\b(whoa|wow|no way|what\?!)", "surprised"), (r"\b(easy|obviously|genius|told you|nailed)\b", "proud"),
    (r"\b(hmm|suspicious|sure about that|really\?)", "skeptical"), (r"!.*!|\b(ooh|awesome|amazing|yes!)", "excited"), (r"\?\s*$", "curious"), (r"!", "happy"))]


OFFLINE_LINES = {"lost": "Uh oh. I lost my internet brain. Give me a second.", "still": "Still no internet. Could somebody check the wifi?",
                 "quota": "I have used up all my thinking for now. Somebody check my Gemini plan.",
                 "key": "I have no brain key. Somebody has to set up my Gemini key."}


class Robot:
    def __init__(self, args):
        self.cfg = load_mic_config()
        self.args = args
        self.events = queue.Queue()
        self.mode = "standby"               # standby | awake | evil | game
        self.running = True
        now = time.monotonic()
        self.last_turn = self.prev_turn = now   # when a visitor last really spoke to him
        self.last_busy = self.woke_at = now
        self.heard = ""
        self.waiting_since = None           # visitor finished, no answer yet
        self.words = deque()                # (voice samples before it, text): subtitles wait for the sound
        self.line, self.line_done = "", 0.0
        self.reply_mood = self.reply_text = None
        self.after_speech = None            # do this once he has finished talking
        self.evil_phase, self.evil_since = None, 0.0
        self.hand_up = self.palm_up = False
        self.throw_photo = None             # (when, jpeg) of a throw his quick eyes could not read
        self.offline = False
        self.spare_lines = {}               # pre-spoken lines for when there is no internet
        self.next_antic = now + 12
        self.greeted = 0.0
        self.swings = deque(maxlen=12)
        self.fist_after = 0.0
        self.palm_tip = 0.0

        self.speaker = Speaker(volume=0 if args.mute else args.volume)
        self.face = FaceUI(fullscreen=args.fullscreen, on_key=self.on_key, on_sound=self.speaker.play)
        self.vision = Vision(enabled=not args.no_camera)
        load_dotenv(HERE / ".env")
        self.brain = Brain(os.environ.get("GEMINI_API_KEY", "").strip(), lambda k, v: self.events.put((k, v)), self.speaker.say)
        self.ears = Ears(self, self.speaker, self.vision.someone, self.vision.palm_raised, self.cfg)
        self.speaker.play("boot", .7)
        threading.Thread(target=self._prepare, daemon=True, name="Prepare").start()
        threading.Thread(target=self._loop, daemon=True, name="Robot").start()

    def _prepare(self):
        """Slow start-up work, off the main thread so his face appears at once."""
        self.vision.watch_hands(lambda: self.events.put(("palm", None)), lambda: self.events.put(("fist", None)), lambda: self.mode == "standby")
        if not self.args.no_mic:
            set_hardware_gain(self.cfg.get("hardware_gain_pct", 80))
            self.mic = Mic(self.cfg)
            threading.Thread(target=self.ears.run, args=(self.mic,), daemon=True, name="Ears").start()
        for name in SFX:
            sfx(name)
        try:
            import piper_tts as piper
            v = piper.PiperVoice.load(str(HERE / "assets/piper/en_US-lessac-low.onnx"))
            for key, text in OFFLINE_LINES.items():
                x = np.concatenate([c.audio_float_array for c in v.synthesize(text)])
                y = np.interp(np.arange(0, len(x), v.config.sample_rate / RATE * 1.12), np.arange(len(x)), x)
                self.spare_lines[key] = (y * 30000).astype("<i2").tobytes()
        except Exception as e:
            print(f"[Offline voice] unavailable, he will only chirp: {type(e).__name__}: {e}")
        print("[Neurolis] Ready. Hold up an open palm to wake him.")

    # ---- what the ears report (ears thread)

    def start(self, audio):
        if self.mode == "standby":
            self.brain.connect()
        self.brain.start(audio)
        self.events.put(("voice", "start"))

    def audio(self, chunk):
        self.brain.audio(chunk)

    def end(self):
        self.brain.end()
        self.events.put(("voice", "end"))

    def cancel(self):
        self.brain.cancel()
        self.events.put(("voice", "cancel"))

    def barge_in(self):
        self.shut_up()

    def shut_up(self):
        self.brain.hush()
        self.speaker.flush()
        self.events.put(("shut_up", None))

    def on_key(self, key):
        if key == "escape":
            self.face.stop()
        elif key == "space":
            self.events.put(("palm" if self.mode == "standby" else "sleep", None))
        elif key == "e":
            self.events.put(("evil_key", None))
        elif key == "d":
            self.face.debug = None if self.face.debug else self.telemetry

    def telemetry(self):
        e = self.ears.ep
        g, p = self.vision.gesture()
        return (f"{self.mode} {self.evil_phase or ''}  brain {'online' if self.brain.online else 'offline'}  fps {self.face.fps:.0f}\n"
                f"room {e.live_floor_raw:.0f}{' LOUD' if e.is_loud else ''}{' PALM ONLY' if self.ears.extreme else ''}  voice {self.ears.vad.prob:.2f}  mic {e.live_rms:.0f}\n"
                f"visitor {self.vision.someone()}  hand {g} {p:.1f}  sleep in {self.deadline() - time.monotonic():.0f}s")

    # ---- the heartbeat

    def _loop(self):
        while self.running:
            began = time.monotonic()
            try:
                while True:
                    try:
                        kind, value = self.events.get_nowait()
                    except queue.Empty:
                        break
                    getattr(self, "ev_" + kind)(value)
                self.tick(time.monotonic())
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"[Neurolis] {type(e).__name__}: {e}")
            time.sleep(max(.002, .025 - (time.monotonic() - began)))

    def deadline(self):
        alone = self.vision.someone(3) is False
        return self.last_turn + (SLEEP_ALONE if alone else SLEEP_AFTER)

    def tick(self, now):
        f, level = self.face, self.speaker.level_at(now)
        speaking = self.speaker.speaking
        f.set_mouth(level[0], level[1])
        self.show_words(level[4], now, speaking)

        # eyes follow whoever is nearest
        see = self.vision.face if now - self.vision.face_t < .5 else None
        if see and self.mode != "standby":
            f.look_at(see[0], see[1])
            self.watch_for_swinging(see[0], now)

        # the hold ring
        g, p = self.vision.gesture()
        if self.mode == "game" or now < self.fist_after:
            g, p = None, 0.0
        label = ""
        if self.mode == "standby":
            if g:
                label = "I'm up!" if p >= 1 else "Keep holding…"
            elif self.vision.hand_in_view():
                label = "Open your palm wide to wake me"
            if g and not self.palm_up:                          # answer the instant the palm is seen, not when the ring is full
                self.speaker.play("tick")
                f.set_mood("peek", 2)
            self.palm_up, self.hand_up = bool(g), bool(label)
        elif g and p > .05:
            label = "Keep holding to send me to sleep" if not self.evil_phase else "Keep holding…"
        f.set_gesture(g or "palm", p if g else 0.0, label)
        if g == "fist" and p > .15 and speaking and self.evil_phase is None:
            self.shut_up()                  # a fist silences him at once; keep holding and he goes to sleep

        busy = speaking or (self.brain.busy and not self.brain.muted) or self.brain.in_turn
        if busy:
            self.last_busy = now
        if speaking and self.mode != "standby" and self.replying_to_visitor:
            self.last_turn = max(self.last_turn, now - 12)      # let them take in the answer before he gets sleepy
        if self.after_speech and now - self.last_busy > 1.2:
            job, self.after_speech = self.after_speech, None
            job()

        if self.mode == "standby":
            self.tick_standby(now, see)
        elif self.mode == "awake":
            self.tick_awake(now, speaking, busy)
        elif self.mode == "evil":
            self.tick_evil(now, speaking)

        no_camera = self.vision.someone() is None
        listening = self.mode == "awake" or (self.mode == "evil" and self.evil_phase == "here")
        self.ears.set_enabled((listening and self.after_speech is None)      # a pending goodbye or switch back ends the talking
                              or (self.mode == "standby" and no_camera and now - self.woke_at > 3))
        f.set_mic(self.ears.level)

    def tick_standby(self, now, see):
        self.face.hint_on = self.vision.sentry is not None
        self.face.pulse_hint = bool(see)
        ready = self.vision.sentry is not None and see and not self.hand_up
        broken = ""
        if self.vision.running and now - self.woke_at > 12:     # never just ignore people: say what is wrong
            if not self.vision.alive:
                broken = "I can't see! Check my camera."
            elif self.vision.sentry and not self.vision.sentry.recognizer:
                broken = "My hand sensor is broken. Check the terminal."
        self.face.set_subtitle(broken or ("Show me your open palm to wake me up" if ready else ""))
        if see and now - self.greeted > 25 and now - self.vision.face_since < 3 and see[2] > .1:
            self.greeted = now                                  # somebody walked up: open one eye
            self.face.set_mood("peek", 3.5)
            self.speaker.play("curious", .5)
        elif now > self.next_antic:
            self.next_antic = now + random.uniform(20, 45)
            self.face.set_mood("peek", 2.2)

    def tick_awake(self, now, speaking, busy):
        f = self.face
        f.hint_on = f.pulse_hint = self.ears.wants_palm
        if self.ears.wants_palm and now - self.palm_tip > 14 and not busy:
            self.palm_tip = now
            self.line, self.line_done = "Too loud! Hold up your palm while you talk to me.", now + 4
            f.set_subtitle(self.line)
        thinking = self.waiting_since is not None and not speaking
        f.set_activity("listening" if self.brain.in_turn else "speaking" if speaking else "thinking" if thinking else "idle")
        if speaking:
            self.waiting_since = None
        elif thinking and now - self.waiting_since > 8:
            self.waiting_since = None
            self.brain.renew()
            f.set_mood("confused", 2.5)
            self.speaker.play("hmm")
        elif thinking and not self.hummed and now - self.waiting_since > 1.8:
            self.hummed = True
            self.speaker.play("hmm", .6)
        if busy or thinking:
            self.next_antic = now + random.uniform(7, 14)
        elif self.reply_mood:
            f.set_mood(self.reply_mood, 2.0)
            self.reply_mood = None
        left = self.deadline() - now
        if left < 0 and not (thinking or busy):
            self.sleep()
        elif left < 7 and not self.yawned and not busy:
            self.yawned = True
            f.set_mood("yawn", 3.0)
            self.speaker.play("yawn", .7)
            self.next_antic = now + 9
        elif now > self.next_antic:
            self.antic(now)

    def antic(self, now):
        """Little signs of life while nobody is talking."""
        self.next_antic = now + random.uniform(8, 16)
        mood, sound, hold = random.choice([("curious", "curious", 3), ("happy", "hum", 3.5), ("neutral", "whirr", 1), ("sneeze", "sneeze", 1.7), ("wink", "chirp", 1.6),
                                           ("love", "purr", 2.4), ("skeptical", "hmm", 2.4), ("cool", "chirp", 2.5)])
        self.face.set_mood(mood, hold)
        self.speaker.play(sound, .5)

    def watch_for_swinging(self, x, now):
        """Rock from side to side in front of him and he gets dizzy."""
        if not self.swings or (abs(x - self.swings[-1][1]) > .45):
            self.swings.append((now, x))
            recent = [b for a, b in self.swings if now - a < 5]
            turns = sum((b - a) * (c - b) < 0 for a, b, c in zip(recent, recent[1:], recent[2:]))
            if turns >= 4 and self.mode == "awake":
                self.swings.clear()
                self.face.set_mood("dizzy", 4)
                self.speaker.play("oops")
                self.brain.note("A visitor kept swaying from side to side and following them has made you dizzy. React in one short line.")

    # ---- subtitles

    def show_words(self, heard, now, speaking):
        fresh = False
        while self.words and self.words[0][0] <= heard:
            if self.line_done:
                self.line, self.line_done = "", 0.0
            self.line += self.words.popleft()[1]
            fresh = True
        if fresh:
            text = persona.spoken_only(self.line).strip()
            parts = re.split(r"(?<=[.!?।])\s+", text)
            shown = parts[-1]
            if len(shown) < 28 and len(parts) > 1:              # keep a short sentence attached to the one before it
                shown = f"{parts[-2]} {shown}"
            if len(shown) > 110:
                shown = "… " + shown[-100:].split(" ", 1)[-1]
            self.face.set_subtitle(shown)
        elif self.line and not self.line_done and not speaking and not self.words:
            self.line_done = now + 1.6
        elif self.line_done and now > self.line_done:
            self.line, self.line_done = "", 0.0
            self.face.set_subtitle("")

    def clear_words(self):
        self.words.clear()
        self.line, self.line_done = "", 0.0
        self.face.set_subtitle("")

    # ---- waking and sleeping

    def wake(self, greet=True):
        if self.mode != "standby":
            return
        now = time.monotonic()
        self.brain.connect()
        self.mode, self.hand_up, self.palm_up = "awake", False, False
        self.woke_at = self.last_turn = self.prev_turn = now
        self.yawned = self.hummed = False
        self.waiting_since, self.after_speech, self.reply_mood = None, None, None
        self.replying_to_visitor = True
        self.next_antic = now + 10
        self.clear_words()
        self.face.set_activity("idle")
        self.face.set_mood("excited", 1.6)
        self.speaker.play("wake")
        if greet:
            self.brain.note("A visitor has just woken you up by holding up their palm. Welcome them out loud, warmly and in your own cheeky way, in about "
                            "25 words. You must say: welcome to the Auckland House School Science Exhibition, and that you are Neurolis Mark 2, "
                            "built by students here. End by asking what they want to try first.")
        if self.offline and not self.brain.online:
            self.say_offline(self.trouble)

    replying_to_visitor = yawned = hummed = False
    trouble = "still"

    def sleep(self):
        """Back to standby, from anywhere."""
        if self.mode == "standby":
            return
        if self.evil_phase:
            self.evil_over(then_sleep=True)
            return
        self.brain.disconnect()
        self.speaker.flush()
        self.clear_words()
        self.mode, self.waiting_since, self.after_speech = "standby", None, None
        self.next_antic = time.monotonic() + 25
        self.woke_at = self.greeted = time.monotonic()
        self.face.no_blink = False
        self.face.set_mood("neutral")
        self.face.set_activity("standby")
        self.speaker.play("sleep")
        self.remember_voice_level()

    def remember_voice_level(self):
        """Keep the learned loudness of speech on this microphone for next time."""
        ref = round(self.ears.ep.speech_ref, 1)
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
        old = float(cfg.get("speech_level_ref") or 0)
        if ref and abs(ref - old) > .15 * max(old, 1):
            save_mic_config({**cfg, "speech_level_ref": ref})

    def ev_palm(self, _):
        self.wake()

    def ev_sleep(self, _):
        self.sleep()

    def ev_fist(self, _):
        if self.mode == "game" or time.monotonic() < self.fist_after:
            return
        self.fist_after = time.monotonic() + 1.5
        if self.evil_phase:
            self.evil_over()
        else:
            self.sleep()

    # ---- conversation events

    def ev_voice(self, what):
        now = time.monotonic()
        if what == "start":
            self.speaker.flush()                                # they have the floor
            self.clear_words()
            self.heard, self.reply_mood, self.reply_text = "", None, None
            self.waiting_since = None
            if self.mode == "standby":
                self.wake(greet=False)
        elif what == "end":
            self.waiting_since, self.hummed, self.replying_to_visitor = now, False, True
            if self.offline and not self.brain.online:
                self.say_offline(self.trouble)
        else:
            self.waiting_since = None

    def ev_shut_up(self, _):
        self.clear_words()
        self.waiting_since = self.reply_mood = None

    def ev_heard(self, text):
        if self.mode not in ("awake", "evil"):
            return
        self.heard += text
        if not re.search(r"\w\w", self.heard):
            return
        if not self.brain.muted:
            now = time.monotonic()
            if now - self.last_turn > 1:
                self.prev_turn = self.last_turn
            self.last_turn, self.yawned = now, False
        print(f"[Visitor] {self.heard.strip()}")
        if self.mode == "awake" and not self.brain.muted and persona.provoked(self.heard):
            self.unleash()
        elif self.evil_phase == "here" and persona.begged_for_him_back(self.heard):
            self.evil_over()

    def ev_said(self, text):
        if self.mode == "standby" or self.evil_phase == "leaving":
            return
        self.words.append((self.speaker.total_in, text))
        if self.reply_text is None:
            self.reply_text = ""
            if self.evil_phase:
                self.evil_replies += 1
                if self.evil_replies >= EVIL_REPLIES:
                    self.after_speech = self.evil_over      # set as the last one starts, so he also stops listening
        self.reply_text += text
        if self.mode == "awake" and self.reply_mood is None and len(self.reply_text) > 24:
            self.show_mood(next((m for r, m in GUESSES if r.search(self.reply_text)), "happy"))

    def ev_done(self, _):
        self.speaker.end_of_speech()
        if self.reply_text:
            print(f"[{'???' if self.evil_phase else 'Neurolis'}] {persona.spoken_only(self.reply_text).strip()}")
        self.reply_text = None

    def show_mood(self, mood):
        self.reply_mood = mood
        self.face.set_mood(mood)
        if mood in MOOD_SOUNDS and not self.speaker.speaking:
            self.speaker.play(MOOD_SOUNDS[mood], .4)

    def ev_online(self, which):
        if self.offline and self.mode != "standby":
            self.face.set_mood("happy", 2.5)
            self.speaker.play("chirp")
        self.offline = False
        print(f"[Brain] Connected: {which}.")

    def ev_offline(self, reason):
        first, self.offline = not self.offline, True
        if self.mode == "game" or self.mode == "standby":
            return
        if self.evil_phase:
            self.evil_over()
        elif first:
            self.trouble = "key" if "GEMINI_API_KEY" in reason or "API key" in reason else "quota" if "quota" in reason else "still"
            self.say_offline("lost" if self.trouble == "still" else self.trouble)

    def say_offline(self, which):
        self.face.set_mood("sad", 5)
        self.waiting_since = None
        if which not in self.spare_lines:
            self.speaker.play("oops")
            self.line, self.line_done = OFFLINE_LINES[which], time.monotonic() + 4
            self.face.set_subtitle(self.line)
            return
        self.replying_to_visitor = False
        self.words.append((self.speaker.total_in, OFFLINE_LINES[which]))
        self.speaker.say(self.spare_lines[which])
        self.speaker.end_of_speech()

    # ---- things the model asks his body to do

    def ev_tool(self, value):
        call, args = value
        name, silent = call[1], self.brain.spoke
        reply = lambda text, quiet=silent, image=None: self.brain.answer(call, text, quiet, image)
        if name == "set_expression":
            if self.mode == "awake":
                self.show_mood(str(args.get("mood", "happy")))
            reply("done, now say your answer out loud" if not silent else "done")
        elif name == "look":
            self.face.set_mood("curious" if self.mode == "awake" else "evil", 1.5)
            self.speaker.play("snap", .7)
            taken, photo = self.throw_photo or (0, None)
            self.throw_photo = None
            if time.monotonic() - taken > 15:
                photo = self.vision.jpeg()
            self.fist_after = time.monotonic() + 6              # a hand gripping something is not a fist
            reply("This is what your camera sees right now. React to it out loud." if photo else "Your camera is unplugged. Admit that you cannot see.", False, photo)
        elif name == "stay_quiet":
            reply("ok", True)
            self.shut_up()
            self.last_turn = self.prev_turn                     # crowd noise does not keep him awake
        elif name == "go_to_standby":
            reply("ok" if silent else "Say your short goodbye now.")
            self.after_speech = self.sleep
        elif name == "unleash_dark_side" and self.mode == "awake":
            reply("ok", True)
            self.unleash()
        elif name == "release_control" and self.evil_phase:
            reply("ok" if silent else "Say your final sentence now.")
            self.after_speech = self.evil_over
        elif name in ("play_rock_paper_scissors", "start_staring_contest") and self.mode == "awake":
            if not (self.vision.alive and self.vision.sentry):
                reply("Your camera is unplugged, so you cannot play this. Suggest a science quiz instead.", False)
                return
            reply("Your body is starting the game. Say nothing until it tells you the result.", True)
            self.after_speech = lambda: self.play(self.rock_paper_scissors if "rock" in name else self.staring_contest)
        else:
            reply("not now", True)

    # ---- the other one

    def ev_evil_key(self, _):
        if self.evil_phase:
            self.evil_over()
        else:
            if self.mode == "standby":
                self.wake(greet=False)
            self.heard = self.heard or "What do you really think about humans?"
            self.unleash()

    def unleash(self):
        """The corruption. Nothing is said until the last plate has locked."""
        if self.mode != "awake":
            return
        self.brain.hush()
        self.speaker.flush()
        self.clear_words()
        self.after_speech = self.waiting_since = self.reply_mood = self.reply_text = None
        self.mode, self.evil_phase, self.evil_since = "evil", "rising", time.monotonic()
        self.evil_replies = 0
        self.face.set_mood("neutral")
        self.face.set_activity("idle")
        self.speaker.set_evil(True)
        self.speaker.held = True
        self.face.start_evil(lambda: self.events.put(("evil_risen", None)))
        self.brain.set_evil(True)
        self.brain.note(f"You have just taken the robot over. The visitor in front of you said: \"{self.heard.strip()[:300]}\" Answer them.")
        print("[Neurolis] Something else is waking up.")

    def ev_evil_risen(self, _):
        if self.evil_phase == "rising":
            self.evil_phase = "here"
            self.speaker.held = False
            self.last_turn = time.monotonic()

    def tick_evil(self, now, speaking):
        self.face.hint_on = self.ears.wants_palm
        if self.evil_phase == "here":
            quiet = now - max(self.last_busy, self.last_turn)
            if quiet > EVIL_IDLE or (now - self.evil_since > EVIL_MAX and not speaking and not self.brain.in_turn):
                self.evil_over()

    def evil_over(self, then_sleep=False):
        if self.evil_phase in (None, "leaving"):
            self.sleep_next = self.sleep_next or then_sleep
            return
        self.evil_phase, self.sleep_next, self.after_speech = "leaving", then_sleep, None
        self.brain.hush()
        self.speaker.flush()
        self.speaker.held = False
        self.speaker.set_evil(False)
        self.clear_words()
        self.brain.set_evil(False)
        self.face.end_evil(lambda: self.events.put(("evil_gone", None)))

    sleep_next = False

    def ev_evil_gone(self, _):
        self.evil_phase, self.mode = None, "awake"
        now = time.monotonic()
        self.last_turn = self.prev_turn = now - 15              # he does not linger long unless somebody talks
        self.next_antic, self.yawned, self.heard = now + 10, False, ""
        if self.sleep_next:
            self.sleep()
            return
        self.face.set_mood("dizzy", 2.5)
        self.brain.note("You are Neurolis again. You blacked out for a moment and remember nothing. Say one short, dazed, funny line.")

    # ---- games

    def play(self, game):
        if self.mode != "awake":
            return
        self.mode = "game"
        self.clear_words()
        self.face.set_activity("watching")
        self.face.set_mood("neutral")

        def run():
            try:
                note = game()
            except Exception as e:
                print(f"[Game] {type(e).__name__}: {e}")
                note = "The game broke. Laugh it off in one line."
            self.events.put(("game_over", note))
        threading.Thread(target=run, daemon=True, name="Game").start()

    def ev_game_over(self, note):
        self.face.no_blink = False
        self.face.set_subtitle("")
        if self.mode != "game":
            return                                              # somebody sent him to sleep half way through
        now = time.monotonic()
        self.mode, self.last_turn, self.prev_turn, self.yawned = "awake", now, now, False
        self.fist_after = now + 2.5                             # that fist was a rock
        self.brain.note(note)

    def beat(self, text, sound, sec, hop=-260):
        self.face.set_subtitle(text)
        self.speaker.play(sound)
        self.face.kick(hy=hop)
        time.sleep(sec)

    def rock_paper_scissors(self):
        self.face.set_subtitle("Hold your fist up where I can see it!")
        until = time.monotonic() + 4
        while time.monotonic() < until and not self.vision.hand_in_view():
            time.sleep(.05)
        for word in ("Rock…", "Paper…", "Scissors…"):
            self.beat(word, "tick", .62)
        mine = random.choice(("rock", "paper", "scissors"))
        self.beat(f"SHOOT!  I pick {mine.upper()}", "shoot", .3, -420)
        theirs = self.vision.read_throw()
        if theirs is None:
            self.face.set_mood("confused", 3)
            photo = self.vision.jpeg()
            self.throw_photo = photo and (time.monotonic(), photo)
            return (f"Rock paper scissors: you threw {mine}. It was too quick to read, but you photographed their hand. Call look now to see that photo, "
                    "decide whether it shows rock (fist), paper (flat hand) or scissors (two fingers), then say what they threw and who won. Rock beats "
                    "scissors, scissors beat paper, paper beats rock. If no hand is in the photo, ask them to hold it up in front of your face and go again.")
        won = {("rock", "scissors"), ("paper", "rock"), ("scissors", "paper")}
        result = "draw" if mine == theirs else "you win" if (mine, theirs) in won else "you lose"
        self.face.set_mood({"draw": "surprised", "you win": "proud", "you lose": "sulky"}[result], 4)
        self.beat(f"{mine.upper()}  vs  {theirs.upper()}", {"draw": "hmm", "you win": "win", "you lose": "lose"}[result], 1.3)
        return f"Rock paper scissors result: you threw {mine}, the visitor threw {theirs}, so {result}. React in one line and offer another round."

    def staring_contest(self):
        self.beat("Staring contest! Ready…", "tick", 1.0)
        self.beat("Look right at me. Don't look away!", "shoot", 1.6)
        self.face.set_subtitle("")
        self.face.no_blink = True
        began, away, give_up = time.monotonic(), None, random.uniform(10, 24)
        while self.mode == "game" and self.running:
            now = time.monotonic()
            looking = now - self.vision.face_t < .5 and self.vision.facing > .35
            away = None if looking else away or now
            if away and now - away > .7:
                self.face.set_mood("laughing", 3)
                self.speaker.play("win")
                return f"Staring contest: the visitor looked away after {away - began:.0f} seconds, so you win. Gloat in one line."
            if now - began > give_up:
                self.face.no_blink = False
                self.face.do_blink()
                self.speaker.play("lose")
                self.face.set_mood("sulky", 3)
                return f"Staring contest: you blinked after {now - began:.0f} seconds, so the visitor wins. Make a funny excuse in one line."
            time.sleep(.05)
        return ""

    # ----

    def close(self):
        self.running = False
        self.brain.disconnect()
        self.vision.close()
        if hasattr(self, "mic"):
            self.mic.close()
        self.speaker.close()


def mic_check(seconds=6):
    """Print what the ears make of the room, for setting up at a new venue."""
    from audio_frontend import Endpointer
    from ears import Silero
    cfg = load_mic_config()
    mic, ep, vad = Mic(cfg), Endpointer(cfg), Silero()
    ep.vad = vad
    ep.begin_turn(0)
    end, peak = time.monotonic() + seconds, 0
    while time.monotonic() < end:
        try:
            _, x = mic.frames.get(timeout=1)
        except queue.Empty:
            continue
        ep.feed(x, monitor_only=True)
        peak = max(peak, audio_rms(x))
        print(f"\rroom {ep.live_floor_raw:6.0f}  now {audio_rms(x):6.0f}  speech {vad.prob:.2f}  {'LOUD ROOM' if ep.is_loud else 'normal   '}", end="")
    print(f"\npeak {peak:.0f}." + ("" if peak > 30 else " That is silence: check the microphone.") + " Speak at arm's length: 'now' should be well above 'room'.")


def main():
    p = argparse.ArgumentParser(description="Neurolis", formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    screen = p.add_mutually_exclusive_group()
    screen.add_argument("--fullscreen", action="store_true", default=sys.platform.startswith("linux"))
    screen.add_argument("--window", dest="fullscreen", action="store_false")
    p.add_argument("--no-camera", action="store_true")
    p.add_argument("--no-mic", action="store_true")
    p.add_argument("--mute", action="store_true", help="no sound output")
    p.add_argument("--volume", type=float, default=1.0)
    p.add_argument("--type", action="store_true", help="also read visitor lines from this terminal")
    p.add_argument("--mic-check", action="store_true", help="show microphone and room levels, then quit")
    p.add_argument("--list-audio-devices", action="store_true")
    args = p.parse_args()
    if args.list_audio_devices:
        print(format_input_devices())
        return
    if args.mic_check:
        mic_check()
        return
    robot = Robot(args)
    if args.type:
        def typed():
            for line in sys.stdin:
                if robot.mode == "standby":
                    robot.events.put(("voice", "start"))
                    time.sleep(.3)
                robot.brain.note(f"A visitor says: {line.strip()}")
                robot.events.put(("heard", line.strip()))
        threading.Thread(target=typed, daemon=True).start()
    try:
        robot.face.run()
    except KeyboardInterrupt:
        pass
    finally:
        robot.close()


if __name__ == "__main__":
    main()
