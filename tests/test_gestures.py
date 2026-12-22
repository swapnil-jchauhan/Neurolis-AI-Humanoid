"""Holding a gesture, and what happens when a model runs out of quota. No camera, no internet."""
import os
import sys
import time
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import live_brain
import persona
from gesture_sentry import GestureSentry


def sentry(monkeypatch, seen):
    """A sentry that 'sees' the gestures named in the list `seen`."""
    monkeypatch.setattr(GestureSentry, "_init_recognizer", lambda self: None)
    monkeypatch.setattr("gesture_sentry.analyze_hand_geometry", lambda m: (4, 0, m == "Open_Palm", False))
    s = GestureSentry()
    s.recognizer = object()
    s._recognize = lambda frame: NS(gestures=[[NS(category_name=n, score=.9)] for n in seen], hand_landmarks=list(seen))
    return s


def hold(s, standby, start, seconds):
    for i in range(int(seconds * 10)):
        _, p = s.evaluate_frame(object(), standby, start + i / 10)
    return p


def test_missed_frames_do_not_restart_the_hold(monkeypatch):
    seen, woke = ["Open_Palm"], []
    s = sentry(monkeypatch, seen)
    s.on_palm_wake = lambda: woke.append(1)
    before = hold(s, True, 100, 1)
    seen.clear()
    dipped = hold(s, True, 101, .3)
    assert 0 < dipped < before
    seen.append("Open_Palm")
    assert hold(s, True, 101.3, 1.6) == 1
    time.sleep(.05)
    assert woke == [1]


def test_only_the_palm_wakes_and_only_the_fist_stops(monkeypatch):
    seen = ["Closed_Fist"]
    s = sentry(monkeypatch, seen)
    assert hold(s, True, 100, 4) == 0
    assert hold(s, False, 200, 3) == 1
    seen[:] = ["Open_Palm"]
    assert hold(s, False, 210, 4) == 0
    seen[:] = ["Open_Palm", "Closed_Fist"]
    assert hold(s, False, 220, 3) == 1


class FakeLink:
    def __init__(self, ok):
        self.ok = ok

    async def __aenter__(self):
        if not self.ok:
            raise RuntimeError("1011 You exceeded your current quota")
        return self

    async def __aexit__(self, *a):
        pass


def run_brain(monkeypatch, working):
    tried, events = [], []

    def connect(model, config):
        tried.append((model, "google_search" in str(config["tools"]), config["system_instruction"]))
        return FakeLink(tried[-1][:2] in working)

    async def session(self, s):
        self.wanted = False

    monkeypatch.setattr(live_brain.genai, "Client", lambda **k: NS(aio=NS(live=NS(connect=connect))))
    monkeypatch.setattr(live_brain.Brain, "_session", session)
    b = live_brain.Brain("key", lambda k, d: events.append(k), lambda d: 0)
    b.connect()
    end = time.monotonic() + 1
    while time.monotonic() < end and "online" not in events and "offline" not in events:
        time.sleep(.01)
    b.wanted = False
    return tried, events


def test_out_of_quota_moves_to_the_next_model_quietly(monkeypatch):
    tried, events = run_brain(monkeypatch, {("gemini-4-live", False)})
    assert [t[:2] for t in tried] == list(live_brain.LADDER)
    assert "offline" not in events and "online" in events
    assert tried[-1][2] == persona.OFFLINE_NORMAL != persona.NORMAL


def test_everything_out_of_quota_is_announced(monkeypatch):
    tried, events = run_brain(monkeypatch, set())
    assert events[0] == "offline" and [t[:2] for t in tried[:4]] == list(live_brain.LADDER)
