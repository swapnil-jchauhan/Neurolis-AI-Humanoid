"""Neurolis' eyes: one camera shared by hand gestures, face tracking, games and the brain."""

import sys
import threading
import time
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from gesture_sentry import GestureSentry, count_extended_fingers

HERE = Path(__file__).parent


class Vision:
    def __init__(self, enabled=True):
        self.running = enabled
        self._frame, self._frame_t = None, 0.0
        self.face = None                    # (x -1..1 as seen on his screen, y -1..1, size 0..1 of the frame width)
        self.facing = 0.0                   # how squarely the visitor faces him, 0..1
        self.face_t = self.face_since = 0.0
        self.sentry = None
        if enabled:
            threading.Thread(target=self._camera, daemon=True, name="Camera").start()
            threading.Thread(target=self._faces, daemon=True, name="Faces").start()

    # ---- camera

    def _camera(self):
        told = False
        while self.running:
            cap = None
            for i in range(3):
                cap = cv2.VideoCapture(i, cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_V4L2)
                if cap.isOpened() and cap.read()[0]:
                    break
                cap.release()
                cap = None
            if cap is None:
                if not told:
                    print("[Vision] No camera. Gestures and games are off until one is plugged in.")
                    told = True
                time.sleep(5)
                continue
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_FPS, 30)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            print("[Vision] Camera ready.")
            misses, told = 0, False
            while self.running and misses < 30:
                ok, f = cap.read()
                if ok:
                    self._frame, self._frame_t, misses = f, time.monotonic(), 0
                    time.sleep(.02)
                else:
                    misses += 1
                    time.sleep(.05)
            cap.release()

    @property
    def alive(self):
        return time.monotonic() - self._frame_t < 1.5

    def frame(self):
        return self._frame if self.alive else None

    def jpeg(self):
        f = self.frame()
        return cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 82])[1].tobytes() if f is not None else None

    # ---- faces

    def _faces(self):
        try:
            net = cv2.FaceDetectorYN.create(str(HERE / "assets/vision/face_detection_yunet_2023mar.onnx"), "", (320, 240), .72)
        except cv2.error as e:
            print(f"[Vision] Face tracking off: {e}")
            return
        seen = 0.0
        while self.running:
            f = self.frame()
            if f is None or self._frame_t == seen:
                time.sleep(.05)
                continue
            seen = self._frame_t
            h = int(320 * f.shape[0] / f.shape[1])
            net.setInputSize((320, h))
            found = net.detect(cv2.resize(f, (320, h)))[1]
            now = time.monotonic()
            if found is not None:
                b = max(found, key=lambda r: r[2] * r[3])
                if b[2] > 19:                       # nearer than about three metres
                    if now - self.face_t > 1.5:
                        self.face_since = now
                    # the camera looks out of the screen, so its left is his right
                    self.face = (-((b[0] + b[2] / 2) / 160 - 1), (b[1] + b[3] * .45) / (h / 2) - 1, b[2] / 320)
                    eyes, nose = (b[4] + b[6]) / 2, b[8]
                    self.facing = float(np.clip(1 - abs(nose - eyes) / (abs(b[4] - b[6]) + 1e-3) * 2.2, 0, 1))
                    self.face_t = now
            time.sleep(.10)

    def someone(self, grace=1.2):
        """True/False: is a visitor's face in front of him? None without a working camera."""
        if not self.alive:
            return None
        return time.monotonic() - self.face_t < grace

    # ---- hands

    def watch_hands(self, on_palm, on_fist, asleep):
        self.sentry = GestureSentry(on_palm_wake=on_palm, on_fist_standby=on_fist, get_frame_fn=self.frame, is_standby_fn=asleep)
        self.sentry.start()

    def gesture(self):
        """('palm' | 'fist' | None, how far through the hold 0..1)"""
        if not self.sentry or not self.sentry.is_alive():
            return None, 0.0
        g, p = self.sentry.get_feedback()
        return {"OPEN_PALM": "palm", "CLOSED_FIST": "fist"}.get(g), p

    def hand_in_view(self):
        return bool(self.sentry) and time.monotonic() - self.sentry.hand_seen_at < .4

    def palm_raised(self):
        return bool(self.sentry and self.sentry.is_alive() and self.sentry.is_palm_raised())

    def read_throw(self, seconds=1.3):
        """Watch the visitor's hand and vote: 'rock', 'paper', 'scissors' or None."""
        votes, until = Counter(), time.monotonic() + seconds
        while time.monotonic() < until:
            f = self.frame()
            hand = self.sentry.hand(f) if self.sentry and f is not None else None
            if hand:
                name, marks = hand
                n = count_extended_fingers(marks)
                votes["scissors" if name == "Victory" or n == 2 else "rock" if name == "Closed_Fist" or n <= 1 else "paper"] += 1
            time.sleep(.06)
        return votes.most_common(1)[0][0] if votes else None

    def close(self):
        self.running = False
        if self.sentry:
            self.sentry.stop()
