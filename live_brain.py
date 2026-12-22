"""The conversation: one Gemini Live session that hears, thinks and speaks. Runs its own thread and reconnects itself.

Turn-taking is decided by ears.py, not by Google: a turn is start(audio) ... audio(chunk) ... end(), or cancel() when it
turned out to be nothing. Whatever the model says to a cancelled or interrupted turn never reaches the speaker.
"""

import asyncio
import threading
import time

from google import genai
from google.genai import types

import persona

VOICE = "en-us-elio"
# (model, web search). Each model and search have quotas of their own; on the free tier gemini-live-1 allows 20 sessions
# a day, gemini-4-live has no daily limit. When one is used up he moves down a step without anybody noticing.
LADDER = (("gemini-live-1", True), ("gemini-live-1", False), ("gemini-4-live", True), ("gemini-4-live", False))
RETRY_TOP = 3600                    # seconds before trying the favourite again


class Brain:
    """on_event(kind, value) is called from the brain's thread with:
    online None | offline reason | heard text | said text | tool (id, name, args) | done None
    on_audio(bytes) gets 24 kHz speech."""

    def __init__(self, key, on_event, on_audio):
        self.key, self.on_event, self.on_audio = key, on_event, on_audio
        self.lock = threading.Lock()
        self.wanted = self.online = False
        self.evil = False
        self.muted = False              # nothing the model says now is meant to be heard
        self.stale_at = 0.0
        self.stale = False              # still receiving the tail of an interrupted reply
        self.busy = False               # a reply is under way
        self.in_turn = False
        self.started = False            # any of the current reply has arrived
        self.leave = False              # move to a new connection at the next quiet moment
        self.spoke = False              # audio arrived since the last turn began
        self.handle = None
        self.rung, self.rung_at = 0, 0.0
        self.loop = asyncio.new_event_loop()
        self.box, self.wake = asyncio.Queue(), asyncio.Event()
        threading.Thread(target=self._thread, daemon=True, name="Brain").start()

    def _thread(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._main())

    # ---- commands, safe from any thread

    def _put(self, *item):
        if self.wanted:
            self.loop.call_soon_threadsafe(self._enqueue, (time.monotonic(), *item))

    def _enqueue(self, item):
        self.box.put_nowait(item)

    def connect(self):
        """Open a fresh conversation (does nothing if one is open)."""
        if not self.wanted:
            self.wanted, self.handle = True, None
            self.evil = self.muted = self.stale = self.busy = self.in_turn = False
            self.loop.call_soon_threadsafe(self.wake.set)

    def disconnect(self):
        self.wanted = self.online = False
        self.muted = True
        self.loop.call_soon_threadsafe(self.wake.set)

    def _new_turn(self):
        with self.lock:
            # (a reply that had not begun is dropped by the server without a word)
            self.stale, self.muted, self.spoke = self.busy and self.started, False, False
            self.stale_at = time.monotonic()

    def start(self, audio):
        self._new_turn()
        self.in_turn = True
        self._put("start")
        self._put("audio", audio.tobytes())

    def audio(self, chunk):
        self._put("audio", chunk.tobytes())

    def end(self):
        self.in_turn = False
        self._put("end")

    def cancel(self):
        """That was not somebody talking to him after all."""
        self.in_turn = False
        self.hush()
        self._put("end")

    def hush(self):
        """Drop the rest of whatever he was going to say."""
        with self.lock:
            self.muted = True

    def renew(self):
        """The line has gone quiet: carry on over a fresh connection."""
        self.leave, self.busy = True, False

    def note(self, text):
        """A private stage direction he reacts to out loud."""
        self._new_turn()
        self._put("note", f"[{text}]")

    def set_evil(self, on):
        self.evil = on
        self._put("persona")

    def answer(self, call, result, silent=False, image=None):
        """Reply to a tool call. With silent=False he continues speaking on the strength of it."""
        self._put("answer", call, result, silent, image)

    # ---- the session

    def _persona(self):
        return persona.EVIL if self.evil else persona.NORMAL if LADDER[self.rung][1] else persona.OFFLINE_NORMAL

    def _config(self):
        return {
            "response_modalities": ["AUDIO"],
            "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": VOICE}}},
            "system_instruction": self._persona(),
            "tools": persona.TOOLS if LADDER[self.rung][1] else persona.TOOLS[1:],
            "input_audio_transcription": {},
            "output_audio_transcription": {},
            "realtime_input_config": {"automatic_activity_detection": {"disabled": True}},
            "context_window_compression": {"sliding_window": {}},
            "session_resumption": {"handle": self.handle} if self.handle else {},
        }

    async def _main(self):
        client, fails, spent = None, 0, 0           # spent: ladder steps refused in a row
        while True:
            if not self.wanted:
                self.wake.clear()
                while not self.box.empty():
                    self.box.get_nowait()
                if not self.wanted:
                    await self.wake.wait()
                fails = 0
                continue
            began = time.monotonic()
            if self.rung and began - self.rung_at > RETRY_TOP:
                self.rung, self.handle = 0, None
            try:
                if not self.key:
                    raise RuntimeError("no GEMINI_API_KEY in .env")
                client = client or genai.Client(api_key=self.key, http_options={"api_version": "v1beta"})
                link = client.aio.live.connect(model=LADDER[self.rung][0], config=self._config())
                session = await asyncio.wait_for(link.__aenter__(), 8)
                try:
                    self.online, self.busy, self.stale, self.started = True, False, False, False
                    self.on_event("online", "{}, search {}".format(LADDER[self.rung][0], "on" if LADDER[self.rung][1] else "off"))
                    await self._session(session)
                finally:
                    self.online = False
                    await asyncio.wait_for(link.__aexit__(None, None, None), 3)
                reason = "session ended"
            except Exception as e:
                reason = f"{type(e).__name__}: {str(e).replace(self.key or '~', '<key>')[:200]}"
                if time.monotonic() - began < 5:
                    self.handle = None              # a bad resumption handle must not lock us out forever
            if "quota" in reason:
                spent = spent + 1 if time.monotonic() - began < 20 else 1
                self.rung, self.rung_at, self.handle = (self.rung + 1) % len(LADDER), time.monotonic(), None
                if spent < len(LADDER):
                    continue
                spent = 0
            if not self.wanted:
                continue
            fails = 0 if time.monotonic() - began > 20 else fails + 1
            print(f"[Brain] {reason}. Reconnecting.")
            if fails:                               # planned renewals are silent, real trouble is announced
                self.on_event("offline", reason)
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), min(1.5 * 2 ** (fails - 1), 15))
                except asyncio.TimeoutError:
                    pass

    async def _session(self, s):
        """Until the socket dies, Google asks us to move, or he goes to sleep."""
        self.leave = False
        jobs = [asyncio.create_task(self._send(s)), asyncio.create_task(self._receive(s)), asyncio.create_task(self._watch())]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for j in done:
                j.result()
        finally:
            for j in jobs:
                j.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    async def _watch(self):
        while self.wanted and not (self.leave and not self.busy and not self.in_turn):
            await asyncio.sleep(.1)

    async def _send(self, s):
        open_turn = False
        while True:
            at, kind, *a = await self.box.get()
            if time.monotonic() - at > (20 if kind == "note" else 8) and kind != "persona":
                continue                            # said while we were offline: too late to answer now (a welcome may be later)
            if kind == "start" and not open_turn:
                open_turn = True
                await s.send_realtime_input(activity_start=types.ActivityStart())
            elif kind == "audio" and open_turn:
                await s.send_realtime_input(audio=types.Blob(data=a[0], mime_type="audio/pcm;rate=16000"))
            elif kind == "end" and open_turn:
                open_turn, self.busy = False, True
                await s.send_realtime_input(activity_end=types.ActivityEnd())
            elif kind == "note":
                if not open_turn:
                    await s.send_realtime_input(activity_start=types.ActivityStart())
                await s.send_realtime_input(text=a[0])
                self.busy, open_turn = True, False
                await s.send_realtime_input(activity_end=types.ActivityEnd())
            elif kind == "persona":
                await s.send_context_update(system_instruction=self._persona())
            elif kind == "answer":
                (cid, name), result, silent, image = a
                self.busy = self.busy or not silent
                r = types.FunctionResponse(id=cid, name=name, response={"result": result}, scheduling="SILENT" if silent else "WHEN_IDLE")
                if image:
                    r.parts = [types.FunctionResponsePart(inline_data=types.FunctionResponseBlob(data=image, mime_type="image/jpeg"))]
                await s.send_tool_response(function_responses=[r])

    async def _receive(self, s):
        while True:
            async for m in s.receive():
                if m.session_resumption_update and m.session_resumption_update.resumable:
                    self.handle = m.session_resumption_update.new_handle
                if m.go_away:
                    self.leave = True
                c = m.server_content
                if c and c.interrupted or self.stale and time.monotonic() - self.stale_at > 1.2:
                    self.stale = self.started = False   # normally the server confirms the interruption within .4 s
                if c and c.input_transcription and c.input_transcription.text:
                    self.on_event("heard", c.input_transcription.text)
                if m.data:
                    self.busy = self.started = True
                    with self.lock:                 # so that hush() then flush() can never let a late chunk slip through
                        if not (self.muted or self.stale or self.in_turn):
                            self.spoke = True
                            self.on_audio(m.data)
                quiet = self.muted or self.stale or self.in_turn
                if c and c.output_transcription and c.output_transcription.text and not quiet:
                    self.on_event("said", c.output_transcription.text)
                if m.tool_call:
                    for f in m.tool_call.function_calls:
                        if quiet:
                            self._enqueue((time.monotonic(), "answer", (f.id, f.name), "cancelled, the moment has passed", True, None))
                        else:
                            self.on_event("tool", ((f.id, f.name), dict(f.args or {})))
                if c and c.turn_complete:
                    was, self.stale, self.busy, self.started = self.stale, False, False, False
                    if not was and not quiet:
                        self.on_event("done", None)
