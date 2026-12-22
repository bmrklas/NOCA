# SPDX-License-Identifier: Apache-2.0
"""Supervised Standard tasks, using synthetic CLI payloads only."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from vela.jobs import Jobs, valid_instruction
from vela.lite_jobs import LiteJobs


class NativeTaskTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sandbox = {
            "id": "native-demo",
            "interface": "regular",
            "agent_runtime": "native",
            "linked_vm": "windows",
            "state": "ready",
        }
        self.tasks = []
        self.cli = AsyncMock(side_effect=self.command)
        self.reopen()

    def reopen(self):
        self.jobs = Jobs("native-demo", "windows", self.root)
        self.jobs._cli = self.cli

    def command(self, group, action, sandbox, *args, structured=True):
        self.assertEqual(sandbox, "native-demo")
        self.assertNotIn("--approve-tools", args)
        self.assertNotIn("--decision", args)
        if group == "sandbox":
            self.assertEqual(action, "info")
            return {"sandbox": self.sandbox}
        self.assertEqual(group, "task")
        if action == "list":
            return {"tasks": self.tasks}
        self.assertEqual(args[:2], ("--task-id", self.jobs.task_id))
        if action == "status":
            return self.tasks[-1]
        self.assertFalse(structured)
        if len(args) == 4:
            self.assertEqual((action, args[2]), ("start", "--query"))
            self.assertFalse(args[3].startswith("-"))
            self.tasks.append({"task_id": args[1], "query": args[3], "requests": []})
        else:
            self.assertEqual(len(args), 2)
        self.tasks[-1]["state"] = {"start": "running", "pause": "paused", "stop": "stopped"}[action]
        return {}

    async def start(self, instruction="Open File Explorer and find synthetic.edf.", **extra):
        return await self.jobs.execute(
            "desktop_task", instruction=instruction, request_id="unique-call-1", **extra
        )

    async def test_validation_precedes_all_cli_work(self):
        for invalid in (
            None,
            1,
            {},
            "",
            "  ",
            "\r",
            "a\nb",
            "a\0b",
            "a\t",
            "a\u202eb",
            "a\udfff",
            "z" * 1501,
        ):
            with self.subTest(invalid=repr(invalid)[:16]):
                self.assertFalse(valid_instruction(invalid))
                self.assertEqual((await self.start(invalid))["state"], "blocked")
        for field in ("target", "sandbox", "query", "scenario", "approve_tools", "model"):
            self.assertFalse((await self.start(**{field: "extra"}))["ok"])
        for kwargs in ({}, {"request_id": None}, {"request_id": " "}, {"request_id": "a" * 257}):
            self.assertFalse(
                (await self.jobs.execute("desktop_task", instruction="x", **kwargs))["ok"]
            )
        self.assertTrue(valid_instruction("ä" * 1500))
        self.cli.assert_not_called()

    async def test_wsl_uses_one_literal_query_and_never_supplies_approval_flags(self):
        jobs = Jobs(
            "native-demo", "windows", self.root, distro="Ubuntu", executable="/usr/bin/noca"
        )
        instruction = (
            r"""--approve-tools --task-id other "play C:\Demo\ABC.edf" & $(echo test) 'β'"""
        )

        def response(data):
            proc = AsyncMock()
            proc.returncode = 0
            proc.stdout.read.side_effect = [json.dumps(data).encode(), b""]
            proc.wait.return_value = 0
            return proc

        with patch(
            "asyncio.create_subprocess_exec",
            side_effect=[
                response({"sandbox": self.sandbox}),
                response({"tasks": []}),
                response({}),
            ],
        ) as spawn:
            result = await jobs.execute(
                "desktop_task", instruction=instruction, request_id="voice-1"
            )
        self.assertEqual(result["state"], "starting")
        args = spawn.call_args.args
        self.assertEqual(
            args[:-1],
            (
                "wsl.exe",
                "--distribution",
                "Ubuntu",
                "--exec",
                "/usr/bin/noca",
                "--output",
                "json",
                "task",
                "start",
                "native-demo",
                "--task-id",
                jobs.task_id,
                "--query",
            ),
        )
        self.assertTrue(args[-1].endswith(instruction))
        self.assertFalse(args[-1].startswith("-"))
        self.assertNotIn("--approve-tools", args)

    async def test_target_runtime_and_activity_gates(self):
        for key, bad in (
            ("id", "other"),
            ("linked_vm", "other"),
            ("agent_runtime", "codex"),
            ("interface", "lite"),
            ("state", "stopped"),
        ):
            with patch.dict(self.sandbox, {key: bad}):
                self.assertEqual((await self.start())["state"], "blocked")
        self.assertEqual(self.tasks, [])
        self.tasks.append({"state": "awaiting_feedback", "task_id": "foreign"})
        self.assertEqual((await self.start())["state"], "blocked")
        self.assertEqual((await self.jobs.execute("job_stop"))["state"], "idle")
        self.assertEqual(len(self.tasks), 1)

    async def test_race_restart_identity_and_dedup(self):
        submitted = await asyncio.gather(self.start(), self.start())
        self.assertEqual(sum(item["ok"] for item in submitted), 1)
        self.assertEqual(len(self.tasks), 1)
        data = (self.root / "jobs.sqlite3").read_bytes()
        for text in (b"synthetic.edf", b"unique-call-1"):
            self.assertNotIn(text, data)
        task_id = self.jobs.task_id
        self.reopen()
        self.assertEqual(self.jobs.task_id, task_id)
        self.assertEqual((await self.jobs.execute("job_status"))["state"], "running")
        self.assertEqual((await self.jobs.execute("job_pause"))["state"], "paused")
        self.tasks[-1]["requests"] = [{"status": "pending"}]
        self.assertEqual((await self.jobs.execute("job_resume"))["state"], "blocked")
        self.tasks[-1]["requests"] = []
        self.assertEqual((await self.jobs.execute("job_resume"))["state"], "running")
        self.assertEqual((await self.jobs.execute("job_stop"))["state"], "stopped")
        self.assertEqual(
            (await self.start("Change the prompt on a repeated call"))["state"], "blocked"
        )
        self.assertEqual(len(self.tasks), 1)

    async def test_mismatch_blocks_controls(self):
        await self.start()
        for field in ("query", "task_id"):
            with patch.dict(self.tasks[-1], {field: "different"}):
                self.assertEqual((await self.jobs.execute("job_stop"))["state"], "unknown")
                self.assertEqual(self.tasks[-1]["state"], "running")
        with patch.dict(self.sandbox, linked_vm="replaced"):
            self.assertEqual((await self.jobs.execute("job_pause"))["state"], "blocked")

    async def test_no_arbitrary_text_or_evidence_to_voice(self):
        await self.start("Open classified.txt in Notepad")
        task = self.tasks[-1]
        task.update(
            state="awaiting_feedback", requests=[{"status": "pending", "payload": "private"}]
        )
        self.assertIn("approval", (await self.jobs.execute("job_status"))["message"])
        task.update(state="completed", final={"conclusion": "raw output from the desktop"})
        result = await self.jobs.execute("job_result")
        self.assertEqual(result["state"], "completed")
        self.assertIn("local NOCA console", result["message"])
        for text in ("classified", "private", "raw output", "Notepad"):
            self.assertNotIn(text, str(result))

    async def test_no_replay_after_uncertain_launch(self):
        self.cli.side_effect = [{"sandbox": self.sandbox}, {"tasks": []}, TimeoutError("secret")]
        reply = await self.start()
        self.assertEqual(reply["state"], "unknown")
        self.assertNotIn("secret", str(reply))
        self.reopen()
        self.cli.side_effect = self.command
        self.assertEqual((await self.start())["state"], "unknown")
        self.assertEqual(self.tasks, [])

    async def test_lite_rejects_native_operation(self):
        infer = AsyncMock()
        self.jobs = LiteJobs("native-demo", "windows", self.root, infer=infer)
        self.jobs._cli = self.cli
        self.assertEqual((await self.start())["state"], "blocked")
        self.cli.assert_not_called()
        infer.assert_not_called()
