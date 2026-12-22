# SPDX-License-Identifier: Apache-2.0
"""Opt-in NOCA Standard model provider. No OpenAI credentials leave Vela."""

import asyncio
import json
import os
from pathlib import Path

from .jobs import Jobs, _TERMINAL, _reply
from .plan_auth import PlanError
from .standard_protocol import from_responses, stream_chat, to_responses

PROVIDER = "vela-plan"
LOCAL_URL = "http://127.0.0.1:18189"
ERROR = b'{"error":{"message":"Vela could not complete this model request. Check Vela locally.","type":"invalid_request_error"}}'
MAX_CALLS = 60
MAX_SECONDS = 1200


class ModelSession:
    """Bound to one confirmed task, account and model. No listener between tasks."""

    def __init__(self, plan, distro, notify):
        self.plan, self.distro, self.notify = plan, distro, notify
        self.owner, self.model = plan.owner, plan.model
        self.requests = 0
        self.pump = self.process = None

    @property
    def active(self):
        return bool(self.pump and not self.pump.done())

    def check_account(self):
        if not self.plan.ready or self.plan.owner != self.owner or self.plan.model != self.model:
            raise PlanError(
                "ChatGPT plan unavailable or selection changed. Check sign-in and usage."
            )

    async def answer(self, chat):
        self.check_account()
        if self.requests >= MAX_CALLS:
            raise PlanError("Standard reached the 60-request limit for this task.")
        if not isinstance(chat, dict) or chat.get("model") != PROVIDER:
            raise ValueError("Unexpected Standard model alias")
        body = to_responses(chat, self.model)
        self.requests += 1
        completed = await self.plan._call(self.owner, body, full=True)
        self.check_account()
        result = from_responses(completed, chat)
        if chat.get("stream"):
            return b"S", stream_chat(result)
        return b"J", json.dumps(result, allow_nan=False).encode()

    async def start(self):
        self.check_account()
        source = Path(__file__).with_name("standard_relay.py").read_text(encoding="utf-8")
        prefix = ["wsl.exe", "--distribution", self.distro, "--exec"] if self.distro else []
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("OPENAI_", "ELEVENLABS_", "VELA_", "NOCA_VELA_"))
        }
        # Start our installed relay only. User and model content travels over isolated pipes.
        self.process = await asyncio.create_subprocess_exec(
            *prefix,
            "/usr/bin/python3",
            "-I",
            "-u",
            "-c",
            source,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        try:
            async with asyncio.timeout(12):
                if await self.process.stdout.readline() != b"READY\n":
                    raise PlanError(
                        "Standard provider unavailable. Check the WSL setup, local key and port 18189."
                    )
            self.pump = asyncio.create_task(self._pump())
        except BaseException:
            await self._close_process()
            raise

    async def _pump(self):
        proc = self.process
        try:
            async with asyncio.timeout(MAX_SECONDS):
                while True:
                    size = int.from_bytes(await proc.stdout.readexactly(4), "big")
                    if not 0 < size <= 32_000_000:
                        raise ValueError("Invalid provider frame")
                    raw = await proc.stdout.readexactly(size)
                    try:
                        flag, data = await self.answer(json.loads(raw))
                        if not 0 < len(data) <= 8_000_000:
                            raise ValueError("Invalid provider output size")
                    except PlanError as exc:
                        self.notify(str(exc))
                        flag, data = b"E", ERROR
                    except Exception:
                        self.notify(
                            "Unsupported Standard request or model response. Check model compatibility."
                        )
                        flag, data = b"E", ERROR
                    proc.stdin.write(flag + len(data).to_bytes(4, "big") + data)
                    await proc.stdin.drain()
                    if flag == b"E" or self.requests >= MAX_CALLS:
                        if self.requests >= MAX_CALLS:
                            self.notify("Standard reached 60 model requests. Check task status.")
                        return
        except TimeoutError:
            self.notify("Standard reached the 20-minute plan session limit. Check the NOCA task.")
        except Exception:
            self.notify("The local Standard provider disconnected. Check task status.")
        finally:
            await self._close_process()

    async def _close_process(self):
        proc = self.process
        if not proc:
            return
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 2)
        except TimeoutError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.wait()
        self.process = None

    async def close(self):
        if self.pump:
            self.pump.cancel()
            await asyncio.gather(self.pump, return_exceptions=True)
        await self._close_process()


class PlanJobs(Jobs):
    """Use only the dedicated Standard profile. Reject mixed or default paid routes."""

    def __init__(self, *args, get_plan, notify, distro="", **kwargs):
        super().__init__(*args, distro=distro, **kwargs)
        self.get_plan, self.notify, self.distro = get_plan, notify, distro
        self.provider = None
        self._gate = asyncio.Lock()

    @property
    def connected(self):
        return bool(self.provider and self.provider.active)

    async def verify(self):
        routes = (await self._cli("router", "route", "list"))["routes"]
        providers = (await self._cli("router", "provider", "list"))["providers"]
        status = await self._cli("router", "status")
        sandboxes = (await self._cli("sandbox", "list"))["sandboxes"]
        if (
            len(providers) != 1
            or len(routes) != 2
            or {r["alias"] for r in routes} != {"noca/planning", "noca/general"}
            or any(
                r["provider"] != PROVIDER
                or r["model"] != PROVIDER
                or r.get("capability", "chat") != "chat"
                for r in routes
            )
            or providers[0]["name"] != PROVIDER
            or providers[0]["endpoint"] != LOCAL_URL
            or providers[0]["type"] != "local"
            or providers[0]["key_label"] != "NOCA_VELA_LOCAL_KEY"
            or status["healthy"] is not True
            or status["listen"] != "127.0.0.1:8090"
            or status["routes"] != 2
            or status["providers"] != 1
            or len(sandboxes) != 1
            or sandboxes[0]["id"] != self.sandbox
            or sandboxes[0]["parser_enabled"] is not False
        ):
            raise PlanError(
                "Standard plan routing failed verification. Use the dedicated WSL setup."
            )

    async def _prepare_launch(self):
        plan = self.get_plan()
        if not plan or not plan.ready:
            return _reply("blocked", "Connect your ChatGPT plan and refresh models first.")
        try:
            await self.verify()
            self.provider = ModelSession(plan, self.distro, self.notify)
            await self.provider.start()
        except PlanError as exc:
            return _reply("blocked", str(exc))
        except (KeyError, ValueError, OSError, TypeError, AttributeError, IndexError):
            return _reply(
                "blocked", "Could not verify the local Standard provider. Check the WSL setup."
            )
        return None

    async def _start(self, scenario, request_id, query):
        if self.connected:
            return _reply("blocked", "The previous plan task is still active. Check status first.")
        started = False
        try:
            result = await super()._start(scenario, request_id, query)
            started = result["state"] == "starting"
            return result
        finally:
            if not started:
                await self.close()

    async def execute(self, operation, **kwargs):
        async with self._gate:
            if operation == "job_resume":
                if not self.connected:
                    return _reply(
                        "blocked", "The task has no active ChatGPT session. Check NOCA locally."
                    )
                try:
                    await self.verify()
                except Exception:
                    return _reply("blocked", "Cannot resume. Check the dedicated Standard routes.")
            result = await super().execute(operation, **kwargs)
            if result["state"] in _TERMINAL:
                await self.close()
            return result

    async def close(self):
        if self.provider:
            await self.provider.close()
            self.provider = None
