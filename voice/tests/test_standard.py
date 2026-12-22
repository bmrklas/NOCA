# SPDX-License-Identifier: Apache-2.0
"""Offline tests for the opt-in subscription provider and its launch guards."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from vela.app import Window
from vela.plan import Plan, PlanError
from vela.settings import Settings
from vela.standard import LOCAL_URL, MAX_CALLS, ModelSession, PlanJobs, PROVIDER


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.auth = SimpleNamespace(
            connected=True, selected="one", token=AsyncMock(return_value="oauth-synthetic")
        )
        self.notify = Mock()
        self.events = []
        self.calls = []
        self.plan = Plan(self.auth, self.notify, transport=httpx.MockTransport(self.provider))
        self.plan.owner = "one"
        self.plan.model = "selected"
        self.plan.choices = {"selected": "Selected", "two": "Other"}
        self.session = ModelSession(self.plan, "", self.notify)
        self.chat = {
            "model": PROVIDER,
            "messages": [{"role": "user", "content": "Read the demo version."}],
        }

    def provider(self, request):
        self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
        self.assertEqual(request.headers["authorization"], "Bearer oauth-synthetic")
        body = json.loads(request.content)
        self.calls.append(body)
        self.assertEqual(body["model"], "selected")
        self.assertTrue(body["stream"])
        self.assertFalse(body["store"])
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text="".join("data: " + json.dumps(event) + "\n\n" for event in self.events),
        )

    async def test_subscription_path_for_chat_json_and_sse(self):
        self.events = [
            {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "done"}]}
                    ],
                },
            }
        ]
        with patch.dict(os.environ, {"OPENAI_API_KEY": "unused-api-key"}):
            flag, data = await self.session.answer(self.chat)
            self.assertEqual(flag, b"J")
            self.assertEqual(json.loads(data)["choices"][0]["message"]["content"], "done")
            flag, data = await self.session.answer(dict(self.chat, stream=True))
            self.assertEqual(flag, b"S")
            self.assertIn(b"data: [DONE]", data)
            self.assertEqual(self.session.requests, 2)

    async def test_late_failure_disables_plan_without_returning_any_tools(self):
        self.events = [
            {"type": "response.output_item.done", "item": {"type": "function_call"}},
            {
                "type": "response.failed",
                "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}},
            },
        ]
        for _ in range(2):
            with self.assertRaises(PlanError):
                await self.session.answer(self.chat)
        self.assertTrue(self.plan.limited)
        self.assertEqual(len(self.calls), 1)

    async def test_limits_wrong_alias_and_changed_identity_block_before_call(self):
        with self.assertRaises(ValueError):
            await self.session.answer(dict(self.chat, model="paid"))
        self.plan.pick("two")
        with self.assertRaises(PlanError):
            await self.session.answer(self.chat)
        self.plan.pick("selected")
        self.auth.selected = "other"
        with self.assertRaises(PlanError):
            await self.session.answer(self.chat)
        self.auth.selected = "one"
        self.session.requests = MAX_CALLS
        with self.assertRaises(PlanError):
            await self.session.answer(self.chat)
        self.auth.token.assert_not_awaited()

    async def test_deltas_without_final_response_are_never_actionable(self):
        for events in [
            [{"type": "response.output_text.delta", "delta": "try something"}],
            [{"type": "response.completed", "response": {"status": "completed"}}],
            [{"type": "response.completed", "response": {"output": []}}],
        ]:
            self.events = events
            with self.assertRaises(PlanError):
                await self.session.answer(self.chat)


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plan = SimpleNamespace(ready=True)
        self.jobs = PlanJobs(
            "demo", "windows", self.root, get_plan=lambda: self.plan, notify=Mock()
        )
        self.sandbox = {
            "id": "demo",
            "linked_vm": "windows",
            "interface": "regular",
            "agent_runtime": "native",
            "state": "ready",
            "parser_enabled": False,
        }
        self.provider = {
            "name": PROVIDER,
            "type": "local",
            "key_label": "NOCA_VELA_LOCAL_KEY",
            "endpoint": LOCAL_URL,
        }
        self.routes = [
            {"alias": alias, "model": PROVIDER, "provider": PROVIDER, "capability": "chat"}
            for alias in ("noca/planning", "noca/general")
        ]
        self.status = {"healthy": True, "routes": 2, "providers": 1, "listen": "127.0.0.1:8090"}
        self.sandboxes = [self.sandbox]
        self.tasks = []
        self.jobs._cli = AsyncMock(side_effect=self.cli)
        self.session = SimpleNamespace(active=True, start=AsyncMock(), close=AsyncMock())
        self.launch = self.enterContext(
            patch("vela.standard.ModelSession", return_value=self.session)
        )

    def cli(self, *args, structured=True):
        if args == ("sandbox", "info", "demo"):
            return {"sandbox": self.sandbox}
        if args == ("sandbox", "list"):
            return {"sandboxes": self.sandboxes}
        if args == ("router", "route", "list"):
            return {"routes": self.routes}
        if args == ("router", "provider", "list"):
            return {"providers": [self.provider]}
        if args == ("router", "status"):
            return self.status
        if args == ("task", "list", "demo"):
            return {"tasks": self.tasks}
        if args[:3] == ("task", "start", "demo"):
            self.assertFalse(structured)
            self.assertNotIn("--approve-tools", args)
            self.tasks.append(
                {"task_id": args[4], "query": args[6], "state": "running", "requests": []}
            )
            return {}
        if args[:3] == ("task", "status", "demo"):
            return self.tasks[-1]
        self.fail(f"Unexpected CLI request {args[:2]}")

    async def start(self):
        return await self.jobs.execute(
            "desktop_task", instruction="Read the demo version", request_id="same"
        )

    async def test_off_by_default_standard_primary_lite_backward_compatible(self):
        settings = Settings.load(self.root)
        self.assertFalse(settings.enabled)
        self.assertFalse(settings.lite)
        for key in ("chatgpt", "lite"):
            (self.root / "config.toml").write_text(f'[noca]\nbackend="{key}"\nenabled=true\n')
            settings = Settings.load(self.root)
            self.assertTrue(settings.lite and settings.uses_plan)
        (self.root / "config.toml").write_text(
            '[noca]\nbackend="native"\nenabled=true\nreasoning="chatgpt"\n'
        )
        settings = Settings.load(self.root)
        self.assertTrue(settings.uses_plan)
        self.assertFalse(settings.lite)
        (self.root / "config.toml").write_text('[noca]\nreasoning="fallback"\n')
        with self.assertRaises(ValueError):
            Settings.load(self.root)

    async def test_dedicated_operator_required_no_api_fallback(self):
        for obj, change in [
            (self.provider, {"endpoint": "https://api.openai.com"}),
            (self.provider, {"type": "openai"}),
            (self.provider, {"key_label": "OPENAI_API_KEY"}),
            (self.routes[1], {"provider": "paid"}),
            (self.routes[0], {"model": "other"}),
            (self.status, {"healthy": False}),
            (self.status, {"listen": "0.0.0.0:8090"}),
            (self.sandbox, {"parser_enabled": True}),
        ]:
            with self.subTest(change=change), patch.dict(obj, change):
                self.assertEqual((await self.start())["state"], "blocked")
        self.sandboxes.append({"id": "additional"})
        self.assertEqual((await self.start())["state"], "blocked")
        self.launch.assert_not_called()
        self.assertFalse(self.tasks)

    async def test_busy_sandbox_or_missing_grant_never_opens_listener(self):
        self.tasks.append({"state": "running"})
        self.assertEqual((await self.start())["state"], "blocked")
        self.tasks.clear()
        self.plan.ready = False
        self.assertEqual((await self.start())["state"], "blocked")
        self.launch.assert_not_called()

    async def test_provider_only_lives_for_one_confirmed_task(self):
        self.assertEqual((await self.start())["state"], "starting")
        self.session.start.assert_awaited_once()
        self.assertTrue(self.jobs.connected)
        self.assertEqual((await self.start())["state"], "blocked")
        self.tasks[-1]["state"] = "completed"
        self.assertEqual((await self.jobs.execute("job_status"))["state"], "completed")
        self.session.close.assert_awaited_once()
        self.assertFalse(self.jobs.connected)
        self.assertEqual((await self.start())["state"], "blocked")
        self.launch.assert_called_once()

    async def test_dead_relay_blocks_launch_and_resume(self):
        self.session.start.side_effect = OSError("private data")
        reply = await self.start()
        self.assertEqual(reply["state"], "blocked")
        self.assertNotIn("private", str(reply))
        self.assertEqual((await self.jobs.execute("job_resume"))["state"], "blocked")
        self.assertFalse(self.tasks)
        self.assertFalse(self.jobs.task_id)

    async def test_manual_and_voice_share_approval_and_execution(self):
        ui = Window.__new__(Window)
        ui.controller = SimpleNamespace(jobs=self.jobs)
        ui.confirm = AsyncMock(return_value=False)
        ui.say = ui.update_plan = ui.job = Mock()
        ui.goal = Mock()
        await ui._manual_task("Open the demo")
        self.jobs._cli.assert_not_called()
        ui.confirm.assert_awaited_once_with("desktop_task", "Open the demo")
        ui.confirm.return_value = True
        await ui._manual_task("Open the demo")
        self.assertEqual(len(self.tasks), 1)
        self.assertTrue(self.tasks[0]["query"].endswith("Open the demo"))
        await self.jobs.close()
