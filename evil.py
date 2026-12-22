"""The corruption: the same robot, slowly taken over and armoured into something colder. And the way back.

Rig is a timeline. face.py asks it which mood the eyes should spring to, what colour they burn, how hard the screen
shakes, and hands it the finished glow so it can put steel underneath.
"""

import json
import math
import random
import threading
from pathlib import Path

import cv2
import numpy as np

W, H = 1024, 600
AMBER, HOT, CYAN = (255, 138, 31), (255, 210, 122), (0, 240, 255)

# timeline (seconds)
T_CREEP, T_DIE, T_SPARK, T_BUILD, T_GRIN, T_DONE = .7, 2.1, 3.3, 4.6, 7.9, 9.6
EXIT, FLY = 3.2, .62
JAW_Y = 440                     # everything of the jaw is below this line
BG = (4, 7, 17)

# plate name: (outline for the left half or the whole centre, mirrored?, lands at, flies in from (dx, dy), turn)
PLATES = [
    ("crown",  [(428, -20), (596, -20), (566, 138), (536, 200), (512, 222), (488, 200), (458, 138)], False, 4.6, (0, -330), 0),
    ("brow",   [(96, -20), (422, -20), (452, 140), (490, 212), (484, 238), (440, 226), (318, 176), (168, 152), (112, 74)], True,
     5.05, (-260, -330), -26),
    ("temple", [(-20, -20), (88, -20), (104, 78), (160, 158), (150, 262), (104, 410), (-20, 448)], True, 5.5, (-420, 0), 18),
    ("cheek",  [(156, 268), (188, 330), (318, 352), (430, 326), (474, 262), (484, 392), (396, 408), (300, 446), (196, 500),
                (112, 414)], True, 5.95, (-380, 260), 30),
    ("nose",   [(512, 230), (536, 208), (534, 262), (532, 394), (512, 404), (492, 394), (490, 262), (488, 208)], False, 6.35,
     (0, -300), 0),
    ("lip",    [(486, 400), (512, 412), (538, 400), (628, 412), (730, 432), (712, 450), (612, 470), (512, 472), (412, 470),
                (312, 454), (294, 438), (396, 412)], False, 6.65, (0, 340), 0),
    ("hinge",  [(-20, 456), (104, 418), (190, 508), (216, 620), (-20, 620)], True, 6.95, (-330, 240), -22),
    ("jaw",    [(198, 508), (290, 462), (322, 476), (424, 492), (446, 620), (224, 620)], True, 7.25, (-120, 330), 14),
    ("chin",   [(432, 494), (512, 499), (592, 494), (572, 620), (452, 620)], False, 7.6, (0, 260), 0),
]
GROOVES = {
    "brow": [[(150, 20), (180, 92), (420, 150)], [(250, -10), (270, 60), (446, 116)]],
    "crown": [[(512, -20), (512, 180)], [(470, 20), (486, 130)], [(554, 20), (538, 130)]],
    "cheek": [[(196, 372), (310, 392), (420, 366)], [(170, 420), (290, 424)]],
    "temple": [[(20, 40), (70, 180), (40, 380)], [(-10, 210), (118, 214)]],
    "jaw": [[(300, 492), (318, 612)], [(362, 500), (384, 612)]],
    "chin": [[(480, 512), (486, 612)], [(544, 512), (538, 612)]],
    "hinge": [[(40, 470), (140, 500), (160, 612)]],
}
RIVETS = {"brow": [(196, 40), (130, 40)], "temple": [(60, 30), (24, 420)], "cheek": [(180, 470), (166, 396)],
          "hinge": [(60, 560), (30, 482)], "jaw": [(248, 520)]}


S = 2                           # sculpted at twice screen size, then averaged down
M = 24                          # sculpting margin outside the screen
EYES, MOUTH = ((324, 262), (700, 262)), ((380, 474), (512, 484), (644, 472))


def _noise(rng, h, w, cell, stretch=1.0):
    n = rng.normal(0, 1, (int(h / cell) + 3, int(w / (cell * stretch)) + 3)).astype(np.float32)
    return cv2.resize(n, (w, h), interpolation=cv2.INTER_CUBIC)


def _bump(X, Y, cx, cy, rx, ry):
    """A mound mirrored onto both halves of the face."""
    return np.exp(-((np.abs(X - 512) - abs(cx - 512)) / rx) ** 2 - ((Y - cy) / ry) ** 2)


def _head(X, Y):
    """Depth of a gaunt mechanical skull filling the screen."""
    z = 300 * np.sqrt(np.clip(1 - ((X - 512) / 700) ** 2 - ((Y - 290) / 560) ** 2, .02, 1))
    d = np.abs(X - 512)
    brow = Y - (232 - (d - 30) * .30)                                     # heavy brow, angled to the nose
    z += 46 * np.exp(-((brow + 18) / 30) ** 2) * np.clip((d - 14) / 30, 0, 1) * np.clip((420 - d) / 120, 0, 1)
    z -= 74 * _bump(X, Y, 324, 268, 128, 50)
    z += 50 * _bump(X, Y, 262, 352, 118, 42)                              # cheekbones
    z -= 34 * _bump(X, Y, 330, 432, 84, 44)                               # hollow cheeks
    z += 62 * np.exp(-(d / 26) ** 2) * np.clip((Y - 150) / 90, 0, 1) * np.clip((412 - Y) / 40, 0, 1)
    z += 26 * _bump(X, Y, 512, 455, 190, 70) + 38 * _bump(X, Y, 512, 575, 84, 46) + 26 * _bump(X, Y, 300, 560, 60, 80)
    z -= 24 * _bump(X, Y, 330, 70, 90, 50)
    return z


def _light(Z, X, Y, albedo, rough):
    """Metal under low-key studio light: returns three RGB float layers (key, light from the eyes, from the mouth)."""
    gx, gy = cv2.Sobel(Z, cv2.CV_32F, 1, 0, scale=S / 8), cv2.Sobel(Z, cv2.CV_32F, 0, 1, scale=S / 8)
    nz = 1 / np.sqrt(gx * gx + gy * gy + 1)
    nx, ny = -gx * nz, -gy * nz
    rx, ry = 2 * nz * nx, 2 * nz * ny                                     # what the surface mirrors
    ramp = lambda a, lo, hi: (lambda q: q * q * (3 - 2 * q))(np.clip((a - lo) / (hi - lo), 0, 1))
    top = ramp(-ry, .10, .80) * (.55 + .45 * ramp(-ry, .95, .70))
    rim = np.exp(-((rx - .80) / .17) ** 2) + .8 * np.exp(-((rx + .84) / .14) ** 2)
    cavity = np.clip(.72 + (Z - cv2.GaussianBlur(Z, (0, 0), 13 * S)) / 46, .12, 1.15)
    vig = np.clip(1.12 - ((X - 512) / 640) ** 2 * .75 - ((Y - 300) / 430) ** 2 * .45, .16, 1)
    base = (.05 + .16 * nz ** 3) * cavity
    k = (base[..., None] * np.array([150, 168, 190], np.float32)
         + (top * 1.0 * rough * cavity)[..., None] * np.array([176, 194, 216], np.float32)
         + (rim * .75 * rough * cavity)[..., None] * np.array([120, 168, 222], np.float32))
    k *= (albedo * vig)[..., None]

    def lamp(points, lift, reach, colour):
        lum = np.zeros_like(Z)
        for px, py in points:
            pz = Z[int((py + M) * S), int((px + M) * S)] + lift
            vx, vy, vz = px - X, py - Y, pz - Z
            d2 = vx * vx + vy * vy + vz * vz
            inv = 1 / np.sqrt(d2)
            lam = np.clip((nx * vx + ny * vy + nz * vz) * inv, 0, 1)
            hz = vz * inv + 1
            half = np.clip((nx * vx * inv + ny * vy * inv + nz * hz) / np.sqrt((vx * vx + vy * vy) * inv * inv + hz * hz), 0, 1)
            lum += (lam * .55 + 1.5 * half ** 30 * rough) / (1 + d2 / reach ** 2)
        return (lum * albedo * cavity)[..., None] * np.array(colour, np.float32)
    return k, lamp(EYES, 60, 92, (300, 112, 22)), lamp(MOUTH, 34, 60, (300, 104, 18))


def _down(a):
    h, w = a.shape[0] // S, a.shape[1] // S
    return cv2.resize(a, (w, h), interpolation=cv2.INTER_AREA)


_forged, _forge_lock = None, threading.Lock()


def forge():
    """Sculpt and light everything once (a second or two; listen.py does it in the background at start-up).

    Returns plates [(name, side, land, from, turn, (key, eye, mouth) layers, alpha, hot seam, x, y)], the machinery
    underneath as (key, eye, mouth), and the infection map: when each pixel falls, 0..255.
    """
    global _forged
    with _forge_lock:
        if _forged is None:
            _forged = _load() or _sculpt()
        return _forged


BAKED = Path(__file__).with_name("assets") / "evil_plates.npz"


def _load():
    try:
        with np.load(BAKED) as z:
            meta = json.loads(str(z["meta"]))
            return ([(n, side, land, tuple(src), turn, tuple(z[f"p{i}"][..., j:j + 3].copy() for j in (0, 3, 6)),
                      z[f"p{i}"][..., 9].astype(np.float32) / 255, z[f"p{i}"][..., 10].copy(), x, y)
                     for i, (n, side, land, src, turn, x, y) in enumerate(meta)],
                    [z["under"][..., j:j + 3].copy() for j in (0, 3, 6)], z["fall"], z["veins"])
    except (OSError, KeyError, ValueError):
        return None                                                       # not baked yet: sculpt it now


def bake():
    """Save the sculpted armour so the Pi only has to load it. Run `python evil.py` after changing any plate."""
    plates, under, fall, veins = _sculpt()
    np.savez_compressed(BAKED, under=np.dstack(under), fall=fall, veins=veins,
                        meta=json.dumps([[p[0], int(p[1]), float(p[2]), list(p[3]), p[4], int(p[8]), int(p[9])] for p in plates]),
                        **{f"p{i}": np.dstack([*p[5], (p[6] * 255).astype(np.uint8), p[7]]) for i, p in enumerate(plates)})


def _sculpt():
    rng = np.random.default_rng(11)
    h, w = (H + 2 * M) * S, (W + 2 * M) * S
    Y, X = np.mgrid[0:h, 0:w].astype(np.float32) / S - M
    px = lambda pts: np.round((np.array(pts, np.float32) + M) * S * 16).astype(np.int32)[None]
    flip = lambda pts: [(W - a, b) for a, b in pts]
    skull = _head(X, Y).astype(np.float32)

    # armour
    Z = skull.copy()
    masks, seams, bolts = [], np.zeros((h, w), np.uint8), np.zeros((h, w), np.float32)
    for name, pts, mirrored, land, src, turn in PLATES:
        for side in range(2 if mirrored else 1):
            m = np.zeros((h, w), np.uint8)
            cv2.fillPoly(m, px(flip(pts) if side else pts), 255, cv2.LINE_AA, 4)
            d = cv2.distanceTransform((m > 127).astype(np.uint8), cv2.DIST_L2, 5) / S
            Z += (5.5 * (1 - np.exp(-d / 2.2)) + 5 * (1 - np.exp(-d / 12))) * (d > 0)
            masks.append((name, side, land + .14 * side, (-src[0], src[1]) if side else src, -turn if side else turn, m, d))
        for side in range(2 if mirrored else 1):
            for g in GROOVES.get(name, []):
                cv2.polylines(seams, px(flip(g) if side else g), False, 255, int(1.6 * S), cv2.LINE_AA, 4)
            for bx, by in RIVETS.get(name, []):
                r = np.hypot(X - (W - bx if side else bx), Y - by)
                bolts += np.where(r < 4.5, 1.6 * np.sqrt(np.clip(1 - (r / 4.5) ** 2, 0, 1)), 0) - 1.6 * np.exp(-((r - 6.4) / 1.2) ** 2)
    seam = cv2.GaussianBlur(seams, (0, 0), .8).astype(np.float32) / 255
    Z += bolts - 3.2 * seam + .9 * _noise(rng, h, w, 90) + .012 * _noise(rng, h, w, 5)       # hammered, not moulded
    Z = cv2.GaussianBlur(Z, (0, 0), 1.0) + .014 * _noise(rng, h, w, 2, 40)
    grime = np.clip(.92 + .13 * _noise(rng, h, w, 110) + .05 * _noise(rng, h, w, 14), .45, 1.15)
    wear = np.clip(.88 + .09 * _noise(rng, h, w, 2, 40) + .12 * _noise(rng, h, w, 60), .35, 1.3)
    scratch = np.zeros((h, w), np.uint8)
    for _ in range(190):
        a, b, th, ln = rng.uniform(0, w), rng.uniform(0, h), rng.normal(.35, .5), rng.exponential(34) * S
        cv2.line(scratch, (int(a), int(b)), (int(a + ln * math.cos(th)), int(b + ln * math.sin(th))), int(rng.integers(40, 170)), 1,
                 cv2.LINE_AA)
    wear += scratch.astype(np.float32) / 255 * .9
    edge = np.zeros((h, w), np.float32)
    for *_, d in masks:
        edge += np.where(d > 0, np.exp(-d / 3.5), 0)
    albedo = grime * (1 - .55 * seam) * (1 - .35 * edge)
    layers = [np.clip(a, 0, 255).astype(np.uint8) for a in _light(Z, X, Y, albedo, wear)]
    small = [_down(a) for a in layers]

    plates = []
    for name, side, land, src, turn, m, d in masks:
        ys, xs = np.where(_down(m) > 0)
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        box = (slice(y0, y1), slice(x0, x1))
        hot = _down(np.where(d > 0, 255 * np.exp(-d / 3.2), 0).astype(np.uint8))
        plates.append((name, side, land, src, turn, tuple(a[box].copy() for a in small), _down(m)[box].astype(np.float32) / 255,
                       hot[box].copy(), x0 - M, y0 - M))
    plates.sort(key=lambda p: p[2])

    # the machinery he turns out to have been hiding
    Z = skull - 34
    for _ in range(420):                                                  # blocks and vents
        a, b, bw, bh = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(9, 64) * S, rng.uniform(6, 26) * S
        blk = (slice(int(b), int(b + bh)), slice(int(a), int(a + bw)))
        Z[blk] += rng.uniform(-7, 9)
        if rng.random() < .3:
            Z[blk[0], int(a):int(a + bw):5 * S] -= 5
    for _ in range(26):                                                   # cables, running towards the eyes
        a = np.array([rng.choice((-20, W + 20)), rng.uniform(-20, H + 20)])
        b = np.array(EYES[int(a[0] > 512)]) + rng.normal(0, 60, 2)
        c = (a + b) / 2 + rng.normal(0, 90, 2)
        t = np.linspace(0, 1, 40)[:, None]
        line = (1 - t) ** 2 * a + 2 * t * (1 - t) * c + t * t * b
        tube, r = np.zeros((h, w), np.uint8), rng.uniform(2.5, 6)
        cv2.polylines(tube, px(line), False, 255, int(2 * r * S), cv2.LINE_AA, 4)
        dd = cv2.distanceTransform((tube > 127).astype(np.uint8), cv2.DIST_L2, 3) / S
        Z = np.where(dd > 0, skull - 26 + np.sqrt(np.clip(r * r - (r - dd) ** 2, 0, None)) * 1.6, Z)
    for ex, ey in EYES:                                                   # the housing each eye sits in
        q = np.sqrt(((X - ex) / 1.55) ** 2 + (Y - ey) ** 2)
        Z = np.where(q < 92, skull - 40 + 12 * np.exp(-((q - 80) / 6) ** 2) + 5 * np.exp(-((q - 66) / 3) ** 2), Z)
    Z = cv2.GaussianBlur(Z.astype(np.float32), (0, 0), 1.1)
    under = _light(Z, X, Y, np.clip(grime * .55, 0, 1), wear * .8)
    under = [_down(np.clip(a, 0, 255).astype(np.uint8))[M:M + H, M:M + W].copy() for a in under]

    # infection: from the edges inwards, racing along veins
    yy, xx = np.mgrid[0:H // 2, 0:W // 2].astype(np.float32) * 2
    far = 1 - np.clip(np.minimum(np.hypot((xx - 324) / 420, (yy - 262) / 330), np.hypot((xx - 700) / 420, (yy - 262) / 330)), 0, 1)
    vein = sum(np.abs(_noise(rng, H // 2, W // 2, c)) * k for c, k in ((62, .50), (26, .30), (11, .16)))
    fall = far * .70 + np.clip(vein, 0, 1) ** .7 * .42
    fall = (fall - fall.min()) / (fall.max() - fall.min())
    veins = np.exp(-(np.abs(_noise(rng, H // 2, W // 2, 40)) / .045) ** 2) + .7 * np.exp(-(np.abs(_noise(rng, H // 2, W // 2, 17)) / .06) ** 2)
    return plates, under, (fall * 255).astype(np.uint8), np.clip(veins * 255, 0, 255).astype(np.uint8)


def _smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def _box(x, y, w, h, img):
    a, b, c, d = max(0, x), max(0, y), min(img.shape[1], x + w), min(img.shape[0], y + h)
    return None if c <= a or d <= b else (slice(b, d), slice(a, c)), (slice(b - y, d - y), slice(a - x, c - x))


def _paste(img, src, al, x, y):
    dst, sl = _box(x, y, al.shape[1], al.shape[0], img)
    if dst:
        roi, k = img[dst], al[sl]
        if img.ndim == 3:
            k = cv2.merge((k, k, k))
        roi[:] = roi + (src[sl].astype(np.float32) - roi) * k


def _paste_add(img, gray, x, y, colour):
    dst, sl = _box(x, y, gray.shape[1], gray.shape[0], img)
    if dst:
        g = gray[sl]
        img[dst] = cv2.add(img[dst], cv2.merge([cv2.convertScaleAbs(g, alpha=c / 255) for c in colour]))


def _amber_lut():
    xs = np.arange(256)
    return np.stack([np.interp(xs, (0, 120, 255), c) for c in ((0, 190, 255), (0, 66, 200), (0, 10, 110))], 1).astype(np.uint8).reshape(256, 1, 3)


class Rig:
    def __init__(self, sound):
        self.sound = sound
        self.active = self.armor_on = self._done = False
        self._t0 = self._exit = self._cb = None
        self._from = 0.0
        self._played, self._landed = set(), 0
        self._shake_t, self._shake_a = -9.0, 0.0
        self._sparks, self._stat, self._power = [], None, 0.0
        self.rnd = random.Random(7)
        self._bgimg = np.full((H, W, 3), BG, np.uint8)
        self._amber = _amber_lut()
        self._grain = None

    # ---- control

    @property
    def assembled(self):
        return self.active and self._exit is None and self._done

    def start(self, t, on_done=None):
        if self.active:
            return
        self._plates, self._under, self._fall, self._veins = forge()
        self.active, self._t0, self._exit, self._cb, self._done = True, t, None, on_done, False
        self._played, self._landed, self._sparks = set(), 0, []
        self._strip()
        self.sound("evil_glitch")

    def _strip(self):
        """Back to bare machinery: three light layers for the fixed parts, three for the moving jaw."""
        self._stat = [a.copy() for a in self._under]
        self._low = [np.zeros((H - JAW_Y, W, 3), np.uint8) for _ in range(3)]
        self._lowm = np.zeros((H - JAW_Y, W), np.uint8)

    def stop(self, t, on_done=None):
        if not self.active:
            if on_done:
                on_done()
            return
        if self._exit is not None:
            return
        self._from = min(t - self._t0, T_DONE)
        self._exit, self._cb, self._done = t, on_done, False
        self.sound("evil_exit")
        self._jolt(t, 22)

    def _jolt(self, t, a):
        self._shake_t, self._shake_a = t, a

    def update(self, t):
        if not self.active:
            return
        if self._exit is not None:
            if t - self._exit > EXIT:
                self.active = self.armor_on = False
                self._finish()
            return
        s = t - self._t0
        for at, name in ((T_CREEP, "infect"), (T_DIE, "power_down"), (T_SPARK, "ember"), (T_SPARK + .55, "ember"),
                         (T_BUILD - .6, "grind"), (T_BUILD + 1.4, "servo"), (T_GRIN, "growl")):
            if s >= at and at not in self._played:
                self._played.add(at)
                self.sound(name)
                if name == "ember":
                    self._jolt(t, 6)
        self.armor_on = s >= T_CREEP
        while self._landed < len(self._plates) and s >= self._plates[self._landed][2]:
            p = self._plates[self._landed]
            self._landed += 1
            self._bolt_on(p)
            self._jolt(t, 13 if p[1] == 0 else 8)
            self.sound("clank" if p[1] == 0 else "clank2")
            h, w = p[6].shape
            for _ in range(14):
                self._sparks.append([p[8] + self.rnd.uniform(.05, .95) * w, p[9] + self.rnd.uniform(.1, .95) * h,
                                     self.rnd.gauss(0, 260), self.rnd.uniform(-420, 80), t, self.rnd.uniform(.3, .75)])
        if s >= T_DONE and not self._done:
            self._done = True
            self._finish()

    def _finish(self):
        cb, self._cb = self._cb, None
        if cb:
            cb()

    # ---- what the face asks for

    def corruption(self, t):
        if not self.active:
            return 0.0
        if self._exit is not None:
            return 1 - _smooth((t - self._exit - 1.4) / .5)
        return _smooth((t - self._t0 - T_DIE) / 1.0)

    def slam(self, t):
        return self.active and self._exit is None and T_SPARK < t - self._t0 < T_SPARK + .8

    def mood(self, t):
        if self._exit is not None:
            s = t - self._exit
            return "evil" if s < .5 else "dead" if s < 1.4 else "dizzy"
        s = t - self._t0
        if s < T_DIE:                             # fights it: his own faces, misfiring
            return ("surprised", "confused", "sad", "surprised", "dizzy", "sad", "error", "sad")[min(7, int(s / T_DIE * 8))]
        return "dead" if s < T_SPARK + .1 else "evil"

    def tint(self, t, col, power):
        """Colour and brightness of everything that glows."""
        col, power = self._tint(t, col)
        self._power = power
        return col, power

    def _tint(self, t, col):
        if self._exit is not None:
            s = t - self._exit
            if s < .5:
                return AMBER, 1.0 if int(s * 24) % 3 else .3
            if s < 1.4:
                return (120, 130, 140), .16
            k = _smooth((s - 1.4) / .6)
            return CYAN, k * (.45 if s < 2.2 and int(s * 19) % 5 == 0 else 1.0)
        s = t - self._t0
        if s < T_DIE:
            bad = int(s * 14) in (7, 12, 13, 18, 20, 23, 24, 26, 27, 29)
            dim = math.sin(s * 61) + math.sin(s * 37 + 1) > 1.75 - s * .3
            return (AMBER if bad else CYAN), .22 if dim else 1.0
        if s < T_SPARK:                           # drains
            k = _smooth((s - T_DIE) / .9)
            return tuple(np.array(CYAN) * (1 - k) + np.array((60, 74, 84)) * k), max(.07, 1 - k)
        k = s - T_SPARK                           # catches like a coal: flare, die, flare, hold
        burn = max(math.exp(-((k - .10) / .09) ** 2), .8 * math.exp(-((k - .60) / .11) ** 2), _smooth((k - .95) / 1.3))
        flicker = .05 * math.sin(t * 2.2) + .03 * math.sin(t * 13.7) * math.sin(t * 3.1)
        return AMBER, max(.05, burn + flicker * burn)

    def shake(self, t):
        if not self.active:
            return 0.0, 0.0
        d = t - self._shake_t
        a = self._shake_a * math.exp(-d * 10)
        s = t - self._t0
        if self._exit is None and s < T_DIE:
            a = max(a, 6 if int(s * 13) % 4 == 0 else 0)
        if a < .4:
            return 0.0, 0.0
        return a * math.sin(d * 97 + self._shake_t), a * math.cos(d * 83)

    def _grin(self, t):
        if not self.active:
            return 0.0
        if self._exit is not None:
            return 0.0 if self._from < T_GRIN or t - self._exit > .3 else 1.0
        return _smooth((t - self._t0 - T_GRIN) / 1.5)

    def draw_mouth(self, view, t, level):
        """One thin cut of furnace light, barely hooked at one corner. His voice tears it open, unevenly, like a bad signal."""
        k = self._grin(t)
        if k <= .01:
            return
        u = np.linspace(0, 1, 90)
        u = u[u <= min(1.0, k * 1.1)]
        if len(u) < 3:
            return
        jx, jy = self.shake(t)
        x = 344 + 344 * u + jx
        y = 468 + 7 * np.sin(u * math.pi) - 13 * k * u ** 7 + jy
        noise = np.random.default_rng(int(t * 24)).random(len(u))
        o = np.sin(np.clip(u, .02, .98) * math.pi) ** .8 * (.8 + 1.6 * k + 30 * level * noise ** 2)
        q = np.round(np.vstack([np.stack([x, y - o * .5], 1), np.stack([x, y + o], 1)[::-1]]) * 16).astype(np.int32)[None]
        cv2.fillPoly(view, q, int(120 + 80 * level), cv2.LINE_AA, 4)
        mid = np.round(np.stack([x, y], 1) * 16).astype(np.int32)[None]
        cv2.polylines(view, mid, False, int(215 + 35 * level), 2, cv2.LINE_AA, 4)

    # ---- pixels

    def _bolt_on(self, p):
        layers, al, x, y = p[5], p[6], p[8], p[9]
        if p[0] in ("jaw", "chin"):
            for dst, src in zip(self._low, layers):
                _paste(dst, src, al, x, y - JAW_Y)
            full = np.zeros((H - JAW_Y, W), np.uint8)
            _paste(full, np.full(al.shape, 255, np.uint8), al, x, y - JAW_Y)
            self._lowm |= (full > 127).astype(np.uint8)
        else:
            for dst, src in zip(self._stat, layers):
                _paste(dst, src, al, x, y)

    def compose(self, glow, t, level, jolt):
        """Everything solid, lit by the glow it sits under."""
        gone = self._exit is not None
        s = t - self._t0
        e = t - self._exit if gone else 0.0
        if gone and e > .30 and self._landed:
            self._landed = 0
            self._strip()                                              # from here the plates are flying, not fixed
        jx, jy = int(jolt[0]), int(jolt[1])
        power = self._power
        front = 1.35 * (1 - _smooth((e - .45) / .95)) if gone else 1.35 * _smooth((s - T_CREEP) / (T_SPARK + .5 - T_CREEP)) ** 1.25
        if gone and self._from < T_SPARK + .5:
            front = min(front, 1.35 * _smooth((self._from - T_CREEP) / (T_SPARK + .5 - T_CREEP)) ** 1.25)
        key = 1.0 if gone else .45 + .55 * _smooth((s - T_BUILD) / 2.5)
        eye, mouth = power * 1.05, self._grin(t) * (.45 + 1.1 * level)
        mix = lambda a: cv2.addWeighted(cv2.addWeighted(a[0], key, a[1], eye, 0), 1, a[2], mouth, 0)

        img = mix(self._stat)
        if self._lowm.any():
            jaw = int(17 * level + (3 * self._grin(t)))
            n = H - JAW_Y - jaw
            cv2.copyTo(mix([a[:n] for a in self._low]), self._lowm[:n], img[JAW_Y + jaw:])
        if jx or jy:
            img = np.roll(img, (jy, jx), (0, 1))
        for i, p in enumerate(self._plates):
            if gone:                                                   # blown off
                if self._from >= p[2]:
                    a = max(0.0, e - .30 - .02 * i)
                    if e > .30 and a < 1.0:
                        self._fly(img, p, mix, p[3][0] * 2.4 * a + jx, p[3][1] * 1.1 * a + 1000 * a * a + jy, p[4] * 4 * a)
                continue
            a = s - p[2]
            if -FLY < a < 0:                                           # glides in, hangs a hand's width off, slams
                u = (a + FLY) / FLY
                k = 1 - _smooth(u / .72) * .93 if u < .80 else .07 * (1 - ((u - .80) / .20) ** 3)
                self._fly(img, p, mix, p[3][0] * k, p[3][1] * k, p[4] * k)
            elif 0 <= a < 1.8:                                         # the weld cools: white, amber, dull red
                h = math.exp(-a * 2.6)
                _paste_add(img, p[7], p[8] + jx, p[9] + jy, (255 * h, 175 * h ** 1.7, 95 * h ** 3))

        if front < 1.33:
            idx = np.arange(256) / 255
            d = front - idx
            mask = cv2.resize(cv2.LUT(self._fall, (np.clip(d / .03 + .5, 0, 1) * 255).astype(np.uint8)), (W, H))
            m3 = cv2.merge((mask, mask, mask))
            img = cv2.add(cv2.multiply(img, m3, scale=1 / 255), cv2.multiply(self._bgimg, 255 - m3, scale=1 / 255))
        life = 1 - _smooth((s - T_BUILD) / 1.5) if not gone else 1
        if life > .02 and front > .05:
            idx = np.arange(256) / 255
            d = front - idx
            edge = np.exp(-((d - .008) / .013) ** 2)
            veins = (d > 0) * (.30 + .70 * np.exp(-d / .22)) * (.8 + .2 * math.sin(t * 7))
            heat = cv2.max(cv2.LUT(self._fall, (edge * 235 * life).astype(np.uint8)),
                           cv2.multiply(cv2.LUT(self._fall, (veins * 215 * life).astype(np.uint8)), self._veins, scale=1 / 255))
            soft = cv2.GaussianBlur(cv2.resize(heat, (W // 8, H // 8), interpolation=cv2.INTER_AREA), (0, 0), 2.2)
            heat = cv2.max(cv2.resize(heat, (W, H)), cv2.resize(soft, (W, H)))
            img = cv2.add(img, cv2.applyColorMap(heat, self._amber))
        img = cv2.add(img, glow)

        for q in self._sparks:
            a = t - q[4]
            if a > q[5]:
                continue
            x, y = q[0] + q[2] * a, q[1] + q[3] * a + 620 * a * a
            vx, vy = q[2] * .022, (q[3] + 1240 * a) * .022
            f = 1 - a / q[5]
            cv2.line(img, (int(x), int(y)), (int(x - vx), int(y - vy)), (int(255 * f), int(190 * f * f), int(90 * f ** 3)), 1 + (f > .6),
                     cv2.LINE_AA)
        self._sparks = [q for q in self._sparks if t - q[4] <= q[5]]
        if not gone and s > T_BUILD:                                   # embers drift up in front of him from then on
            rise = _smooth((s - T_BUILD) / 2)
            for i in range(26):
                a = (t * (.09 + .012 * (i % 7)) + i * .381) % 1
                x = (i * 197.3 + 40 * math.sin(t * .7 + i * 2)) % W
                f = rise * math.sin(a * math.pi) * (.5 + .5 * math.sin(t * 6 + i * 5))
                if f > .05:
                    cv2.circle(img, (int(x * 16), int((H * (1.02 - a)) * 16)), 16 + 8 * (i % 3), (int(255 * f), int(130 * f), int(36 * f)), -1,
                               cv2.LINE_AA, 4)
        return img

    @staticmethod
    def _fly(img, p, mix, dx, dy, turn):
        rgb, al = mix(p[5]), p[6]
        h, w = al.shape
        if abs(turn) > .3:
            M_ = cv2.getRotationMatrix2D((w / 2, h / 2), -turn, 1)
            rgb, al = cv2.warpAffine(rgb, M_, (w, h)), cv2.warpAffine(al, M_, (w, h))
        _paste(img, rgb, al, int(p[8] + dx), int(p[9] + dy))

    def glitch(self, img, t):
        """A hijacked signal for as long as he is here: never left behind on a normal face."""
        s = t - self._t0 if self._exit is None else 0
        e = t - self._exit if self._exit is not None else 9
        if self._exit is None and s < T_DIE:
            amt = .3 + s / T_DIE
        elif self._exit is None and s < T_SPARK:
            amt = .25
        elif self._exit is None:
            return self._haunt(img, t)
        elif e < 1.4:
            amt = 1.1 - e * .6
        else:
            return img
        r = random.Random(int(t * 22))
        return img if r.random() > amt * .75 else self._tear(img, r, amt)

    def _haunt(self, img, t):
        """Assembled: scanlines, fringing and grain all the time, and every second or so the picture breaks."""
        img = img.copy()
        img[:, 2:, 0] = img[:, :-2, 0].copy()
        img[:, :-2, 2] = img[:, 2:, 2].copy()
        img[::3] = cv2.convertScaleAbs(img[::3], alpha=.66)
        if self._grain is None:
            self._grain = cv2.merge([np.random.default_rng(3).integers(0, 22, (H, W), np.uint8)] * 3)
        r = random.Random(int(t * 30))
        img = cv2.add(img, np.roll(self._grain, (r.randrange(H), r.randrange(W)), (0, 1)))
        slot = random.Random(int(t / 1.3))                    # when this stretch of time breaks, and how badly
        start, length, amt = slot.uniform(0, .9), slot.uniform(.08, .35), slot.choice((.35, .5, .7, 1.2))
        if not start < t % 1.3 < start + length:
            return img
        img = self._tear(img, r, amt)
        for _ in range(int(6 * amt)):                          # blocks of the picture stamped in the wrong place
            h, w = r.randrange(8, 60), r.randrange(60, 360)
            y, x = r.randrange(H - h), r.randrange(W - w)
            img[y:y + h, x:x + w] = img[r.randrange(H - h), :w] if r.random() < .5 else img[y:y + h, x:x + w, ::-1] // 2
        if amt > 1:                                            # the big ones lose vertical hold
            img = np.roll(img, r.randrange(-70, 70), 0)
        return img

    @staticmethod
    def _tear(img, r, amt):
        img = img.copy()
        dx = int(4 + 12 * amt * r.random())
        img[:, dx:, 0] = img[:, :-dx, 0].copy()
        img[:, :-dx, 2] = img[:, dx:, 2].copy()
        for _ in range(int(2 + 7 * amt)):
            y, h = r.randrange(0, H - 60), r.randrange(4, 52)
            img[y:y + h] = np.roll(img[y:y + h], r.randrange(-90, 90), 1)
        return img


if __name__ == "__main__":
    bake()
    print(f"baked {BAKED} ({BAKED.stat().st_size / 1e6:.1f} MB)")
