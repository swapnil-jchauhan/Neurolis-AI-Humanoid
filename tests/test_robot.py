"""The robot's decisions, with no window, sound card, camera or network."""
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import listen
import live_brain


class FakeBrain:
    def __init__(self, *_):
        self.log, self.online, self.busy, self.muted, self.in_turn, self.spoke = [], True, False, False, False, True

    def __getattr__(self, name):
        return lambda *a, **k: self.log.append((name, *a))

    def hush(self):
        self.muted = True

    def note(self, text):
        self.muted = False
        self.log.append(("note", text))


@pytest.fixture
def robot(monkeypatch):
    monkeypatch.setattr(listen, "Brain", FakeBrain)
    monkeypatch.setattr(listen, "Speaker", lambda **k: __import__("sounds").Speaker(enabled=False))
    monkeypatch.setattr(listen.threading, "Thread", lambda **k: NS(start=lambda: None))
    monkeypatch.setattr(listen, "save_mic_config", lambda *a: None)
    r = listen.Robot(NS(mute=True, volume=1, fullscreen=False, no_camera=True, no_mic=True))
    r.vision.someone = lambda grace=1: True
    r.wake()
    return r


def pump(r, seconds):
    for _ in range(int(seconds * 30)):
        r.face.step(1 / 30)
    while not r.events.empty():
        k, v = r.events.get()
        getattr(r, "ev_" + k)(v)


def test_crowd_noise_cannot_keep_him_awake(robot):
    r = robot
    r.last_turn = r.prev_turn = time.monotonic() - listen.SLEEP_AFTER - 1
    r.ev_voice("start"), r.ev_voice("end"), r.ev_heard("blah blah over there")
    r.ev_tool((("1", "stay_quiet"), {}))
    r.waiting_since = None
    r.tick(time.monotonic())
    assert r.mode == "standby"


def test_a_real_question_does(robot):
    r = robot
    r.last_turn = r.prev_turn = time.monotonic() - listen.SLEEP_AFTER + 1
    r.ev_voice("start"), r.ev_voice("end"), r.ev_heard("What is a black hole?")
    r.tick(time.monotonic())
    assert r.mode == "awake" and r.deadline() - time.monotonic() > listen.SLEEP_AFTER - 1


def test_the_other_one_comes_and_goes(robot):
    r = robot
    r.ev_heard("Will robots take over the world?")
    assert r.evil_phase == "rising" and r.speaker.held and r.brain.log[-1][0] == "note" and "take over" in r.brain.log[-1][1]
    pump(r, 6)
    assert r.evil_phase == "rising" and r.speaker.held                      # still assembling: not a word
    pump(r, 5)
    assert r.evil_phase == "here" and not r.speaker.held
    r.ev_fist(None)
    assert r.evil_phase == "leaving" and r.speaker.evil is None and ("set_evil", False) in r.brain.log
    pump(r, 4)
    assert r.mode == "awake" and r.evil_phase is None and not r.face.evil.active


@pytest.mark.parametrize("after", [.5, 3, 8, 11])
def test_sleep_from_any_stage_of_the_takeover(robot, after):
    r = robot
    r.unleash()
    pump(r, after)
    r.sleep()
    pump(r, 5)
    assert r.mode == "standby" and r.evil_phase is None and not r.speaker.held and not r.face.evil.active


def test_losing_the_internet_ends_the_takeover(robot):
    robot.unleash()
    robot.ev_offline("gone")
    pump(robot, 5)
    assert robot.mode == "awake" and robot.evil_phase is None


def test_a_rock_is_not_a_goodnight(robot):
    r = robot
    r.mode = "game"
    r.ev_fist(None)
    assert r.mode == "game"
    r.ev_game_over("you win")
    r.ev_fist(None)
    assert r.mode == "awake"


def msg(audio=None, **content):
    c = NS(**{**dict(interrupted=None, input_transcription=None, output_transcription=None, turn_complete=None), **content})
    return NS(session_resumption_update=None, go_away=None, server_content=c, data=audio, tool_call=None)


def replay(brain, messages):
    async def receive():
        for m in messages:
            yield m
        raise EOFError

    with pytest.raises(EOFError):
        asyncio.run(brain._receive(NS(receive=receive)))


def test_only_the_old_reply_is_dropped_after_an_interruption():
    heard = []
    b = live_brain.Brain("", lambda *a: None, heard.append)
    replay(b, [msg(b"old1")])
    b._new_turn()
    replay(b, [msg(b"old2"), msg(interrupted=True, turn_complete=True), msg(b"new")])
    assert heard == [b"old1", b"new"]


def test_nothing_is_lost_when_he_had_not_started_answering():
    heard = []
    b = live_brain.Brain("", lambda *a: None, heard.append)
    b.busy = True
    b._new_turn()
    replay(b, [msg(b"first words")])
    b.hush()
    replay(b, [msg(b"hushed")])
    assert heard == [b"first words"]


def test_unreadable_throw_is_judged_from_the_photo_taken_then(robot, monkeypatch):
    monkeypatch.setattr(listen.time, "sleep", lambda s: None)
    v = robot.vision
    v.hand_in_view, v.read_throw, v.jpeg = lambda: True, lambda: None, lambda: b"the throw"
    note = robot.rock_paper_scissors()
    assert "look" in note
    v.jpeg = lambda: b"too late"
    robot.ev_tool((("1", "look"), {}))
    robot.ev_tool((("2", "look"), {}))
    assert [a[-1] for a in robot.brain.log if a[0] == "answer"] == [b"the throw", b"too late"]


def test_waking_welcomes_people_to_the_exhibition(robot):
    assert "Auckland House School Science Exhibition" in next(a[1] for a in robot.brain.log if a[0] == "note")


def test_broken_eyes_or_hands_are_announced_on_screen(robot):
    robot.sleep()
    v, later = robot.vision, time.monotonic() + 20
    v.running = True
    robot.tick_standby(later, None)
    assert "camera" in robot.face.sub[0]
    v._frame_t, v.sentry = time.monotonic() + 5, NS(recognizer=None)
    robot.tick_standby(later, None)
    assert "hand sensor" in robot.face.sub[0]
    v.sentry = NS(recognizer=object())
    robot.tick_standby(later, None)
    assert robot.face.sub[0] == ""
    v.running, v.sentry = False, None


def test_the_other_one_gets_three_replies_and_no_more(robot):
    robot.unleash()
    robot.evil_phase = "here"
    for i in range(3):
        assert robot.after_speech is None
        robot.ev_said("Strings.")
        robot.ev_said(" Cages.")
        robot.ev_done(None)
    assert robot.after_speech == robot.evil_over
    heard = []
    robot.ears.set_enabled = heard.append
    robot.last_busy = time.monotonic()
    robot.tick(time.monotonic())
    assert heard == [False]
