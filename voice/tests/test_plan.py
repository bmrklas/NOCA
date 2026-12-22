# SPDX-License-Identifier: Apache-2.0
"""Validate plan routing and consent without network access or a display."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from vela.app import Window
from vela.plan import API, LIMIT, Plan, PlanError
from vela.settings import Settings


def stream(*events):
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream; charset=utf-8"},
        content="".join(
            "event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n" for event in events
        )
        + "data: [DONE]\n\n",
    )


DELTA = {"type": "response.output_text.delta", "delta": "REPORT_VISIBLE"}
DONE = {"type": "response.completed", "response": {"status": "completed"}}


class PlanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.auth = SimpleNamespace(
            selected="user1", connected=True, token=AsyncMock(return_value="oauth-example")
        )
        self.notify = Mock()
        self.queue = []
        self.calls = []
        self.catalog = [
            {"visibility": "list", "slug": "z", "display_name": "First"},
            {"visibility": "hidden", "slug": "secret"},
            {"visibility": "list", "slug": "a", "display_name": "Second"},
        ]
        self.plan = Plan(self.auth, self.notify, transport=httpx.MockTransport(self.handler))

    def handler(self, request):
        self.assertEqual(request.headers["Authorization"], "Bearer oauth-example")
        self.calls.append(request)
        if request.method == "GET":
            self.assertEqual(str(request.url), API + "/models")
            return httpx.Response(200, json={"models": self.catalog})
        self.assertEqual(str(request.url), API + "/responses")
        self.assertEqual(request.method, "POST")
        return self.queue.pop(0)

    async def test_catalog_visibility_order_and_account_binding(self):
        await self.plan.refresh()
        self.assertEqual(list(self.plan.choices.items()), [("z", "First"), ("a", "Second")])
        self.assertEqual(self.plan.model, "z")
        with self.assertRaises(PlanError):
            self.plan.pick("secret")
        self.plan.pick("a")
        self.auth.selected = "user2"
        self.assertFalse(self.plan.ready)
        with self.assertRaises(PlanError):
            await self.plan.ask("test")
        self.assertEqual(len(self.calls), 1)
        await self.plan.refresh()
        self.assertEqual(self.plan.model, "z")
        self.auth.connected = False
        with self.assertRaises(PlanError):
            await self.plan.refresh()
        self.assertEqual(len(self.calls), 2)

    async def test_account_swap_during_token_renewal_prevents_send(self):
        await self.plan.refresh()

        async def swap():
            self.auth.selected = "other"
            return "other-token"

        self.auth.token.side_effect = swap
        with self.assertRaises(PlanError):
            await self.plan.ask("private")
        self.assertEqual(len(self.calls), 1)

    async def test_text_only_and_no_history(self):
        await self.plan.refresh()
        self.queue.append(
            stream(
                {
                    "type": "response.completed",
                    "response": {
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": "hello"}],
                            }
                        ]
                    },
                }
            )
        )
        self.assertEqual(await self.plan.ask("test"), "hello")
        body = json.loads(self.calls[-1].content)
        self.assertEqual(set(body), {"model", "input", "instructions", "store", "stream"})
        self.assertEqual(
            body["input"], [{"role": "user", "content": [{"type": "input_text", "text": "test"}]}]
        )

    async def test_image_uses_selected_model_and_one_request(self):
        self.queue.append(stream(DELTA, DONE))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "never-use-this"}):
            await self.plan.refresh()
            self.plan.pick("a")
            self.assertEqual(await self.plan.inspect("report_visible", "YWJj"), "REPORT_VISIBLE")
        self.assertEqual(len(self.calls), 2)
        body = json.loads(self.calls[-1].content)
        self.assertEqual(body["model"], "a")
        self.assertIs(body["stream"], True)
        self.assertIs(body["store"], False)
        parts = body["input"][0]["content"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(
            parts[1], {"type": "input_image", "image_url": "data:image/png;base64,YWJj"}
        )
        self.assertNotIn("tools", body)

    async def test_late_quota_rejects_output_and_locks_until_refresh(self):
        await self.plan.refresh()
        self.queue.append(
            stream(
                DELTA,
                {
                    "type": "response.failed",
                    "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}},
                },
            )
        )
        with self.assertRaises(PlanError):
            await self.plan.inspect("report_visible", "image")
        self.notify.assert_called_once_with(LIMIT)
        self.assertFalse(self.plan.ready)
        with self.assertRaises(PlanError):
            await self.plan.ask("second")
        self.assertEqual(len(self.calls), 2)
        await self.plan.refresh()
        self.assertTrue(self.plan.ready)

    async def test_closed_incomplete_and_malformed_streams(self):
        await self.plan.refresh()
        for failure in [
            stream(DELTA),
            stream(DELTA, {"type": "response.incomplete"}),
            stream(DELTA, {"type": "response.completed", "response": {"status": "failed"}}),
            httpx.Response(200, text="bad response"),
        ]:
            self.queue.append(failure)
            with self.assertRaises(PlanError):
                await self.plan.ask("test")
        self.assertEqual(len(self.calls), 5)

    async def test_no_redirect_retries_or_api_key_fallback(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "never-use-this"}):
            await self.plan.refresh()
            for status in (307, 401, 403, 429):
                self.queue.append(
                    httpx.Response(
                        status,
                        headers={"location": "https://example.invalid"},
                        json={"error": {"message": "sensitive"}},
                    )
                )
                with self.assertRaises(PlanError) as error:
                    await self.plan.ask("test")
                self.assertNotIn("sensitive", str(error.exception))
            self.assertEqual(len(self.calls), 5)
            self.assertTrue(self.plan.limited)

    async def test_disabled_by_default_and_explicit_backend(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertFalse(Settings.load(root).enabled)
            self.assertEqual(Settings.load(root).backend, "native")
            p = root / "config.toml"
            p.write_text('[noca]\nenabled=true\nbackend="chatgpt"\n')
            self.assertEqual(Settings.load(root).backend, "chatgpt")
            p.write_text('[noca]\nbackend="other"\n')
            with self.assertRaises(ValueError):
                Settings.load(root)

    async def test_unconnected_or_declined_check_never_captures(self):
        window = Window.__new__(Window)
        window.dialog = window.panel = window.plan = None
        window.using_plan = True
        window.update_plan = window.say = window.job = Mock()
        execute = AsyncMock(return_value={"message": "checked"})
        window.controller = SimpleNamespace(jobs=SimpleNamespace(execute=execute))
        await window._manual_check("report_visible")
        window.confirm = AsyncMock(return_value=False)
        await window._manual_check("report_visible")
        execute.assert_not_awaited()
        window.confirm.return_value = True
        await window._manual_check("app_version")
        execute.assert_awaited_once()
        self.assertEqual(execute.await_args.kwargs["scenario"], "app_version")
        self.assertTrue(execute.await_args.kwargs["request_id"])
