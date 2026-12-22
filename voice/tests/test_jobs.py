# SPDX-License-Identifier: Apache-2.0
"""Synthetic NOCA CLI responses with the native task/store schema."""

import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from vela.jobs import Jobs


class JobsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.jobs = Jobs("demo", "desktop", self.root)
        self.info = {
            "sandbox": {
                "id": "demo",
                "interface": "regular",
                "state": "ready",
                "linked_vm": "desktop",
                "agent_runtime": "native",
            }
        }
        self.tasks = []
        self.cli = AsyncMock(side_effect=self.fixture)
        self.jobs._cli = self.cli

    def fixture(self, group, command, sandbox, *args, structured=True):
        self.assertEqual(sandbox, "demo")
        if group == "sandbox":
            self.assertEqual(command, "info")
            return self.info
        self.assertEqual(group, "task")
        if command == "list":
            return {"tasks": self.tasks}
        self.assertEqual(args[:2], ("--task-id", self.jobs.task_id))
        self.assertNotIn("--approve-tools", args)
        if command == "start" and len(args) > 2:
            self.assertEqual(args[2], "--query")
            self.tasks.append(
                {"task_id": args[1], "state": "running", "requests": [], "query": args[3]}
            )
        if command in ("status", "result"):
            return self.tasks[-1]
        self.assertFalse(structured)
        self.tasks[-1]["state"] = {"pause": "paused", "stop": "stopped", "start": "running"}[
            command
        ]
        return {}

    async def start(self, scenario="report_visible"):
        return await self.jobs.execute("demo_check", scenario=scenario, request_id="call_demo")

    async def test_invalid_arguments_never_reach_cli(self):
        for call, args in [
            ("job_status", {"args": ["--approve-tools"]}),
            ("approve", {}),
            ("demo_check", {"scenario": "shell"}),
            ("demo_check", {"scenario": "app_version", "target": "elsewhere"}),
        ]:
            self.assertFalse((await self.jobs.execute(call, **args))["ok"])
        self.cli.assert_not_called()
        for name in ("--help", "name; bad", "a/b", ""):
            with self.assertRaises(ValueError):
                Jobs(name, "desktop", self.root)

    async def test_target_or_runtime_mismatch(self):
        for field, bad in (
            ("id", "elsewhere"),
            ("linked_vm", "elsewhere"),
            ("agent_runtime", "codex"),
            ("interface", "lite"),
        ):
            with patch.dict(self.info["sandbox"], {field: bad}):
                self.assertFalse((await self.start())["ok"])
        self.assertFalse(self.tasks)

    async def test_busy_sandbox_and_no_cross_task_controls(self):
        self.tasks.append({"state": "paused", "task_id": "foreign"})
        self.assertEqual((await self.start())["state"], "blocked")
        self.assertEqual((await self.jobs.execute("job_stop"))["state"], "idle")
        self.assertEqual(self.tasks[-1]["state"], "paused")

    async def test_dedup_after_restart_and_controls(self):
        self.assertEqual((await self.start())["state"], "starting")
        self.jobs = Jobs("demo", "desktop", self.root)
        self.jobs._cli = self.cli
        self.assertEqual((await self.jobs.execute("job_status"))["state"], "running")
        self.assertEqual((await self.jobs.execute("job_pause"))["state"], "paused")
        self.assertEqual((await self.jobs.execute("job_resume"))["state"], "running")
        self.assertEqual((await self.jobs.execute("job_stop"))["state"], "stopped")
        self.assertFalse((await self.start())["ok"])
        self.assertEqual(len(self.tasks), 1)
        self.assertFalse(Jobs("demo", "other", self.root).task_id)

    async def test_concurrent_dispatch_is_single(self):
        responses = await asyncio.gather(self.start(), self.start())
        self.assertEqual(len(self.tasks), 1)
        self.assertEqual(sum(r["ok"] for r in responses), 1)

    async def test_cannot_approve_via_resume_or_spoof_identity(self):
        await self.start()
        item = self.tasks[-1]
        item.update(state="paused", requests=[{"status": "pending"}])
        self.assertFalse((await self.jobs.execute("job_resume"))["ok"])
        item.update(state="awaiting_feedback")
        self.assertIn("local NOCA", (await self.jobs.execute("job_status"))["message"])
        item.update(task_id="another")
        self.assertFalse((await self.jobs.execute("job_stop"))["ok"])
        self.assertEqual(item["state"], "awaiting_feedback")

    async def test_lost_ack_never_resubmits(self):
        self.cli.side_effect = [self.info, {"tasks": []}, TimeoutError("secret")]
        reply = await self.start()
        self.assertEqual(reply["state"], "unknown")
        self.assertNotIn("secret", str(reply))
        self.assertTrue(self.jobs.task_id)
        self.cli.side_effect = self.fixture
        self.assertFalse((await self.start())["ok"])
        self.assertEqual(self.tasks, [])

    async def test_evidence_gates_and_fixed_vocabulary(self):
        await self.start()
        item = self.tasks[-1]
        item.update(
            state="completed",
            missing_artifacts=[],
            final={
                "conclusion": "REPORT_VISIBLE",
                "requirements": [
                    {"status": "satisfied", "evidence": [{"step_id": "s", "observation_id": "o"}]}
                ],
            },
            steps=[
                {
                    "step_id": "s",
                    "status": "completed",
                    "observations": [{"id": "o", "tool": "computer", "artifacts": ["image.png"]}],
                }
            ],
        )
        self.assertIn("visible demo", (await self.jobs.execute("job_result"))["message"])
        item["missing_artifacts"] = ["image.png"]
        self.assertIn("could not verify", (await self.jobs.execute("job_result"))["message"])
        item["missing_artifacts"] = []
        item["final"]["conclusion"] = "REPORT_VISIBLE secret"
        self.assertNotIn("secret", str(await self.jobs.execute("job_result")))
        item["final"]["conclusion"] = "REPORT_VISIBLE"
        item["steps"][0]["observations"][0]["id"] = "wrong"
        self.assertIn("could not verify", (await self.jobs.execute("job_result"))["message"])

    async def test_actual_argv_and_credential_isolation(self):
        jobs = Jobs("demo", "desktop", self.root, distro="Ubuntu", executable="/opt/bin/noca")
        proc = AsyncMock()
        proc.returncode = 0
        proc.wait.return_value = 0
        proc.stdout.read.side_effect = [b'{"sandbox": {}}', b""]
        with (
            patch.dict(os.environ, OPENAI_API_KEY="private", ELEVENLABS_API_KEY="private"),
            patch("asyncio.create_subprocess_exec", return_value=proc) as spawn,
        ):
            self.assertEqual(await jobs._cli("sandbox", "info", "demo"), {"sandbox": {}})
            self.assertEqual(
                spawn.call_args.args,
                (
                    "wsl.exe",
                    "--distribution",
                    "Ubuntu",
                    "--exec",
                    "/opt/bin/noca",
                    "--output",
                    "json",
                    "sandbox",
                    "info",
                    "demo",
                ),
            )
            self.assertNotIn("OPENAI_API_KEY", spawn.call_args.kwargs["env"])
            self.assertNotIn("ELEVENLABS_API_KEY", spawn.call_args.kwargs["env"])

    async def test_native_subprocess_handles_malformed_output_and_failures(self):
        jobs = Jobs("demo", "desktop", self.root)
        for code in ("print('not json')", "print('[1]')", "raise SystemExit(1)"):
            jobs._prefix = [sys.executable, "-c", code]
            self.assertEqual(
                (await jobs.execute("demo_check", scenario="app_version"))["state"], "unknown"
            )
            self.assertFalse(jobs.task_id)
