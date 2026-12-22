"""Neurolis' face: one parametric rig that every expression, blink and gesture is a pose of.

Nothing is ever swapped. Each expression is a set of numbers (eye width, lid angle, mouth curve...) and springs
carry the rig from wherever it is to wherever it should be, so any expression can interrupt any other.

The face is painted as one 8-bit "heat" image (0 = background, 185 = the emotion's colour, 255 = white hot),
bloomed, then coloured through a lookup table. That is what keeps it cheap enough for a Raspberry Pi 5.

Other threads only call the setters; the thread that calls run() owns the springs, the pixels and the window.
"""

import math
import os
import random
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import evil

W, H = 1024, 600
PAD = 220                       # margin around the heat buffer so nothing needs clipping
EYE_X, EYE_Y, MOUTH_Y = 188, 248, 440
ROI = 400
BG = (4, 7, 17)
N = 72                          # points per eye outline

# ---------------------------------------------------------------- the rig

EYE = dict(w=108.0, h=112.0, n=3.4, tilt=0.0, top=0.0, ta=0.0, tc=0.0, bot=0.0, bc=0.0, ring=25.0, iris=70.0,
           dx=0.0, dy=0.0, solid=0.0, chev=0.0, heart=0.0, cross=0.0, star=0.0, spiral=0.0, slit=0.0,
           by=0.0, ba=0.0, bc2=0.35, bv=0.0)
FACE = dict(mw=34.0, mc=13.0, mo=0.0, ms=0.0, wave=0.0, cat=0.0, mv=1.0, tongue=0.0, blush=0.0, hx=0.0, hy=0.0,
            roll=0.0, scale=1.0, gx=0.0, gy=0.0, tear=0.0, glow=1.0, shades=0.0)
IX = {f"{k}_{s}": i for i, (s, k) in enumerate((s, k) for s in "lr" for k in EYE)}
IX.update({k: len(IX) + i for i, k in enumerate(FACE)})
DEFAULT = np.array([EYE[k] for _ in "lr" for k in EYE] + list(FACE.values()), np.float64)

# frequency (Hz) and damping per parameter: lids snap, bodies wobble, colours and blush drift
FREQ, DAMP = np.full(len(IX), 3.4), np.full(len(IX), 0.58)
for _k, _i in IX.items():
    _b = _k[:-2] if _k[-2:] in ("_l", "_r") else _k
    if _b in ("top", "bot", "ta", "bc", "tc"):
        FREQ[_i], DAMP[_i] = 5.0, 0.72
    elif _b in ("chev", "heart", "cross", "solid", "star", "spiral", "slit", "n"):
        FREQ[_i], DAMP[_i] = 4.6, 0.95
    elif _b in ("mo", "mw"):
        FREQ[_i], DAMP[_i] = 7.0, 0.75
    elif _b in ("blush", "tear", "mv", "bv", "shades", "glow", "tongue"):
        FREQ[_i], DAMP[_i] = 2.2, 1.0
    elif _b in ("gx", "gy"):
        FREQ[_i], DAMP[_i] = 6.5, 0.8
    elif _b in ("roll", "hx", "hy", "scale"):
        FREQ[_i], DAMP[_i] = 2.3, 0.5
OMEGA = 2 * math.pi * FREQ


def pose(**kw):
    """Rig vector for a pose. A bare eye key sets both eyes; key_l / key_r set one."""
    v = DEFAULT.copy()
    for k, x in kw.items():
        if k in IX:
            v[IX[k]] = x
        else:
            v[IX[k + "_l"]] = v[IX[k + "_r"]] = x
    return v


# mood: (colour, pose). Angles are mirrored, so + always means "towards the nose".
MOODS = {
    "neutral":   ("#00f0ff", pose()),
    "happy":     ("#00ff88", pose(bot=.27, bc=1.0, w=104, h=104, ring=29, mw=52, mc=27, blush=.7, hy=-6, bv=.8, by=-10)),
    "excited":   ("#ffd000", pose(w=116, h=124, bot=.05, bc=.12, star=1, iris=78, mw=58, mc=16, mo=44, tongue=1, blush=.6,
                                  hy=-10, scale=1.04, bv=1, by=-18)),
    "laughing":  ("#ff9500", pose(chev=1, ring=27, w=100, h=100, mw=70, mc=12, mo=62, tongue=1, blush=.9, hy=4)),
    "love":      ("#ff2a85", pose(heart=1, solid=1, iris=4, ring=14, w=112, h=112, mw=36, mc=20, cat=.0, blush=1, scale=1.03)),
    "proud":     ("#fbbf24", pose(top=.30, bot=.13, bc=.25, ta=.05, gy=-.15, mw=48, mc=18, ms=.55, hy=-16, scale=1.03,
                                  bv=1, by=-14, roll=-2.5)),
    "wink":      ("#00f5d4", pose(bot_r=.27, bc_r=1.0, ring_r=29, h_r=100, bot_l=.06, bc_l=.15, mw=44, mc=20, ms=.7,
                                  tongue=1, blush=.6, roll=5, bv_l=1, by_l=-20)),
    "shy":       ("#ff7597", pose(top=.20, ta=-.32, gx=-.55, gy=.55, w=98, h=100, mw=24, mc=5, cat=1, blush=1,
                                  roll=-5, hy=14, scale=.95, bv=.9, ba=-.35)),
    "sad":       ("#3b82f6", pose(top=.18, ta=-.55, w=104, h=100, gy=.5, iris=74, mw=36, mc=-20, hy=20, scale=.95,
                                  bv=1, ba=-.6, by=6, tear=1)),
    "sulky":     ("#5b8cff", pose(top=.36, ta=.12, gx=.85, gy=.25, w=106, h=92, mw=24, mc=-14, ms=-.4, hy=14, roll=4,
                                  bv=1, ba=.35, by=12, blush=.3)),
    "angry":     ("#ff1e42", pose(top=.20, ta=.62, bot=.08, bc=.12, iris=58, mw=38, mc=-15, wave=.35, bv=1, ba=.75, by=16)),
    "surprised": ("#38bdf8", pose(w=112, h=134, n=2.5, iris=46, mw=17, mc=0, mo=38, hy=-14, scale=1.05, bv=1, by=-34)),
    "confused":  ("#ffb703", pose(top_l=.24, h_r=122, w_r=112, ta_l=.10, gx=.3, gy=-.35, mw=34, mc=0, wave=1, roll=7,
                                  bv=1, by_r=-24, by_l=8, ba_l=.25)),
    "dizzy":     ("#ffb703", pose(spiral=1, iris=92, n=2.6, mw=40, mc=0, wave=1.2, tongue=0)),
    "curious":   ("#10d99a", pose(w_l=98, h_l=100, w_r=118, h_r=130, iris_r=82, iris_l=62, mw=20, mc=6, mo=12, roll=8,
                                  scale=1.05, bv=1, by_r=-26, by_l=0)),
    "skeptical": ("#a3e635", pose(top_l=.44, ta_l=.08, top_r=.08, h_r=116, bot_l=.10, gx=.35, mw=38, mc=2, ms=.75, bv=1,
                                  by_r=-26, by_l=14, ba_l=.2, roll=-3)),
    "thinking":  ("#a855f7", pose(top=.10, gx=.45, gy=-.75, iris=60, w=104, h=108, mw=22, mc=0, ms=.5, roll=-4, hy=-4,
                                  bv=1, by_r=-20, by_l=4)),
    "sleepy":    ("#a78bfa", pose(top=.60, tc=-.10, gy=.4, mw=20, mc=4, mo=0, hy=16, scale=.96, bv=.6, by=8)),
    "cool":      ("#00f0ff", pose(shades=1, w=70, h=52, mw=46, mc=16, ms=.8, roll=-4, hy=-8, bv=1, by=-16)),
    "error":     ("#ff1e42", pose(cross=1, ring=27, w=96, h=96, mw=40, mc=0, wave=1.4)),
    # activities
    "listening": ("#00f5d4", pose(w=113, h=121, iris=80, mw=24, mc=9, scale=1.03, bv=.8, by=-14)),
    "watching":  ("#00ffc8", pose(w=116, h=116, n=2.7, iris=54, mw=18, mc=4, mo=8, scale=1.07, bv=.8, by=-10)),
    "asleep":    ("#5b6cff", pose(top=.52, bot=.46, tc=-.55, bc=-.55, w=96, h=92, ring=20, mw=18, mc=5, hy=26, scale=.93,
                                  glow=.6)),
    "peek":      ("#5b8cff", pose(top_l=.52, bot_l=.46, tc_l=-.55, bc_l=-.55, h_l=92, ring_l=20, top_r=.42, w=98, mw=18,
                                  mc=8, hy=22, scale=.95, glow=.75, roll=4)),
    "yawn":      ("#a78bfa", pose(chev=0, top=.44, bot=.34, bc=.35, w=96, h=100, mw=34, mc=0, mo=92, tongue=1, hy=-12,
                                  roll=-4, bv=1, by=-12, ba=-.3, tear=.4)),
    "sneeze":    ("#00f0ff", pose(top=.44, bot=.38, tc=.30, bc=.42, w=92, h=100, ring=22, mw=26, mc=-4, mo=26, hy=-26, scale=1.02, bv=1, ba=-.5)),
    # the end of the corruption: the same eyes, slammed into blades
    "evil":      ("#ff8a1f", pose(w=118, h=74, n=4.6, top=.24, ta=.58, bot=.10, bc=-.10, ring=4, iris=88, slit=1, dy=14,
                                  mw=0, mv=0)),
    "dead":      ("#33424d", pose(top=.62, ta=-.05, iris=40, mw=26, mc=-2, hy=26, scale=.96, glow=.25, w=106, h=100)),
}
ALIASES = {"idle": "neutral", "speaking": "neutral", "calm": "neutral", "joy": "happy", "mad": "angry", "bored": "sleepy",
           "embarrassed": "shy", "smug": "proud", "hurt": "sad", "crying": "sad", "shocked": "surprised",
           "amazed": "excited", "suspicious": "skeptical", "laugh": "laughing", "in_love": "love", "dizzy_eyes": "dizzy"}
# what the brain may pick from
EXPRESSIONS = ["neutral", "happy", "excited", "laughing", "love", "proud", "wink", "shy", "sad", "sulky", "angry", "surprised",
               "confused", "dizzy", "curious", "skeptical", "thinking", "sleepy", "cool"]


def rgb(hexcol):
    return tuple(int(hexcol[i:i + 2], 16) for i in (1, 3, 5))


def lerp(a, b, t):
    return a + (b - a) * t


def smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------- art baked once at start-up

def _outline(draw):
    """N points, evenly spaced clockwise from the top, around whatever `draw` paints on a 600 px tile. Unit scale."""
    im = np.zeros((600, 600), np.uint8)
    draw(im)
    c = max(cv2.findContours(im, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=len)[:, 0].astype(float)
    c = (c - 300) / 200
    if cv2.contourArea(c.astype(np.float32), True) < 0:
        c = c[::-1]
    c = np.roll(c, -int(np.argmin(np.where(c[:, 1] < 0, np.abs(c[:, 0]), 9))), 0)
    c = np.vstack([c, c[:1]])
    d = np.r_[0, np.cumsum(np.hypot(*np.diff(c, axis=0).T))]
    s = np.linspace(0, d[-1], N, endpoint=False)
    return np.stack([np.interp(s, d, c[:, 0]), np.interp(s, d, c[:, 1])], 1)


def _thick(*lines, t=20):
    def draw(im):
        for a, b in lines:
            cv2.line(im, a, b, 255, t, cv2.LINE_AA)
    return _outline(draw)


def _heart_points(k=1.0):
    t = np.linspace(0, 2 * np.pi, 200)
    x = 16 * np.sin(t) ** 3
    y = -(13 * np.cos(t) - 5 * np.cos(2 * t) - 2 * np.cos(3 * t) - np.cos(4 * t))
    return np.stack([x, y + 1.5], 1) / 16.5 * k


SHAPES = {
    "chev": _thick(((130, 160), (440, 300)), ((440, 300), (130, 440))),
    "cross": _thick(((130, 130), (470, 470)), ((470, 130), (130, 470))),
    "heart": _outline(lambda im: cv2.fillPoly(im, [(_heart_points(200) + 300).astype(np.int32)], 255)),
}
THETA = np.linspace(-np.pi / 2, 1.5 * np.pi, N, endpoint=False)
COS, SIN = np.cos(THETA), np.sin(THETA)

SP = 256                        # iris sprite size
_yy, _xx = np.mgrid[0:SP, 0:SP].astype(np.float32) / (SP / 2) - 1 + 1 / SP
_rr, _aa = np.hypot(_xx, _yy), np.arctan2(_yy, _xx)


def _step(edge, x, w=0.03):
    return np.clip((edge - x) / w + 0.5, 0, 1)


def _u8(a):
    return np.clip(a, 0, 255).astype(np.uint8)


def _iris_soft():
    glow = 176 * np.exp(-(np.maximum(_rr - .52, 0) / .30) ** 2)
    a = np.maximum(glow * _step(.97, _rr, .10), 26 * _step(.97, _rr))
    a = np.maximum(a, 128 * np.exp(-((_rr - .80) / .035) ** 2))           # the thin lens ring from the original eyes
    return _u8(np.maximum(a, 255 * _step(.44, _rr, .16)))


def _iris_star():
    k = np.abs(_xx) ** .62 + np.abs(_yy) ** .62
    return _u8(np.maximum(255 * _step(.94, k, .09), 120 * np.exp(-(_rr / .55) ** 2)))


def _iris_spiral():
    band = np.cos(_aa - _rr * 15.5)
    return _u8(225 * np.clip(band * 3 + .6, 0, 1) * _step(.96, _rr, .05) + 20 * _step(.96, _rr))


def _iris_slit():
    """Not an iris any more: a camera aperture with a filament burning behind it."""
    blade = np.mod(_aa + _rr * 1.9, 2 * np.pi / 9) / (2 * np.pi / 9)
    a = (124 * np.exp(-(_rr / .60) ** 2) + 6) * (.72 + .42 * blade) * _step(.98, _rr, .05)
    a *= 1 - .8 * np.exp(-((blade - .02) / .035) ** 2) * (_rr > .30)
    for r, w, heat in ((.90, .022, 120), (.62, .016, 96)):
        a = np.maximum(a, heat * np.exp(-((_rr - r) / w) ** 2) * (np.mod(_aa * 18 / np.pi, 2) > .35))
    a = np.maximum(a, 250 * np.exp(-(_rr / .235) ** 4))
    return _u8(np.maximum(a, 185 * np.exp(-(_rr / .36) ** 2)))


IRIS = {"soft": _iris_soft(), "star": _iris_star(), "spiral": _iris_spiral(), "slit": _iris_slit()}


def _blob(size, power=2.0):
    y, x = np.mgrid[0:size, 0:size].astype(np.float32) / (size / 2) - 1 + 1 / size
    return np.clip(1 - np.hypot(x, y), 0, 1) ** power


def _sprite(draw, size=64, ss=4):
    """Anti-aliased single-channel sprite (0..1 float) drawn with PIL at ss x size."""
    im = Image.new("L", (size * ss, size * ss))
    draw(ImageDraw.Draw(im), size * ss)
    return np.asarray(im.resize((size, size), Image.LANCZOS), np.float32) / 255


FONT_DIRS = ["C:/Windows/Fonts", "/usr/share/fonts/truetype/noto", "/usr/share/fonts/truetype/dejavu",
             "/usr/share/fonts/truetype/lohit-devanagari", "/usr/share/fonts/truetype/freefont"]
LATIN = ["seguisb.ttf", "segoeuib.ttf", "NotoSans-SemiBold.ttf", "NotoSans-Bold.ttf", "DejaVuSans-Bold.ttf"]
HINDI = ["NirmalaB.ttf", "Nirmala.ttc", "Nirmala.ttf", "NotoSansDevanagari-SemiBold.ttf", "NotoSansDevanagari-Bold.ttf",
         "Lohit-Devanagari.ttf", "FreeSans.ttf"]
_fonts = {}


def font(size, text=""):
    names = HINDI if any("\u0900" <= c <= "\u097f" for c in text) else LATIN
    key = (size, names[0])
    if key not in _fonts:
        paths = [p for n in names for d in FONT_DIRS if (p := Path(d) / n).exists()]
        _fonts[key] = ImageFont.truetype(str(paths[0]), size) if paths else ImageFont.load_default(size)
    return _fonts[key]


def _hand(fist):
    def draw(d, s):
        u = s / 100
        def stroke(x1, y1, x2, y2, t):
            d.line([x1 * u, y1 * u, x2 * u, y2 * u], fill=255, width=int(t * u))
            for x, y in ((x1, y1), (x2, y2)):
                d.ellipse([(x - t / 2) * u, (y - t / 2) * u, (x + t / 2) * u, (y + t / 2) * u], fill=255)
        if fist:
            d.rounded_rectangle([24 * u, 32 * u, 78 * u, 78 * u], 15 * u, fill=255)
            for x in (38, 51, 64):
                d.line([x * u, 32 * u, x * u, 54 * u], fill=0, width=int(3.4 * u))
            d.rounded_rectangle([20 * u, 53 * u, 62 * u, 68 * u], 7 * u, fill=255, outline=0, width=int(3.4 * u))
        else:
            for x, top in ((33, 24), (45, 15), (57, 17), (69, 27)):
                stroke(x, top, x, 60, 9)
            stroke(17, 46, 36, 70, 9)
            d.rounded_rectangle([28.5 * u, 50 * u, 73.5 * u, 86 * u], 15 * u, fill=255)
    return _sprite(draw, 96)


def _glyph(ch, size=64):
    return _sprite(lambda d, s: d.text((s / 2, s / 2), ch, fill=255, font=font(int(s * .8)), anchor="mm"), size)


def _shape(points, size=64):
    return _sprite(lambda d, s: d.polygon([tuple(p) for p in (np.asarray(points) * .46 + .5) * s], fill=255), size)


_t = np.linspace(0, 2 * np.pi, 80)
_spark = np.stack([np.cos(_t) * np.abs(np.cos(_t)) ** 2, np.sin(_t) * np.abs(np.sin(_t)) ** 2], 1)
_drop = np.stack([np.sin(_t) * np.sin(_t / 2) ** 1.6 * .62, -np.cos(_t)], 1)
BITS = {"heart": _shape(_heart_points()), "spark": _shape(_spark), "drop": _shape(_drop), "z": _glyph("z"), "q": _glyph("?"),
        "dot": _blob(48, .8), "note": _sprite(lambda d, s: (d.ellipse([s * .2, s * .6, s * .5, s * .84], fill=255),
                                                            d.line([s * .47, s * .72, s * .47, s * .15], fill=255, width=s // 16),
                                                            d.polygon([(s * .45, s * .12), (s * .8, s * .3), (s * .78, s * .48),
                                                                       (s * .45, s * .34)], fill=255)))}
ICONS = {"palm": _hand(False), "fist": _hand(True)}
BLUSH = cv2.resize(_blob(120, 1.3), (120, 66))


def make_lut(color, power=1.0, bg=BG):
    """256-entry heat -> RGB table for one emotion colour. `power` dims it (dying, asleep)."""
    c, white, b = np.array(color, float), np.array([255., 255, 255]), np.array(bg, float)
    stops = [(0, b), (26, b * .8 + c * .13), (110, b * .4 + c * .50), (185, c), (222, c * .45 + white * .55), (255, white)]
    xs = [s[0] for s in stops]
    lut = np.stack([np.interp(np.arange(256), xs, [s[1][i] for s in stops]) for i in range(3)], 1)
    return (b + (lut - b) * power).clip(0, 255).astype(np.uint8).reshape(256, 1, 3)


# ---------------------------------------------------------------- the face

class FaceUI:
    def __init__(self, fullscreen=False, on_key=None, on_sound=None, seed=None):
        self.fullscreen, self.on_key = fullscreen, on_key
        self.on_sound = on_sound or (lambda name: None)
        self.rnd = random.Random(seed)
        self.lock = threading.RLock()
        self.running = False
        self.t = 0.0                         # the face's own clock, advanced by step()

        self.x = MOODS["asleep"][1].copy()   # rig state and velocity
        self.v = np.zeros_like(self.x)
        self.color = np.array(BG, float)
        self.power = 0.0
        self._lut_key = None

        self.mood, self.mood_until, self.mood_since = None, 0.0, 0.0
        self.activity, self.activity_since = "standby", 0.0
        self._shown, self._shown_since, self._prev_mood = "asleep", 0.0, "asleep"
        self._squash_until = 0.0

        self.blink, self._blink_t, self._next_blink = 0.0, None, 2.0
        self.look, self._look_at_time = None, -9.0
        self._glance, self._next_glance = (0.0, 0.0), 1.0

        self.level = self.bright = 0.0       # lip sync
        self._level = self._bright = 0.0
        self.mic = self._mic = 0.0
        self.gesture, self.gesture_p, self._gest = "palm", 0.0, 0.0
        self.gesture_label, self._ring, self._grow = "", False, 0.0
        self._mix_key = self._mix = None
        self.hint_on, self._hint = True, 0.0
        self.pulse_hint = False
        self.no_blink = False                # staring contest

        self.sub, self._sub_img, self._sub_key, self._sub_a = ("", "robot"), None, None, 0.0
        self.debug = None
        self.particles, self._next_particle = [], 0.0
        self.evil = evil.Rig(self._sound)

        self.heat = np.zeros((H + 2 * PAD, W + 2 * PAD), np.uint8)
        self.view = self.heat[PAD:PAD + H, PAD:PAD + W]
        self._mask = np.zeros((ROI, ROI), np.uint8)
        self._dither = np.random.default_rng(3).integers(0, 3, (H, W), np.uint8)
        self.frame = np.zeros((H, W, 3), np.uint8)

    def _sound(self, name):
        try:
            self.on_sound(name)
        except Exception as e:
            print(f"[Face] sound {name}: {e}")

    # ---- setters, safe from any thread

    def set_mood(self, name, hold=None):
        """Show an expression; after `hold` seconds fall back to whatever the current activity looks like."""
        name = ALIASES.get(str(name).lower(), str(name).lower())
        with self.lock:
            if name == "neutral" or name not in MOODS:
                self.mood = None
                return
            self.mood, self.mood_since = name, self.t
            self.mood_until = self.t + hold if hold else math.inf

    def set_activity(self, name):
        """standby | idle | listening | thinking | speaking | watching"""
        with self.lock:
            if name != self.activity:
                self.activity, self.activity_since = name, self.t

    def look_at(self, x, y):
        """Where the visitor's face is, -1..1 on both axes (screen directions)."""
        with self.lock:
            self.look, self._look_at_time = (max(-1, min(1, x)), max(-1, min(1, y))), self.t

    def set_mouth(self, level, bright=0.5):
        self.level, self.bright = level, bright

    def set_mic(self, level):
        self.mic = level

    def set_subtitle(self, text, who="robot"):
        with self.lock:
            self.sub = (text or "", who)

    def set_gesture(self, kind, progress, label=""):
        """kind 'palm' or 'fist'; progress 0..1 while it is held. A label brings the ring up even before any progress."""
        with self.lock:
            self.gesture_p = progress
            if progress or label:
                self.gesture, self.gesture_label = kind, label
            self._ring = bool(progress or label)
            if not self._ring and self._grow < .05:
                self.gesture = "palm"

    def start_evil(self, on_done=None):
        with self.lock:
            self.evil.start(self.t, on_done)

    def end_evil(self, on_done=None):
        with self.lock:
            self.evil.stop(self.t, on_done)

    def kick(self, **impulses):
        """Shove the rig (velocity), e.g. kick(hy=-400) for a hop. The springs bring it back."""
        with self.lock:
            for k, dv in impulses.items():
                for kk in ([k] if k in IX else [k + "_l", k + "_r"]):
                    self.v[IX[kk]] += dv

    def do_blink(self):
        self._blink_t = self.t

    def burst(self, kind, n=6, color=None):
        with self.lock:
            for _ in range(n):
                a = self.rnd.uniform(0, 2 * math.pi)
                self._spawn(kind, 512 + 330 * math.cos(a), 250 + 150 * math.sin(a), 90 * math.cos(a), 70 * math.sin(a) - 40,
                            1.2, self.rnd.uniform(.5, 1), color)

    # ---- simulation

    def _spawn(self, kind, x, y, vx, vy, life, size, color=None, grav=0.0):
        if len(self.particles) < 40:
            self.particles.append([kind, x, y, vx, vy, self.t, life, size, color, grav])

    def _current(self):
        if self.evil.active:
            return self.evil.mood(self.t) or self._base()
        return self._base()

    def _base(self):
        if self.mood and self.t < self.mood_until:
            return self.mood
        self.mood = None
        return {"standby": "asleep", "listening": "listening", "thinking": "thinking", "watching": "watching"}.get(
            self.activity, "neutral")

    def _targets(self, name):
        """Pose plus the acting that keeps it alive. s = seconds since this expression began."""
        T, t, s = MOODS[name][1].copy(), self.t, self.t - self._shown_since
        g = lambda k, d: T.__setitem__(IX[k], T[IX[k]] + d)
        def eyes(k, d):
            g(k + "_l", d); g(k + "_r", d)
        sin = math.sin

        slow = name in ("asleep", "peek", "sleepy", "dead")
        g("hy", (5 if slow else 3) * sin(t * (1.3 if slow else 2.1)))                    # breathing
        g("scale", .008 * sin(t * (1.3 if slow else 2.1) + 1))

        if name == "happy":
            g("hy", -9 * abs(sin(s * 5.2)) * math.exp(-s * .5)); g("roll", 2.6 * sin(s * 2.6))
        elif name == "excited":
            g("hy", -20 * abs(sin(s * 7.5))); g("roll", 3 * sin(s * 7.5)); eyes("iris", 5 * sin(s * 11))
        elif name == "laughing":
            j = sin(s * 21)
            g("hy", 9 * j); g("mo", 9 * j); g("roll", 4 * sin(s * 3.3)); eyes("w", 4 * j)
        elif name == "love":
            beat = max(0, sin(s * 6.6)) ** 6 + .6 * max(0, sin(s * 6.6 - .9)) ** 6
            eyes("w", 17 * beat); eyes("h", 17 * beat); g("roll", 3 * sin(s * 1.6))
        elif name == "sad":
            g("hx", 5 * sin(s * 1.1)); g("mw", 2.4 * sin(s * 17) * max(0, sin(s * 1.7)))
            eyes("iris", 2.5 * sin(s * 13) * max(0, sin(s * 1.3)))
        elif name == "sulky":
            if s % 4.2 > 3.3:                                                            # checks whether you noticed
                g("gx", -1.5)
        elif name == "angry":
            g("hx", 4 * sin(s * 47) * math.exp(-(s % 2.4) * 2.5)); eyes("ta", .06 * sin(s * 4))
        elif name == "shy":
            if 1.6 < s % 4 < 2.5:
                g("gx", .8); g("gy", -.6)
            g("roll", 2 * sin(s * 1.4))
        elif name == "surprised":
            eyes("iris", 3 * sin(s * 30) * math.exp(-s * 2))
        elif name == "confused":
            g("roll", 4 * sin(s * 1.5)); g("gx", .5 * sin(s * 2.1))
        elif name == "dizzy":
            g("roll", 10 * sin(s * 2.7)); g("hx", 24 * sin(s * 2.7 + 1)); g("hy", 8 * sin(s * 5.4))
        elif name == "curious":
            g("roll", -16 * smooth((s % 5 - 2.6) * 4) * smooth((5 - s % 5) * 4)); g("hx", 10 * sin(s * 1.3))
        elif name == "skeptical":
            g("gx", -.7 * smooth((s - 1.1) * 3) + .5 * smooth((s - 2.6) * 3))
        elif name == "thinking":
            g("gx", -.95 * smooth(sin(s * 1.3) * 3 + .5)); g("ms", -.9 * smooth(sin(s * 1.3) * 3 + .5))
        elif name == "proud":
            g("hy", -4 * abs(sin(s * 3)) * math.exp(-s))
        elif name == "sleepy":
            nod = smooth((s % 4.5) / 3.6) if s % 4.5 < 3.7 else 0                       # sinks, then jerks awake
            eyes("top", .24 * nod); g("hy", 26 * nod); g("roll", 5 * nod)
        elif name == "cool":
            g("hy", 7 * abs(sin(s * 3.6))); g("roll", 2 * sin(s * 3.6))
        elif name == "listening":
            eyes("h", 14 * self._mic); g("scale", .02 * self._mic); g("roll", 3 * sin(t * .8))
        elif name == "watching":
            eyes("iris", 14 * sin(s * 5) * math.exp(-(s % 1.8) * 2)); g("gx", .25 * sin(s * 1.9))
        elif name == "neutral":
            g("roll", 1.4 * sin(t * .5)); g("hx", 6 * sin(t * .37))
        elif name == "evil":
            g("ta_l", .04 * sin(t * .9)); g("ta_r", .04 * sin(t * .9 + .7))
            T[IX["hx"]] = T[IX["hy"]] = T[IX["roll"]] = 0; T[IX["scale"]] = 1

        # where he looks: the visitor if he can see one, else his own curiosity
        gx = gy = 0.0
        if self.look and t - self._look_at_time < 1.2:
            gx, gy = self.look
            gx += .12 * self._glance[0]; gy += .10 * self._glance[1]
        elif name in ("neutral", "listening", "happy", "evil", "curious"):
            gx, gy = self._glance
        k = {"thinking": .15, "sulky": .15, "shy": .2, "asleep": 0, "dizzy": 0, "dead": 0}.get(name, 1.0)
        g("gx", gx * k); g("gy", gy * k)
        if name != "evil":
            g("hx", 26 * gx * k); g("hy", 12 * gy * k); g("roll", 1.6 * gx * k)

        # talking is laid over any expression: the mouth moves, brows and head follow the stress
        a = self._level
        if name == "evil":
            T[IX["mo"]] = 0
        elif a > .02 and name not in ("asleep", "dead"):
            T[IX["mo"]] = max(T[IX["mo"]] * .35, 5 + 50 * a)
            T[IX["mw"]] = max(26, T[IX["mw"]] * .85) + 16 * (self._bright - .5) * 2 * a
            T[IX["wave"]] *= .2; T[IX["cat"]] *= .2
            T[IX["mc"]] = max(T[IX["mc"]], -8)
            g("hy", -7 * a); eyes("by", -9 * a); eyes("h", 5 * a)
        return T

    def step(self, dt):
        """Advance the simulation. dt is clamped and sub-stepped, so a stall never makes the springs explode."""
        dt = min(dt, .1)
        with self.lock:
            self.t += dt
            t, r = self.t, self.rnd
            self.evil.update(t)
            name = self._current()
            if name != self._shown:
                self._prev_mood, self._shown, self._shown_since = self._shown, name, t
                if not self.evil.active:                 # anticipation: gather for a beat, then spring open
                    self._squash_until = t + .085
                    self.kick(w=260, scale=-.5)
            smoothing = 1 - math.exp(-dt * 22)
            self._level += (self.level - self._level) * smoothing
            self._bright += (self.bright - self._bright) * smoothing
            self._mic += (self.mic - self._mic) * (1 - math.exp(-dt * 12))

            if t > self._next_glance:
                still = self.look and t - self._look_at_time < 1.2
                self._glance = (0, 0) if r.random() < .35 else (r.uniform(-1, 1) * .8, r.uniform(-.55, .45))
                self._next_glance = t + (r.uniform(.5, 1.6) if still else r.uniform(.9, 3.2))
            if self.no_blink:
                self._next_blink = t + 1
            if t > self._next_blink:
                self._blink_t = t
                self._next_blink = t + (.28 if r.random() < .18 else r.uniform(2.0, 5.5))
            b = 0.0
            if self._blink_t is not None:
                p = (t - self._blink_t) / .19
                b = smooth(p / .38) if p < .38 else 1 - smooth((p - .38) / .62)
                if p >= 1:
                    self._blink_t = None
            closed = max(self.x[IX["chev_l"]], self.x[IX["cross_l"]], self.x[IX["heart_l"]], self.x[IX["shades"]],
                         1.0 if name in ("asleep", "peek", "happy") else 0)
            self.blink = b * (1 - min(1, max(0, closed)))

            T = self._targets(name)
            if t < self._squash_until:
                for s in "lr":
                    T[IX["h_" + s]] *= .62; T[IX["w_" + s]] *= 1.12; T[IX["dy_" + s]] += 12
            omega = OMEGA * (2.2 if name == "evil" and self.evil.slam(t) else 1)
            n = max(1, math.ceil(dt / (1 / 240)))
            h = dt / n
            for _ in range(n):
                self.v += ((T - self.x) * omega * omega - 2 * DAMP * omega * self.v) * h
                self.x += self.v * h

            col, power = rgb(MOODS[name][0]), float(self.x[IX["glow"]])
            power *= smooth(t / .9)
            if self.evil.active:
                col, power = self.evil.tint(t, col, power)
                self.color[:] = col
            else:
                self.color += (np.array(col) - self.color) * (1 - math.exp(-dt * 16))
            self.power = power

            self._emit(name, dt)
            for p in self.particles:
                p[1] += p[3] * dt; p[2] += p[4] * dt; p[4] += p[9] * dt
            self.particles = [p for p in self.particles if t - p[5] < p[6]]

            want = 1.0 if self.sub[0] else 0.0
            self._sub_a += (want - self._sub_a) * (1 - math.exp(-dt * (14 if want else 5)))
            self._gest += (self.gesture_p - self._gest) * (1 - math.exp(-dt * 16))
            self._grow += (self._ring - self._grow) * (1 - math.exp(-dt * (16 if self._ring else 7)))
            hint = 0 if self.evil.active else (1.0 if self.hint_on else 0.0)
            self._hint += (hint - self._hint) * (1 - math.exp(-dt * 6))

    def _emit(self, name, dt):
        t, r = self.t, self.rnd
        if t < self._next_particle or self.evil.active:
            return
        self._next_particle = t + r.uniform(.25, .6)
        side = r.choice((-1, 1))
        if name == "love":
            self._spawn("heart", 512 + side * r.uniform(90, 420), 430, r.uniform(-20, 20), -120, 2.0, r.uniform(.4, .9), "#ff6fae")
        elif name in ("excited", "proud", "cool"):
            self._spawn("spark", 512 + side * r.uniform(320, 440), r.uniform(80, 360), 0, -12, .8, r.uniform(.4, .8), "#fff3b0")
        elif name in ("asleep", "sleepy"):
            self._next_particle = t + 1.4
            self._spawn("z", 742, 180, 26, -34, 2.8, r.uniform(.45, .8), "#a9b4ff")
        elif name in ("confused", "curious") and r.random() < .5:
            self._spawn("q", 512 + side * 380, 170, side * 14, -40, 1.5, .8, MOODS[name][0])
        elif name == "sad":
            self._next_particle = t + r.uniform(.8, 1.6)
            self._spawn("drop", 512 + side * (EYE_X + 34), 345, 0, 20, 1.3, .55, "#9fd4ff", 260)
        elif name == "laughing":
            self._spawn("drop", 512 + side * (EYE_X + 118), 215, side * 110, -120, .7, .38, "#9fe8ff", 520)

    # ---- drawing

    def _eye_points(self, s, p):
        w, h, n = max(8, p("w")), max(8, p("h")), max(1.8, p("n"))
        x = np.sign(COS) * np.abs(COS) ** (2 / n)
        y = np.sign(SIN) * np.abs(SIN) ** (2 / n)
        dome = 1 - x * x
        lo = -1 + 2 * p("top") + p("ta") * x - p("tc") * dome
        hi = 1 - 2 * p("bot") - p("bc") * dome
        if s == "l" or s == "r":
            mid = (lo + hi) / 2
            lo, hi = np.minimum(lo, mid), np.maximum(hi, mid)
        y = np.clip(y, lo, hi)
        pts = np.stack([x, y], 1)
        for k in SHAPES:
            a = p(k)
            if a > .004:
                pts = pts + (SHAPES[k] - pts) * min(1.1, a)
        pts = pts * (w, h)
        if self.blink > .01:
            pts = pts * (1 + .14 * self.blink, 1 - .95 * self.blink) + (0, 12 * self.blink)
        return pts

    def _draw_eye(self, s, G, gaze):
        x = self.x
        p = lambda k: x[IX[f"{k}_{s}"]]
        m = 1 if s == "l" else -1                        # +x in the rig points at the nose
        pts = self._eye_points(s, p) * (m, 1)
        a = math.radians(p("tilt")) * m
        R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        cx, cy = -m * EYE_X + p("dx") * m + gaze[0] * 15, EYE_Y - 300 + p("dy") + gaze[1] * 9
        A = G[:, :2] @ R
        c = G[:, :2] @ (cx, cy) + G[:, 2]
        world = pts @ A.T + c
        ox, oy = int(c[0]) - ROI // 2, int(c[1]) - ROI // 2
        ox, oy = min(max(ox, -PAD), W + PAD - ROI), min(max(oy, -PAD), H + PAD - ROI)
        roi = self.heat[oy + PAD:oy + PAD + ROI, ox + PAD:ox + PAD + ROI]
        q = np.round((world - (ox, oy)) * 16).astype(np.int32)[None]

        mask = self._mask
        mask[:] = 0
        cv2.fillPoly(mask, q, 255, cv2.LINE_AA, 4)
        iris, w, h = max(4, p("iris")), p("w"), p("h")
        spr = IRIS["soft"]
        for k in ("star", "spiral", "slit"):
            wt = min(1, max(0, p(k)))
            if wt > .01:
                spr = cv2.addWeighted(spr, 1 - wt, IRIS[k], wt, 0)
        travel = (max(10, w - iris * .62) * .62, max(8, h - iris * .62) * .50)
        ix, iy = gaze[0] * travel[0], gaze[1] * travel[1]
        spin = self.t * 5 * m if p("spiral") > .05 else 0
        if p("slit") > .5:
            spin = self.t * .35 * m
        if p("star") > .05:
            spin = .18 * math.sin(self.t * 6)
        k = iris / (SP / 2)
        S = np.array([[math.cos(spin) * k, -math.sin(spin) * k], [math.sin(spin) * k, math.cos(spin) * k]])
        ic = A @ (ix, iy) + c - (ox, oy)
        L = A @ S * (1, 1 - .9 * self.blink)
        M = np.column_stack([L, ic - L @ (SP / 2 - .5, SP / 2 - .5)])
        solid = min(1, max(0, p("solid")))
        lens = cv2.warpAffine(spr, M, (ROI, ROI), flags=cv2.INTER_LINEAR) if solid < .7 else np.zeros((ROI, ROI), np.uint8)
        slit = min(1, max(0, p("slit")))
        cv2.max(lens, int(26 + 160 * solid - 24 * slit), dst=lens)
        if solid < .5 and self.blink < .5 and p("spiral") < .5 and slit < .6 and p("star") < .5:       # one clean highlight, plus its echo
            hx, hy = ic + A @ (-iris * .40 - gaze[0] * 5, -iris * .46 - gaze[1] * 5)
            cv2.ellipse(lens, (int(hx * 16), int(hy * 16)), (int(iris * .25 * 16), int(iris * .18 * 16)), -28, 0, 360, 255, -1,
                        cv2.LINE_AA, 4)
            hx, hy = ic + A @ (iris * .46, iris * .50)
            cv2.circle(lens, (int(hx * 16), int(hy * 16)), int(iris * .085 * 16), 235, -1, cv2.LINE_AA, 4)
        elif solid >= .5:
            hx, hy = c - (ox, oy) + A @ (-w * .42, -h * .42)
            cv2.ellipse(lens, (int(hx * 16), int(hy * 16)), (int(w * .17 * 16), int(h * .11 * 16)), -38, 0, 360, 255, -1,
                        cv2.LINE_AA, 4)
        cv2.multiply(lens, mask, dst=lens, scale=1 / 255)
        cv2.max(roi, lens, dst=roi)
        ring = max(3, int(round(p("ring") * (1 - .12 * self.blink))))
        cv2.polylines(roi, q, True, int(180 - 150 * slit), ring, cv2.LINE_AA, 4)
        if ring > 8:                                     # a soft hot core, like gas in a tube
            mask[:] = 0
            cv2.polylines(mask, q, True, 60, max(1, int(ring * .30)), cv2.LINE_AA, 4)
            b = int(ring * .30) | 1
            cv2.add(roi, cv2.blur(mask, (b, b)), dst=roi)

        bv = p("bv")
        if bv > .03 and not self.evil.active:
            u = np.linspace(-1, 1, 14)
            by = -p("h") - 40 + p("by") * .8 + u * p("ba") * 26 - (1 - u * u) * p("bc2") * 22
            bw = np.stack([u * 50 * m, by], 1) @ G[:, :2].T + G[:, :2] @ (cx, cy) + G[:, 2]
            cv2.polylines(self.heat, [np.round((bw + PAD) * 16).astype(np.int32)], False, int(182 * min(1, bv)), 11,
                          cv2.LINE_AA, 4)

    def _draw_mouth(self, G):
        g = lambda k: self.x[IX[k]]
        mv = min(1, g("mv")) * (1 - min(1, self.evil.corruption(self.t) * 1.6))
        if mv < .04:
            return None
        w, o, c = max(6, g("mw")), max(0, g("mo")), g("mc")
        u = np.linspace(-1, 1, 25)
        dome = 1 - u * u
        base = c * (dome - .5) + g("ms") * -11 * u * (u > 0) + 7 * g("wave") * np.sin(u * 7.5 + self.t * 3)
        base = base + 9 * g("cat") * (np.abs(np.sin(u * math.pi)) - .4)
        r = np.sqrt(np.maximum(0, 1 - np.abs(u) ** 2.6))
        up = np.stack([u * w, base - o * .36 * r], 1)
        lo = np.stack([u * w, base + o * .64 * r], 1)
        off = (self.x[IX["gx"]] * 9, MOUTH_Y - 300 + self.x[IX["gy"]] * 5)
        tr = lambda pts: np.round((((pts + off) @ G[:, :2].T) + G[:, 2] + PAD) * 16).astype(np.int32)
        heat = int(184 * mv)
        if o > 3:
            ring = np.vstack([tr(up), tr(lo)[::-1]])[None]
            cv2.fillPoly(self.heat, ring, 34, cv2.LINE_AA, 4)
            cv2.polylines(self.heat, ring, True, heat, int(min(11, 5 + o * .25)), cv2.LINE_AA, 4)
        else:
            cv2.polylines(self.heat, [tr(up)], False, heat, 12, cv2.LINE_AA, 4)
        if g("tongue") > .1 and o > 16:
            y = base[12] + o * .64 - 11
            return (G[:, :2] @ (off[0], off[1] + y) + G[:, 2], w * .46, min(o * .26, 15) * g("tongue"))
        return None

    def _blend(self, img, spr, x, y, scale, color, alpha):
        """Alpha-blend a 0..1 sprite centred on x, y."""
        h, w = max(2, int(spr.shape[0] * scale)), max(2, int(spr.shape[1] * scale))
        x0, y0 = int(x - w / 2), int(y - h / 2)
        a, b, c, d = max(0, x0), max(0, y0), min(img.shape[1], x0 + w), min(img.shape[0], y0 + h)
        if c <= a or d <= b or alpha <= .01:
            return
        s = cv2.resize(spr, (w, h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        k = (s[b - y0:d - y0, a - x0:c - x0] * alpha)[..., None]
        roi = img[b:d, a:c]
        roi[:] = (roi + (np.array(color, np.float32) - roi) * k).astype(np.uint8)

    def _draw_shades(self, img, G, k):
        """Sunglasses slide down from above."""
        drop = (1 - k) * -330
        def poly(pts, col, t=0, c2=None):
            q = np.round(((np.array(pts, float) + (0, EYE_Y - 300 + drop)) @ G[:, :2].T + G[:, 2]) * 16).astype(np.int32)[None]
            cv2.fillPoly(img, q, col, cv2.LINE_AA, 4) if not t else cv2.polylines(img, q, True, col, t, cv2.LINE_AA, 4)
        c = tuple(int(v) for v in self.color)
        for m in (-1, 1):
            q = [(m * (EYE_X + sx * 142 * abs(math.cos(b)) ** .62 * (1 - .10 * (math.sin(b) > 0) * math.sin(b))),
                  -6 + 88 * math.copysign(abs(math.sin(b)) ** .62, math.sin(b)))
                 for b in np.linspace(0, 2 * math.pi, 48, endpoint=False) for sx in (math.copysign(1, math.cos(b)),)]
            poly(q, (9, 17, 32)); poly(q, c, 9)
            slide = 60 * math.sin(self.t * 1.1)                       # a glint wanders across the lenses
            for x0, wd in ((-30, 34), (22, 12)):
                x0 += m * EYE_X + slide
                poly([(x0 + 27, -76), (x0 + 27 + wd, -76), (x0 + wd - 27, 66), (x0 - 27, 66)], (26, 62, 88))
        poly([(-50, -50), (50, -50), (50, -30), (-50, -30)], c)

    def _text_image(self, text, who, k):
        size = int((34 if who == "robot" else 27) * k)
        f = font(size, text)
        lines, cur = [], ""
        for word in text.split():
            if cur and f.getlength(cur + " " + word) > 860 * k:
                lines.append(cur); cur = word
            else:
                cur = (cur + " " + word).strip()
        lines = (lines + [cur])[-2:]
        lh = int(size * 1.28)
        w = min(int(W * k), int(max(f.getlength(ln) for ln in lines) + 60 * k))
        im = Image.new("L", (w, lh * len(lines) + int(16 * k)))
        d = ImageDraw.Draw(im)
        for i, ln in enumerate(lines):
            d.text((w // 2, 6 * k + i * lh), ln, font=f, fill=255, anchor="ma")
        a = np.asarray(im, np.float32) / 255
        shadow = cv2.GaussianBlur(a, (0, 0), 7 * k)
        return a[..., None], np.clip(shadow * 1.5, 0, .85)[..., None]

    def render(self, size=(W, H)):
        """Paint the current state (RGB). The face is drawn at 1024x600 and enlarged to `size`; text and the hold ring are
        then drawn at full resolution, so they stay sharp on any screen."""
        img = self._render_face()
        ww, wh = size
        if (ww, wh) != (W, H):
            fit, fill = min(ww / W, wh / H), max(ww / W, wh / H)
            k = fill if fill / fit < 1.1 else fit               # nearly the same shape: trim a sliver rather than add bars
            big = cv2.resize(img, (round(W * k), round(H * k)), interpolation=cv2.INTER_LINEAR)
            bh, bw = big.shape[:2]
            y, x = max(0, (bh - wh) // 2), max(0, (bw - ww) // 2)
            big = big[y:y + wh, x:x + ww]
            top, left = (wh - big.shape[0]) // 2, (ww - big.shape[1]) // 2
            img = np.ascontiguousarray(big)
            if top or left:
                img = cv2.copyMakeBorder(big, top, wh - big.shape[0] - top, left, ww - big.shape[1] - left, cv2.BORDER_CONSTANT,
                                         value=(0, 0, 0) if self.evil.armor_on else BG)
            self._draw_hud(img, self.t, fit)
        else:
            self._draw_hud(img, self.t, 1.0)
        self.frame = img
        return img

    def _render_face(self):
        x = self.x
        t = self.t
        ev = self.evil
        self.heat[:] = 0
        cor = ev.corruption(t)
        a, k = math.radians(x[IX["roll"]]), x[IX["scale"]]
        jx, jy = ev.shake(t)
        G = np.array([[math.cos(a) * k, -math.sin(a) * k, 512 + x[IX["hx"]] + jx],
                      [math.sin(a) * k, math.cos(a) * k, 300 + x[IX["hy"]] + jy]])
        gaze = (max(-1.15, min(1.15, x[IX["gx"]])), max(-1.1, min(1.1, x[IX["gy"]])))
        self._draw_eye("l", G, gaze)
        self._draw_eye("r", G, gaze)
        tongue = self._draw_mouth(G)
        if ev.active:
            ev.draw_mouth(self.view, t, self._level)

        small = cv2.resize(self.view, (W // 8, H // 8), interpolation=cv2.INTER_AREA)
        wide = cv2.GaussianBlur(cv2.resize(small, (64, 38), interpolation=cv2.INTER_AREA), (0, 0), 3.4)
        glow = cv2.addWeighted(cv2.GaussianBlur(small, (0, 0), 1.7), .62, cv2.resize(wide, (W // 8, H // 8)), .42, 0)
        glow = cv2.resize(glow, (W, H), interpolation=cv2.INTER_LINEAR)
        cv2.max(glow, self.view, dst=glow)                    # max, not add: the ring keeps its colour

        key = (tuple(int(v) for v in self.color), round(self.power, 2), ev.armor_on)
        if key != self._lut_key:
            self._lut_key = key
            self._lut = make_lut(self.color, max(0, min(1.15, self.power)), (0, 0, 0) if ev.armor_on else BG)
        if not ev.armor_on:
            cv2.add(glow, self._dither, dst=glow)                                       # hides banding in the glow
        img = cv2.applyColorMap(glow, self._lut)
        if ev.armor_on:
            img = ev.compose(img, t, self._level, (jx, jy))

        blush = min(1, max(0, x[IX["blush"]])) * (1 - cor)
        if blush > .03:
            for m in (-1, 1):
                bx, by = G[:, :2] @ (m * (EYE_X + 62) + gaze[0] * 10, 118) + G[:, 2]
                self._blend(img, BLUSH, bx, by, 1.05, (255, 78, 128), .62 * blush)
        if tongue:
            (tx, ty), tw, th = tongue
            cv2.ellipse(img, (int(tx * 16), int(ty * 16)), (int(tw * 16), int(max(2, th) * 16)), 0, 0, 360, (255, 96, 134), -1,
                        cv2.LINE_AA, 4)
        if x[IX["shades"]] > .03:
            self._draw_shades(img, G, min(1.08, x[IX["shades"]]))
        for kind, px, py, _, _, born, life, size, col, _ in self.particles:
            u = (t - born) / life
            c = rgb(col) if col else tuple(self.color)
            pop = smooth(u * 6)
            self._blend(img, BITS[kind], px + 8 * math.sin(born * 9 + u * 5), py, size * pop, c, (1 - smooth((u - .6) / .4)) * .95)
        return ev.glitch(img, t) if ev.active else img

    def _draw_hud(self, img, t, k):
        """k: screen pixels per design pixel. The bottom edge and the centre are the anchors."""
        sh, sw = img.shape[:2]
        p, grow = self._gest, self._grow
        if self._hint > .02 or grow > .02:
            kind = self.gesture
            cx, cy = lerp(sw - 58 * k, sw / 2, grow), sh - lerp(54, 122, grow) * k
            r = lerp(22, 56, grow) * k
            a = lerp((.75 + .25 * math.sin(t * 3)) if self.pulse_hint else .34, 1, grow) * max(self._hint, grow)
            col = tuple(int(v) for v in ((255, 90, 110) if kind == "fist" and grow > .3 else lerp(np.array(self.color), 255, .25)))
            if grow > .05:
                at = (int(cx * 16), int(cy * 16))
                cv2.circle(img, at, int((r + 9 * k) * 16), (6, 12, 24), -1, cv2.LINE_AA, 4)
                cv2.circle(img, at, int(r * 16), (38, 56, 76), int(8 * k), cv2.LINE_AA, 4)
                if p > .01:
                    arc = np.radians(np.linspace(-90, -90 + 360 * min(1, p), max(2, int(72 * p))))
                    pts = np.round(np.stack([cx + r * np.cos(arc), cy + r * np.sin(arc)], 1) * 16).astype(np.int32)[None]
                    cv2.polylines(img, pts, False, col, int(10 * k), cv2.LINE_AA, 4)
            self._blend(img, ICONS[kind], cx, cy, r * (1.25 if grow > .05 else 1.9) / 96, col, a)
        with self.lock:
            sub, label = self.sub, self.gesture_label
        if label and grow > .3:                                 # while a hand is up, the line under the ring is about the hand
            sub, shown = (label, "robot"), grow
        else:
            shown = self._sub_a if grow < .3 else 0
        if sub[0] and (sub, k) != self._sub_key:
            self._sub_key, self._sub_img = (sub, k), self._text_image(*sub, k)
        if self._sub_img is not None and shown > .02:
            ink, shadow = self._sub_img
            h, w = ink.shape[:2]
            y, x0 = sh - h - int(12 * k), (sw - w) // 2
            box = img[y:y + h, x0:x0 + w]
            col = (150, 172, 190) if self._sub_key[0][1] != "robot" else (255, 226, 190) if self.evil.active else (240, 250, 255)
            key = (self._sub_key, round(shown, 2), col)
            if key != self._mix_key:                            # only while fading; a line that is simply up costs two 8-bit ops
                s = key[1]
                keep = (1 - shadow * s) * (1 - ink * s)
                self._mix_key = key
                self._mix = (np.repeat(keep * 255, 3, 2).astype(np.uint8), (ink * s * np.array(col, np.float32)).astype(np.uint8))
            box[:] = cv2.add(cv2.multiply(box, self._mix[0], scale=1 / 255), self._mix[1])
        if self.debug:
            for i, ln in enumerate(str(self.debug() if callable(self.debug) else self.debug).split("\n")):
                cv2.putText(img, ln, (int(12 * k), int((24 + i * 20) * k)), cv2.FONT_HERSHEY_SIMPLEX, .5 * k, (150, 200, 210), max(1, int(k)), cv2.LINE_AA)

    # ---- window

    def run(self, fps=60):
        """Open the window and run until stop(). Must be called from the main thread."""
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        os.environ.setdefault("SDL_WINDOWS_DPI_AWARENESS", "permonitorv2")     # else Windows display scaling blurs him
        import pygame
        cv2.setNumThreads(2)                        # more only steals cores from the camera and the ears
        pygame.display.init()
        pygame.display.set_caption("Neurolis")
        pygame.display.set_mode((0, 0), pygame.FULLSCREEN) if self.fullscreen else pygame.display.set_mode((W, H), pygame.RESIZABLE)
        pygame.mouse.set_visible(not self.fullscreen)
        self.running, last = True, time.perf_counter()
        self.fps = float(fps)
        try:
            while self.running:
                now = time.perf_counter()
                dt, last = now - last, now
                self.fps += (1 / max(dt, 1e-3) - self.fps) * .05
                for e in pygame.event.get():
                    if e.type == pygame.QUIT:
                        self.running = False
                    elif e.type == pygame.KEYDOWN and self.on_key:
                        self.on_key(pygame.key.name(e.key))
                self.step(dt)
                screen = pygame.display.get_surface()       # a new one after a resize
                size = screen.get_size()
                screen.blit(pygame.image.frombuffer(self.render(size), size, "RGB"), (0, 0))
                pygame.display.flip()
                time.sleep(max(0, 1 / fps - (time.perf_counter() - now)))
        finally:
            self.running = False
            pygame.display.quit()

    def stop(self):
        self.running = False
