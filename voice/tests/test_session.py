# SPDX-License-Identifier: Apache-2.0
"""Offline sessions with synthetic microphone, Realtime and speech streams."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock

from vela.providers import ProviderError
from vela.session import Conversation, definitions


def message(text):
    return {"type": "message", "id": "m", "content": [{"type": "output_text", "text": text}]}


def call(name, cid="c", **kwargs):
    return {"type": "function_call", "name": name, "call_id": cid, "arguments": json.dumps(kwargs)}


def created(rid):
    return {"type": "response.created", "response": {"id": rid}}


def done(rid, *items, status="completed"):
    return {
        "type": "response.done",
        "response": {
            "id": rid,
            "status": status,
            "output": list(items),
            "usage": {"output_tokens": 9},
        },
    }


class Wire:
    def __init__(self):
        self.events = asyncio.Queue()
        self.frames = asyncio.Queue()
        self.sent = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.events.get()

    async def audio(self, frame):
        self.frames.put_nowait(frame)

    async def send(self, event):
        self.sent.append(event)


class Speaker:
    def __init__(self):
        self.requests = []
        self.started = asyncio.Event()
        self.closed = asyncio.Event()
        self.finish = asyncio.Event()

    async def speak(self, text):
        self.requests.append(text)
        try:
            yield b"first"
            self.started.set()
            await self.finish.wait()
            yield b"last"
        finally:
            self.closed.set()


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rt, self.tts = Wire(), Speaker()
        self.mic = [b"standby"]
        self.played = []
        self.audio = Mock(pending=False, played_ms=27)
        self.audio.read.side_effect = lambda: self.mic.pop(0) if self.mic else None
        self.audio.discard_input.side_effect = self.mic.clear
        self.audio.write.side_effect = self.played.append
        self.meter = Mock()
        self.meter.allowed.return_value = True
        self.ui = Mock(confirm=AsyncMock(return_value=True))
        self.jobs = Mock(
            execute=AsyncMock(return_value={"state": "starting", "message": "Checking."})
        )
        self.chat = Conversation(self.rt, self.tts, self.audio, self.meter, self.ui, self.jobs)

    async def turn(self, *items, rid="r", status="completed"):
        await self.chat.event(created(rid))
        await self.chat.event(done(rid, *items, status=status))

    async def test_wake_converse_interrupt_and_mute(self):
        # Pre-wake audio and the local cue must both be discarded.
        ready = asyncio.Event()
        self.audio.cue.side_effect = lambda: self.mic.append(b"cue")
        self.audio.read.side_effect = lambda: ready.set() or (self.mic.pop(0) if self.mic else None)
        async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
            result = tasks.create_task(self.chat.run())
            await ready.wait()
            self.mic.append(b"active")
            self.assertEqual(await self.rt.frames.get(), b"active")
            self.rt.events.put_nowait(created("one"))
            self.rt.events.put_nowait(done("one", message("Hello.")))
            await self.tts.started.wait()
            self.rt.events.put_nowait({"type": "input_audio_buffer.speech_started"})
            await self.tts.closed.wait()
            self.rt.events.put_nowait({"type": "input_audio_buffer.speech_stopped"})
            self.rt.events.put_nowait(created("two"))
            self.rt.events.put_nowait(done("two", call("mute")))
        self.assertEqual(result.result(), "mute")
        self.assertTrue(self.rt.closed)
        self.assertEqual(self.played, [b"first"])
        self.assertIn({"type": "conversation.item.delete", "item_id": "m"}, self.rt.sent)
        self.jobs.execute.assert_not_called()
        self.meter.record.assert_any_call(characters=6)

    async def test_idle_or_budget_closes_without_sending_audio(self):
        for idle, allowed in [(0, True), (15, False)]:
            with self.subTest(idle=idle):
                wire = Wire()
                self.meter.allowed.return_value = allowed
                chat = Conversation(wire, self.tts, self.audio, self.meter, self.ui, idle=idle)
                self.assertEqual(await asyncio.wait_for(chat.run(), 1), "sleep")
                self.assertTrue(wire.closed)
                self.assertTrue(wire.frames.empty())

    async def test_tool_requires_consent_and_speaks_only_verified_message(self):
        self.tts.finish.set()
        request = call("demo_check", scenario="report_visible")
        await self.chat.event(created("one"))
        await self.chat.event(
            {
                "type": "response.function_call_arguments.done",
                **{k: v for k, v in request.items() if k != "type"},
            }
        )
        self.jobs.execute.assert_not_called()
        await self.chat.event(done("one", message("I already did it."), request))
        await self.chat.operation
        await self.chat.playback
        self.ui.confirm.assert_awaited_once_with("report_visible")
        self.jobs.execute.assert_awaited_once_with(
            "demo_check", scenario="report_visible", request_id="c"
        )
        self.assertEqual(self.tts.requests, ["Checking."])
        item = self.rt.sent[0]["item"]
        self.assertEqual(item["type"], "function_call_output")
        self.assertEqual(item["call_id"], "c")
        self.assertEqual(json.loads(item["output"])["message"], "Checking.")
        await self.turn(request, rid="two")
        self.jobs.execute.assert_awaited_once()

    async def test_declining_consent_prevents_start(self):
        self.ui.confirm.return_value = False
        await self.turn(call("demo_check", scenario="app_version"))
        await self.chat.operation
        self.jobs.execute.assert_not_called()
        self.assertEqual(self.rt.sent[0]["item"]["call_id"], "c")

    async def test_control_validation_rejects_untrusted_inputs(self):
        self.tts.finish.set()
        for i, item in enumerate(
            [
                call("approve", "a"),
                call("demo_check", "b", scenario="write"),
                call("demo_check", "c", scenario="app_version", target="other"),
                call("job_status", "d", task_id="other"),
            ]
        ):
            await self.turn(item, rid=str(i))
        await self.turn(call("job_status", "e"), call("job_stop", "f"), rid="multi")
        await self.chat.playback
        self.chat.jobs = None
        self.assertNotIn("job_stop", [d["name"] for d in definitions(False)])
        await self.turn(call("job_stop", "g"), rid="disabled")
        self.jobs.execute.assert_not_called()
        self.ui.confirm.assert_not_called()

    async def test_stale_or_cancelled_tool_is_metered_once_and_never_runs(self):
        await self.chat.event(created("old"))
        await self.chat.interrupt(manual=True)
        self.assertIn({"type": "response.cancel", "response_id": "old"}, self.rt.sent)
        await self.chat.event(created("current"))
        late = done("old", call("job_stop"))
        await self.chat.event(late)
        await self.chat.event(late)
        self.meter.record.assert_called_once_with(usage={"output_tokens": 9})
        await self.chat.event(done("current", call("job_pause"), status="cancelled"))
        self.assertEqual(self.meter.record.call_count, 2)
        self.jobs.execute.assert_not_called()

    async def test_native_barge_in_truncates_only_audible_audio(self):
        self.chat.tts = None
        delta = {
            "type": "response.output_audio.delta",
            "response_id": "one",
            "item_id": "speaker",
            "delta": "AQI=",
        }
        await self.chat.event(created("one"))
        await self.chat.event(delta)
        await self.chat.event({"type": "input_audio_buffer.speech_started"})
        await self.chat.event(delta)
        self.assertEqual(self.played, [bytes((1, 2))])
        self.assertIn(
            {
                "type": "conversation.item.truncate",
                "item_id": "speaker",
                "content_index": 0,
                "audio_end_ms": 27,
            },
            self.rt.sent,
        )

    async def test_redaction_and_synthesis_budget(self):
        self.tts.finish.set()
        await self.turn(message("**Done** sk-sensitive bill@example.org /home/user/file"))
        await self.chat.playback
        (spoken,) = self.tts.requests
        for private in ("sk-sensitive", "bill@example.org", "/home/user/file"):
            self.assertNotIn(private, spoken)
        self.meter.allowed.return_value = False
        await self.turn(message("Second."), rid="two")
        await self.chat.playback
        self.assertEqual(self.tts.requests, [spoken])

    async def test_provider_failure_closes_session_without_echoing_error_details(self):
        self.rt.events.put_nowait({"type": "error", "error": {"message": "sensitive"}})
        with self.assertRaises(ProviderError) as err:
            await asyncio.wait_for(self.chat.run(), 1)
        self.assertNotIn("sensitive", str(err.exception))
        self.assertTrue(self.rt.closed)

    async def test_new_speech_expires_pending_desktop_confirmation(self):
        requested, clicked = asyncio.Event(), asyncio.Event()

        async def confirm(_):
            requested.set()
            await clicked.wait()
            return True

        self.ui.confirm.side_effect = confirm
        async with asyncio.timeout(1):
            await self.turn(call("demo_check", scenario="app_version"))
            await requested.wait()
            await self.chat.event({"type": "input_audio_buffer.speech_started"})
            clicked.set()
            await self.chat.operation
        self.jobs.execute.assert_not_called()

    async def test_cancelling_session_stops_playback_and_live_capture(self):
        self.rt.events.put_nowait(created("one"))
        self.rt.events.put_nowait(done("one", message("Good morning.")))
        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            worker = group.create_task(self.chat.run())
            await self.tts.started.wait()
            worker.cancel()
        self.assertTrue(self.tts.closed.is_set())
        self.assertTrue(self.rt.closed)
        self.assertEqual(self.played, [b"first"])
        self.assertFalse(self.mic)

    async def test_response_deadline_and_long_utterance_stop_capture(self):
        await self.chat.event(created("r"))
        self.chat.last -= 100
        with self.assertRaises(ProviderError):
            await asyncio.wait_for(self.chat._send(), 1)
        self.assertTrue(self.rt.frames.empty())
        await self.chat.event({"type": "input_audio_buffer.speech_started"})
        self.chat.speech_started -= 100
        await asyncio.wait_for(self.chat._send(), 1)
        self.assertTrue(self.rt.frames.empty())
