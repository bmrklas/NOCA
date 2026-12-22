# SPDX-License-Identifier: Apache-2.0
"""One owner for the microphone, from enrollment through shutdown."""

import asyncio

from .providers import ElevenLabs, ProviderError, Realtime
from .session import PERSONA, Conversation, definitions
from .settings import CREDENTIALS, MODEL, SPEECH_MODEL, credential
from .wake import WakeDetector, enroll


class Controller:
    def __init__(self, settings, root, audio, meter, ui, jobs=None):
        self.settings, self.audio, self.meter = settings, audio, meter
        self.profile = root / "wake.json"
        self.ui, self.jobs = ui, jobs
        self.worker = self.session = None
        self.request = asyncio.Event()
        self.poller = None
        self.manual = None
        self.dispatched = set()

    def mute(self):
        self.ui.dismiss()
        if self.worker:
            self.worker.cancel()
        self.audio.close()
        self.ui.state("Muted · microphone off")

    def begin(self, mode):
        if self.worker and not self.worker.done():
            if mode == "talk" and self.session is None and self.mode == "wake":
                self.request.set()
            return
        self.request.clear()
        self.mode = mode
        self.worker = asyncio.create_task(self._run(mode))

    async def _record(self):
        clips = []
        for number in range(1, 6):
            self.ui.state(f"Sample {number} of 5 · get ready")
            await asyncio.sleep(1.2)
            self.audio.cue()
            async with asyncio.timeout(3):
                while self.audio.pending:
                    await asyncio.sleep(0.01)
            self.audio.discard_input()
            self.ui.state(f"Sample {number} of 5 · say Vela once")
            clip = bytearray()
            async with asyncio.timeout(4):
                while len(clip) < 96000:
                    frame = self.audio.read()
                    if frame:
                        clip.extend(frame)
                    else:
                        await asyncio.sleep(0.008)
            clips.append(bytes(clip))
        enroll(self.profile, clips)
        self.ui.say("Wake profile saved on this device. Turn on wake mode to try it.")

    def _connect(self):
        keys = [
            credential(k)
            for k in (CREDENTIALS if self.settings.mode == "elevenlabs" else CREDENTIALS[:1])
        ]
        if not all(keys):
            raise ProviderError("Set your provider credentials first. No audio was sent.")
        native_voice, tts = "", None
        if self.settings.mode == "elevenlabs":
            tts = ElevenLabs(keys[1], voice_id=keys[2], model=SPEECH_MODEL)
        else:
            native_voice = self.settings.native_voice
        jobs = self.jobs if self.settings.enabled else None
        native = jobs is not None and self.settings.backend == "native"
        tools = definitions(jobs is not None, native=native)
        rt = Realtime(
            keys[0],
            model=MODEL,
            instructions=PERSONA,
            tools=tools,
            native_voice=native_voice,
        )
        return Conversation(
            rt,
            tts,
            self.audio,
            self.meter,
            self.ui,
            jobs,
            self.settings.idle_seconds,
            self.dispatched,
            native=native,
        )

    async def _wait(self, detector):
        detector.reset()
        self.audio.discard_input()
        self.ui.state("Local only · say Vela")
        while not self.request.is_set():
            frame = self.audio.read()
            if frame is None:
                await asyncio.sleep(0.008)
            elif detector.feed(frame):
                break
        self.request.clear()
        self.audio.discard_input()

    async def _run(self, mode):
        try:
            if mode in ("wake", "test") and not self.profile.exists():
                self.ui.say("Choose Learn Vela to record five local wake samples first.")
                return
            detector = WakeDetector.load(self.profile) if mode in ("wake", "test") else None
            self.audio.start()
            if mode == "enroll":
                self.ui.say("After each tone, pause briefly, say Vela once, then wait.")
                await self._record()
                return
            if mode == "test":
                hits = 0
                self.ui.say("Local test. Say Vela, then pause. Press Mute to finish.")
                while True:
                    await self._wait(detector)
                    self.audio.cue()
                    hits += 1
                    self.ui.say(
                        f"Detected Vela {hits} time(s). No audio sent. Press Mute to finish."
                    )
                    await asyncio.sleep(0.5)
            while True:
                if not self.meter.allowed():
                    self.ui.say(
                        "Monthly voice estimate reached. Desktop controls remain available."
                    )
                    return
                if detector:
                    await self._wait(detector)
                self.ui.state("Connecting · wait for tone")
                self.session = self._connect()
                try:
                    action = await self.session.run()
                finally:
                    self.ui.dismiss()
                    self.session = None
                if action == "mute" or not detector:
                    break
        except (ValueError, RuntimeError, BufferError) as exc:
            if (
                mode in ("talk", "wake")
                and not isinstance(exc, ProviderError)
                and type(exc) is not RuntimeError
            ):
                self.ui.say("Audio or provider unavailable. Check setup.")
            else:
                self.ui.say(str(exc))
        except TimeoutError:
            self.ui.say("Connection or microphone timed out. Check the device and try again.")
        except Exception as exc:
            self.ui.say(f"Voice stopped ({type(exc).__name__}). Check setup and network access.")
        finally:
            self.request.clear()
            self.audio.close()
            self.ui.state("Muted · microphone off")

    async def silence(self):
        if self.session:
            try:
                await self.session.interrupt(manual=True)
            except Exception:
                self.mute()

    def control(self, operation):
        if self.jobs and (not self.manual or self.manual.done()):
            self.manual = asyncio.create_task(self._command(operation))

    async def _command(self, operation):
        self.ui.job(await self.jobs.execute(operation))

    async def poll(self):
        previous = None
        while True:
            if self.jobs.task_id:
                if self.jobs.task_id != previous:
                    previous = self.jobs.task_id
                    self.ui.identity(previous)
                reply = await self.jobs.execute("job_status")
                self.ui.job(reply)
                if reply["state"] in ("stopped", "failed", "completed"):
                    while previous == self.jobs.task_id:
                        await asyncio.sleep(1)
                    continue
            await asyncio.sleep(4)

    async def shutdown(self):
        self.mute()
        pending = (self.poller, self.manual, *self.dispatched)
        for task in pending:
            if task:
                task.cancel()
        await asyncio.gather(*(t for t in (self.worker, *pending) if t), return_exceptions=True)
