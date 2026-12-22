# SPDX-License-Identifier: Apache-2.0
"""Native desktop voice requests with an offline Realtime transport and local consent."""

import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch

from vela.controller import Controller
from vela.settings import Settings


GOAL = "Open the sample report and summarize it in a new, unsaved text document."


def request(cid="call-1", instruction=GOAL, **extra):
    return {
        "type": "function_call",
        "name": "desktop_task",
        "arguments": json.dumps({"instruction": instruction, **extra}),
        "call_id": cid,
    }


class VoiceTasks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ui = Mock(confirm=AsyncMock(return_value=True))
        self.jobs = Mock(
            execute=AsyncMock(
                return_value={"state": "starting", "message": "Starting the requested task."}
            )
        )
        self.audio = Mock(played_ms=0)
        self.chat = self.connect()

    def connect(self, backend="native", *, enabled=True, attached=True):
        settings = Settings(enabled=enabled, backend=backend, mode="openai")
        app = Controller(
            settings, Path("."), self.audio, Mock(), self.ui, self.jobs if attached else None
        )
        with patch("vela.controller.credential", return_value="example"):
            chat = app._connect()
        chat.rt.send = AsyncMock()
        return chat

    async def turn(self, *items, status="completed"):
        await self.chat.event({"type": "response.created", "response": {"id": "r"}})
        await self.chat.event(
            {
                "type": "response.done",
                "response": {"id": "r", "status": status, "output": list(items)},
            }
        )
        if self.chat.operation:
            await self.chat.operation

    def tools(self):
        return {tool["name"]: tool for tool in self.chat.rt._session["tools"]}

    def test_audio_choice_is_independent_of_desktop_engine(self):
        for label in ("native", "lite", "chatgpt"):
            self.assertEqual(self.connect(label).rt._session["audio"]["output"]["voice"], "marin")
            app = Controller(
                Settings(enabled=True, backend=label),
                Path("."),
                self.audio,
                Mock(),
                self.ui,
                self.jobs,
            )
            with patch("vela.controller.credential", return_value="example"):
                chat = app._connect()
            self.assertEqual(chat.rt._session["output_modalities"], ["text"])
            self.assertIsNotNone(chat.tts)

    async def test_native_reviews_and_dispatches_once(self):
        schema = self.tools()["desktop_task"]["parameters"]
        self.assertEqual(schema["required"], ["instruction"])
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("job_resume", self.tools())
        self.assertIn("job_pause", self.tools())
        await self.turn(request(instruction="  " + GOAL + "  "))
        await self.turn(request())
        self.ui.confirm.assert_awaited_once_with("desktop_task", GOAL)
        self.jobs.execute.assert_awaited_once_with(
            "desktop_task", instruction=GOAL, request_id="call-1"
        )
        self.assertNotIn(GOAL, str(self.chat.rt.send.await_args_list))

    async def test_lite_and_disabled_reject_even_if_provider_attempts_calls(self):
        for backend, enabled, attached in [
            ("chatgpt", True, True),
            ("lite", True, True),
            ("native", False, True),
            ("native", True, False),
        ]:
            with self.subTest(backend=backend, enabled=enabled, attached=attached):
                self.chat = self.connect(backend, enabled=enabled, attached=attached)
                self.assertEqual("demo_check" in self.tools(), enabled and attached)
                for name in ("desktop_task", "job_pause", "job_resume"):
                    self.assertNotIn(name, self.tools())
                    item = request(cid=name)
                    if name != "desktop_task":
                        item.update(name=name, arguments="{}")
                    await self.turn(item)
        self.jobs.execute.assert_not_called()
        self.ui.confirm.assert_not_called()

    async def test_decline_cancellation_and_parallel_calls_do_not_start_tasks(self):
        self.ui.confirm.return_value = False
        await self.turn(request(cid="a"), status="cancelled")
        await self.turn(request(cid="b"), request(cid="c"))
        await self.turn(request(cid="d"))
        await self.turn(request(cid="d"))
        self.ui.confirm.assert_awaited_once_with("desktop_task", GOAL)
        self.jobs.execute.assert_not_called()

    async def test_invalid_requests_never_reach_confirmation(self):
        for i, value in enumerate(
            (None, [], {}, 22, "", " ", "a" * 1501, "one\ntwo", "a\x00b", "a\u202eb", "a\ud800b")
        ):
            await self.turn(request(cid=str(i), instruction=value))
        await self.turn(request(cid="x", approve_tools=True))
        await self.turn(request(cid="y", target="another"))
        await self.turn(dict(request(cid="z"), arguments='{"instruction":"a","instruction":"b"}'))
        await self.turn(dict(request(cid="approve"), name="job_approve", arguments="{}"))
        self.ui.confirm.assert_not_called()
        self.jobs.execute.assert_not_called()

    async def test_full_length_escaped_unicode_instruction(self):
        text = "🗂" * 1500
        await self.turn(request(instruction=text))
        self.ui.confirm.assert_awaited_once_with("desktop_task", text)
        self.jobs.execute.assert_awaited_once_with(
            "desktop_task", instruction=text, request_id="call-1"
        )

    async def test_interrupted_review_cannot_start_a_task(self):
        opened, finished = asyncio.Event(), asyncio.Event()

        async def delayed_approval(*args):
            opened.set()
            await finished.wait()
            return True

        self.ui.confirm.side_effect = delayed_approval
        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            group.create_task(self.turn(request()))
            await opened.wait()
            await self.chat.event({"type": "input_audio_buffer.speech_started"})
            self.ui.dismiss.assert_called_once()
            finished.set()
        self.jobs.execute.assert_not_called()
