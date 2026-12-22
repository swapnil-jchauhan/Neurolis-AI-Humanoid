"""
Project Neurolis - Vision Gesture Sentry Engine (gesture_sentry.py)
Autonomous hands-free Human-Robot Interaction (HRI) via Google MediaPipe Tasks.

Architecture:
- Recognizes ✋ Open Palm and ✊ Closed Fist gestures via MediaPipe GestureRecognizer.
- Hybrid detection: uses neural classifier and landmark geometry (fingertip-to-wrist distance).
- State Isolation:
  * In STANDBY: Only an Open Palm held for PALM_HOLD wakes the robot. Fist is ignored.
  * In ACTIVE: Only a Closed Fist held for FIST_HOLD triggers standby kill switch. Palm is ignored.
- Exposes real-time feedback (gesture_name, hold_progress_0_to_1) for screen UI progress HUD.
"""

import os
import time
import math
import threading
import sys
import contextlib
from pathlib import Path
from typing import Callable, Optional, Tuple

import numpy as np
import cv2

@contextlib.contextmanager
def _suppress_c_stderr():
    """Suppresses abseil/TensorFlow C++ stderr logging during MediaPipe initialization."""
    try:
        null_fd = os.open(os.devnull, os.O_RDWR)
        old_stderr = os.dup(2)
        os.dup2(null_fd, 2)
        try:
            yield
        finally:
            os.dup2(old_stderr, 2)
            os.close(null_fd)
            os.close(old_stderr)
    except Exception:
        yield

try:
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision as mp_vision
    MEDIAPIPE_AVAILABLE = True
except ImportError:
    MEDIAPIPE_AVAILABLE = False
    mp = None
    mp_python = None
    mp_vision = None


def count_extended_fingers(landmarks) -> int:
    """
    Computes count of extended non-thumb fingers (index, middle, ring, pinky)
    by comparing fingertip distance to wrist vs PIP knuckle distance to wrist.
    """
    if not landmarks or len(landmarks) < 21:
        return 0

    wrist = landmarks[0]
    finger_tips = [8, 12, 16, 20]   # Index, Middle, Ring, Pinky
    finger_pips = [6, 10, 14, 18]   # PIP joints

    extended_count = 0
    for tip_idx, pip_idx in zip(finger_tips, finger_pips):
        tip = landmarks[tip_idx]
        pip = landmarks[pip_idx]
        d_tip = math.hypot(tip.x - wrist.x, tip.y - wrist.y)
        d_pip = math.hypot(pip.x - wrist.x, pip.y - wrist.y)
        if d_tip > d_pip * 1.10:
            extended_count += 1

    return extended_count


def analyze_hand_geometry(landmarks) -> Tuple[int, int, bool, bool]:
    """
    Analyzes hand landmarks geometry with knuckle-curl verification for lighting invariance.
    Returns: (extended_fingers_count, curled_fingers_count, is_palm_geometry, is_fist_geometry)
    """
    if not landmarks or len(landmarks) < 21:
        return 0, 0, False, False

    wrist = landmarks[0]
    finger_tips = [8, 12, 16, 20]   # Index, Middle, Ring, Pinky
    finger_pips = [6, 10, 14, 18]   # PIP joints
    finger_mcps = [5, 9, 13, 17]   # MCP knuckles

    extended = 0
    curled = 0

    for tip_idx, pip_idx, mcp_idx in zip(finger_tips, finger_pips, finger_mcps):
        tip = landmarks[tip_idx]
        pip = landmarks[pip_idx]
        mcp = landmarks[mcp_idx]

        d_tip_wrist = math.hypot(tip.x - wrist.x, tip.y - wrist.y)
        d_pip_wrist = math.hypot(pip.x - wrist.x, pip.y - wrist.y)
        d_mcp_wrist = math.hypot(mcp.x - wrist.x, mcp.y - wrist.y)
        d_tip_mcp = math.hypot(tip.x - mcp.x, tip.y - mcp.y)

        # Extended finger: fingertip extends distinctly beyond PIP joint
        if d_tip_wrist > d_pip_wrist * 1.12:
            extended += 1

        # Curled finger: fingertip is tucked near MCP base or closer to wrist than PIP
        if d_tip_mcp < d_mcp_wrist * 0.70 or d_tip_wrist < d_pip_wrist * 1.02:
            curled += 1

    # Fist geometry: at least 3 of 4 fingers curled inward, at most 1 extended
    is_fist_geom = (curled >= 3 and extended <= 1)

    # Palm geometry: all 4 fingers extended, zero fingers curled inward
    is_palm_geom = (extended >= 4 and curled == 0)

    return extended, curled, is_palm_geom, is_fist_geom


class GestureSentry:
    """
    High-performance background vision thread analyzing camera frames for 
    held Open Palm (wake) and Closed Fist (standby) gestures.
    """

    PALM_HOLD, FIST_HOLD = 1.5, 2.0  # seconds

    def __init__(
        self,
        model_path: Optional[str] = None,
        on_palm_wake: Optional[Callable[[], None]] = None,
        on_fist_standby: Optional[Callable[[], None]] = None,
        get_frame_fn: Optional[Callable[[], Optional[cv2.Mat]]] = None,
        is_standby_fn: Optional[Callable[[], bool]] = None,
    ):
        self.on_palm_wake = on_palm_wake
        self.on_fist_standby = on_fist_standby
        self.get_frame_fn = get_frame_fn
        self.is_standby_fn = is_standby_fn or (lambda: True)

        if model_path is None:
            base_dir = Path(__file__).resolve().parent
            model_path = str(base_dir / "gesture_recognizer.task")
        self.model_path = model_path

        self.recognizer = None
        self._clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
        self._use = threading.Lock()  # the recognizer is shared with the games
        self._init_recognizer()

        # Threading and control
        self.running = False
        self._thread: Optional[threading.Thread] = None
        self.lock = threading.Lock()

        # Hold tracking state
        self.progress: float = 0.0
        self._wanted: Optional[str] = None
        self._fired: bool = False
        self._last_detected_gesture: Optional[str] = None
        self.hand_seen_at: float = 0.0  # any hand at all, whatever it is doing

        # Raise-hand-to-talk (loud rooms): when was an open palm last seen while he is awake
        self._palm_raised_seen: float = 0.0
        self._last_eval_time: float = 0.0

    def _init_recognizer(self):
        """Initializes the MediaPipe Tasks GestureRecognizer engine."""
        if not MEDIAPIPE_AVAILABLE:
            print("[GestureSentry] MediaPipe is not installed. Gesture detection disabled.")
            return

        if not Path(self.model_path).exists():
            print(f"[GestureSentry] Model asset not found at: {self.model_path}")
            return

        with _suppress_c_stderr():
            try:
                base_options = mp_python.BaseOptions(model_asset_path=self.model_path)
                options = mp_vision.GestureRecognizerOptions(
                    base_options=base_options,
                    running_mode=mp_vision.RunningMode.IMAGE,
                    num_hands=2,
                    min_hand_detection_confidence=0.45,
                    min_hand_presence_confidence=0.45,
                    min_tracking_confidence=0.45,
                )
                self.recognizer = mp_vision.GestureRecognizer.create_from_options(options)
                # Warm-up dry run to trigger one-time MediaPipe graph initialization silently
                dummy = np.zeros((360, 480, 3), dtype=np.uint8)
                mp_dummy = mp.Image(image_format=mp.ImageFormat.SRGB, data=dummy)
                self.recognizer.recognize(mp_dummy)
            except Exception as e:
                self.recognizer, self._why = None, e

        if self.recognizer is not None:
            print("[GestureSentry] MediaPipe Gesture Recognizer initialized successfully.")
        else:
            print(f"[GestureSentry] Gestures are OFF, he cannot be woken by hand: {type(self._why).__name__}: {str(self._why)[:200]}")

    def start(self):
        """Starts background gesture detection thread."""
        if self.running or self.recognizer is None:
            return
        self.running = True
        self._thread = threading.Thread(target=self._worker_loop, daemon=True, name="GestureSentryThread")
        self._thread.start()
        print("[GestureSentry] Background sentry worker started.")

    def stop(self):
        """Stops background gesture detection thread."""
        self.running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def is_alive(self, max_age: float = 2.0) -> bool:
        """True while the recognizer is loaded, the worker thread is running and frames were analysed recently.
        Raise-hand-to-talk only relies on the camera when this is True."""
        return bool(
            self.running
            and self.recognizer is not None
            and (time.monotonic() - self._last_eval_time) <= max_age
        )

    def is_palm_raised(self, grace: float = 0.35) -> bool:
        """True if an open palm was seen within the last `grace` seconds (bridges motion-blur / dropped frames)."""
        with self.lock:
            return (time.monotonic() - self._palm_raised_seen) <= grace

    def get_feedback(self) -> Tuple[Optional[str], float]:
        """
        Thread-safe retrieval of current gesture and hold progress (0.0 to 1.0)
        tailored to the active robot state.
        - In STANDBY: returns ('OPEN_PALM', progress) if palm detected/held, else (None, 0.0).
        - In ACTIVE:  returns ('CLOSED_FIST', progress) if fist detected/held, else (None, 0.0).
        """
        with self.lock:
            try:
                is_standby = self.is_standby_fn()
            except Exception:
                is_standby = True

            wanted = "OPEN_PALM" if is_standby else "CLOSED_FIST"
            if wanted != self._wanted:
                return None, 0.0
            return (wanted if self._last_detected_gesture == wanted or self.progress > 0.0 else None), self.progress

    def _recognize(self, bgr_frame):
        # 1. The whole picture: cropping it to a square loses hands held to the side, and shrinks the rest
        small_frame = cv2.resize(bgr_frame, (480, 480 * bgr_frame.shape[0] // bgr_frame.shape[1]), interpolation=cv2.INTER_AREA)

        # 2. Lighting-Proof Pre-Processing: CLAHE on L-channel in LAB space
        # Balances backlighting, harsh shadows, and dim room illumination
        try:
            lab = cv2.cvtColor(small_frame, cv2.COLOR_BGR2LAB)
            l_ch, a_ch, b_ch = cv2.split(lab)
            with self._use:
                l_norm = self._clahe.apply(l_ch)
            enhanced_lab = cv2.merge((l_norm, a_ch, b_ch))
            enhanced_bgr = cv2.cvtColor(enhanced_lab, cv2.COLOR_LAB2BGR)
            rgb_frame = cv2.cvtColor(enhanced_bgr, cv2.COLOR_BGR2RGB)
        except Exception:
            rgb_frame = cv2.cvtColor(small_frame, cv2.COLOR_BGR2RGB)

        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)

        try:
            with self._use:
                return self.recognizer.recognize(mp_image)
        except Exception as e:
            print(f"[GestureSentry] {type(e).__name__}: {e}")
            return None

    def hand(self, bgr_frame):
        """(gesture category name, landmarks) of the hand in this frame, or None. Used by rock-paper-scissors."""
        result = self._recognize(bgr_frame) if self.recognizer else None
        if not result or not result.hand_landmarks:
            return None
        name = result.gestures[0][0].category_name if result.gestures and result.gestures[0] else "None"
        return name, result.hand_landmarks[0]

    def evaluate_frame(self, bgr_frame: cv2.Mat, is_standby: bool, now: Optional[float] = None) -> Tuple[Optional[str], float]:
        """
        Processes a single frame synchronously. Used by worker loop and automated unit tests.
        Returns: (detected_gesture, current_hold_progress)
        """
        if self.recognizer is None or bgr_frame is None:
            return None, 0.0

        if now is None:
            now = time.monotonic()

        result = self._recognize(bgr_frame)
        if result is None:
            return None, 0.0

        # 3. Hybrid Classification: Category Classifier + Knuckle-Curl Landmark Geometry, for every hand in view
        is_palm = is_fist = False
        for gesture, marks in zip(result.gestures, result.hand_landmarks):
            top = gesture[0] if gesture else None
            extended, _, palm_shape, _ = analyze_hand_geometry(marks)
            is_palm |= palm_shape or (top is not None and top.category_name == "Open_Palm" and top.score >= 0.5 and extended >= 3)
            # Shape alone is not enough for a fist: fingers curl the same way around a phone or bottle being shown to him
            is_fist |= top is not None and top.category_name == "Closed_Fist" and top.score >= 0.45

        # With both in view (two visitors) the one that means something now wins: a stray palm must not block the stop
        if is_palm and is_fist:
            detected = "OPEN_PALM" if is_standby else "CLOSED_FIST"
        else:
            detected = "OPEN_PALM" if is_palm else "CLOSED_FIST" if is_fist else None

        # 4. Hold: fills while the gesture is seen and drains when it is not, so one missed frame costs nothing
        with self.lock:
            dt = min(0.25, max(0.0, now - self._last_eval_time))
            self._last_detected_gesture = detected
            self._last_eval_time = now
            self.hand_seen_at = now if result.hand_landmarks else self.hand_seen_at
            if not is_standby:
                if is_palm:
                    self._palm_raised_seen = now

            wanted = "OPEN_PALM" if is_standby else "CLOSED_FIST"   # only the palm wakes, only the fist stops
            if wanted != self._wanted:
                self._wanted, self.progress, self._fired = wanted, 0.0, False
            hold = self.PALM_HOLD if is_standby else self.FIST_HOLD
            self.progress = min(1.0, self.progress + dt / hold) if detected == wanted else max(0.0, self.progress - 1.5 * dt / hold)
            if self.progress <= 0.0:
                self._fired = False
            if self.progress >= 1.0 and not self._fired:
                self._fired = True
                callback = self.on_palm_wake if is_standby else self.on_fist_standby
                if callback:
                    threading.Thread(target=callback, daemon=True).start()
            return (detected if detected == wanted else None), self.progress

    def _worker_loop(self):
        """Dedicated background detection worker (~15 FPS target)."""
        target_period = 0.09  # ~11 FPS leaves the Pi's CPU for the face

        while self.running:
            t0 = time.monotonic()

            if self.get_frame_fn is None:
                time.sleep(0.1)
                continue

            frame = None
            try:
                frame = self.get_frame_fn()
            except Exception:
                frame = None

            if frame is None:
                time.sleep(0.05)
                continue

            try:
                is_standby = self.is_standby_fn()
            except Exception:
                is_standby = True

            self.evaluate_frame(frame, is_standby=is_standby, now=t0)

            elapsed = time.monotonic() - t0
            sleep_time = target_period - elapsed
            if sleep_time > 0.005:
                time.sleep(sleep_time)
