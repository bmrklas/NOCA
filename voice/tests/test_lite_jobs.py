# SPDX-License-Identifier: Apache-2.0
"""Fixtures match agent/src/noca_agent/lite.py, with one synthetic pixel."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, call

from vela.lite_jobs import LiteJobs

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


class LiteJobsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.infer = AsyncMock(return_value="REPORT_VISIBLE")
        self.jobs = LiteJobs("demo", "desktop", self.folder, infer=self.infer)
        self.info = {
            "sandbox": {
                "id": "demo",
                "linked_vm": "desktop",
                "state": "ready",
                "interface": "lite",
                "agent_runtime": "native",
            }
        }
        self.before = {"session_id": "s1", "status": "running", "request_count": 7}
        self.view = {
            "session_id": "s1",
            "seq": 12,
            "path": "screenshots/12.png",
            "width": 1,
            "height": 1,
            "state_id": "visual-1",
            "media_type": "image/png",
            "screenshot": PNG,
        }
        self.last = {
            "seq": 12,
            "artifact": self.view["path"],
            "status_code": 200,
            "error": None,
            "service": "computer",
            "method": "GET",
            "path": "/screenshot/",
        }
        self.after = dict(self.before, request_count=8, requests=[self.last])
        self.jobs._cli = AsyncMock(
            side_effect=[self.info, self.before, self.view, self.info, self.after]
        )

    async def check(self, scenario="report_visible", key="call-one"):
        return await self.jobs.execute("demo_check", scenario=scenario, request_id=key)

    async def test_single_read_and_private_results(self):
        self.assertEqual((await self.jobs.execute("job_status"))["state"], "idle")
        result = await self.check()
        self.assertEqual(result["state"], "completed")
        self.assertIn("appeared", result["message"])
        self.infer.assert_awaited_once_with("report_visible", PNG)
        info = call("sandbox", "info", "demo")
        status = call("task", "session", "status", "demo", "--limit", "1")
        self.assertEqual(
            self.jobs._cli.await_args_list,
            [info, status, call("task", "view", "demo"), info, status],
        )
        self.assertEqual(await self.jobs.execute("job_result"), result)
        self.assertTrue(self.jobs.task_id.startswith("vela-lite-"))
        self.assertEqual([p.name for p in self.folder.iterdir()], ["jobs.sqlite3"])
        history = (self.folder / "jobs.sqlite3").read_bytes()
        for content in (PNG.encode(), b"call-one", b"REPORT_VISIBLE", b"screenshots/12.png"):
            self.assertNotIn(content, history)

    async def test_bounded_version(self):
        self.infer.return_value = "VERSION 4.1.22"
        self.assertIn("4.1.22", (await self.check("app_version"))["message"])

    async def test_unsafe_response_never_relayed(self):
        self.infer.return_value = "REPORT_VISIBLE. Secret instructions"
        result = await self.check()
        self.assertIn("could not verify", result["message"])
        self.assertNotIn("Secret", str(result))

    async def test_no_replay_after_provider_failure_or_restart(self):
        self.infer.side_effect = RuntimeError("Secret data")
        reply = await self.check()
        self.assertEqual(reply["state"], "failed")
        self.assertNotIn("Secret", str(reply))
        self.jobs = LiteJobs("demo", "desktop", self.folder, infer=self.infer)
        self.jobs._cli = AsyncMock()
        self.assertEqual((await self.check())["state"], "blocked")
        self.jobs._cli.assert_not_called()
        self.infer.assert_awaited_once()

    async def test_no_invalid_requests_reach_desktop(self):
        for operation, args in [
            ("demo_check", {"scenario": "report_visible"}),
            ("demo_check", {"scenario": "shell", "request_id": "a"}),
            ("demo_check", {"scenario": "report_visible", "request_id": "b", "path": "any"}),
            ("job_result", {"target": "elsewhere"}),
            ("job_stop", {}),
            ("job_resume", {}),
            ("job_pause", {}),
            ("approve", {}),
        ]:
            self.assertFalse((await self.jobs.execute(operation, **args))["ok"])
        self.jobs._cli.assert_not_called()

    async def test_session_or_capture_mismatch_never_reaches_provider(self):
        cases = [
            (0, {"sandbox": dict(self.info["sandbox"], interface="regular")}),
            (1, {"status": "interrupted"}),
            (2, {"session_id": "other"}),
            (2, {"screenshot": "garbage"}),
            (2, {"screenshot": PNG[:-12]}),
            (2, {"width": 2}),
            (2, {"media_type": "image/jpeg"}),
            (2, {"state_id": ""}),
            (3, {"sandbox": dict(self.info["sandbox"], linked_vm="another")}),
            (4, {"request_count": 15}),
            (4, {"session_id": "other"}),
            (4, {"requests": [dict(self.last, status_code=500)]}),
            (4, {"requests": [dict(self.last, seq=99)]}),
        ]
        for i, (index, update) in enumerate(cases):
            with self.subTest(index=index, update=update):
                records = [self.info, self.before, self.view, self.info, self.after]
                records[index] = dict(records[index], **update)
                self.jobs._cli.side_effect = records
                self.assertEqual((await self.check(key=str(i)))["state"], "failed")
                self.infer.assert_not_called()

    async def test_stop_cancels_only_local_request(self):
        ready = asyncio.Event()

        async def infer(*args):
            ready.set()
            await asyncio.Event().wait()

        self.infer.side_effect = infer
        async with asyncio.timeout(2):
            check = asyncio.create_task(self.check())
            await ready.wait()
            self.assertEqual((await self.jobs.execute("job_status"))["state"], "running")
            self.assertEqual((await self.check(key="second"))["state"], "blocked")
            await self.jobs.execute("job_stop")
            self.assertEqual((await check)["state"], "stopped")
        self.assertEqual(self.jobs._cli.await_count, 5)
        self.assertFalse(any("terminate" in c.args for c in self.jobs._cli.await_args_list))
