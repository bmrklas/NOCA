# SPDX-License-Identifier: Apache-2.0
"""One approved Lite observation per check. The operator owns the Lite session."""

import asyncio
import base64
import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .jobs import Jobs, _reply


def _png(view: dict) -> str:
    """Check NOCA's validated PNG envelope. Never open any path from the target."""
    encoded = view["screenshot"]
    if (
        view["media_type"] != "image/png"
        or not isinstance(encoded, str)
        or not 0 < len(encoded) <= 16_000_000
        or not isinstance(view["state_id"], str)
        or not view["state_id"].strip()
    ):
        raise ValueError("Expected a captured PNG.")
    data = base64.b64decode(encoded, validate=True)
    if (
        not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82")
        or len(data) < 57
        or b"IDAT" not in data[33:-12]
    ):
        raise ValueError("Incomplete PNG.")
    for pos, key in ((16, "width"), (20, "height")):
        size = int.from_bytes(data[pos : pos + 4], "big")
        if type(view[key]) is not int or view[key] != size or not 0 < size <= 16384:
            raise ValueError("Unexpected screenshot dimensions.")
    if view["width"] * view["height"] > 33_554_432:
        raise ValueError("Screenshot exceeds the pixel budget.")
    return encoded


def _answer(scenario, answer):
    """Only fixed messages and short version numbers may leave this boundary."""
    answer = answer.strip()
    if scenario == "report_visible":
        if answer == "REPORT_VISIBLE":
            return "The demo report appeared in the last screenshot."
        if answer == "REPORT_NOT_VISIBLE":
            return "I could not see a demo report in the last screenshot."
    if scenario == "app_version" and re.fullmatch(
        r"VERSION [0-9]{1,4}(?:\.[0-9]{1,4}){1,3}", answer
    ):
        return "The last screenshot showed version " + answer.split()[1] + "."
    return "I could not verify that from the last screenshot."


class LiteJobs(Jobs):
    """Local status for a one-shot check. Never start, replace or stop a Lite session."""

    def __init__(
        self,
        sandbox: str,
        target: str,
        state_dir: Path,
        *,
        distro: str = "",
        executable: str = "noca",
        infer,
    ):
        super().__init__(sandbox, target, state_dir, distro=distro, executable=executable)
        self._scope = "lite:" + self._scope
        self.task_id = ""
        self._infer = infer
        self._pending = None
        self._result = _reply("idle")

    def _reserve(self, request, scenario):
        # Reserve before capture so a failed dispatch is never silently replayed.
        task = "vela-lite-" + uuid4().hex
        digest = hashlib.sha256(request.encode()).hexdigest()
        with closing(sqlite3.connect(self._db, timeout=1)) as db, db:
            row = db.execute(
                "INSERT OR IGNORE INTO jobs VALUES(?,?,?,?)", (self._scope, digest, task, scenario)
            )
            if not row.rowcount:
                return False
        self.task_id = task
        return True

    async def _binding(self):
        info = (await self._cli("sandbox", "info", self.sandbox))["sandbox"]
        if (
            info["id"] != self.sandbox
            or info["linked_vm"] != self.target
            or info["interface"] != "lite"
            or info["agent_runtime"] != "native"
            or info["state"] != "ready"
        ):
            raise ValueError("Wrong sandbox or target.")
        status = await self._cli("task", "session", "status", self.sandbox, "--limit", "1")
        if (
            status["status"] != "running"
            or not isinstance(status["session_id"], str)
            or not status["session_id"]
        ):
            raise ValueError("Start a Lite session first.")
        return status

    async def _check(self, scenario):
        before = await self._binding()
        view = await self._cli("task", "view", self.sandbox)
        after = await self._binding()
        last = after["requests"][-1]
        if (
            before["session_id"] != view["session_id"]
            or after["session_id"] != view["session_id"]
            or after["request_count"] != before["request_count"] + 1
            or last["seq"] != view["seq"]
            or last["artifact"] != view["path"]
            or not last["artifact"]
            or last["status_code"] != 200
            or last["error"]
            or (last["service"], last["method"], last["path"])
            != ("computer", "GET", "/screenshot/")
        ):
            raise ValueError("Stale or mismatched Lite observation.")
        answer = await self._infer(scenario, _png(view))
        return _reply("completed", _answer(scenario, answer))

    async def execute(self, operation: str, **kwargs) -> dict:
        if not kwargs and operation in ("job_status", "job_result"):
            return self._result.copy()
        if not kwargs and operation == "job_stop" and self._pending:
            self._pending.cancel()
            return _reply("running", "Stop requested for the local check only.")
        if operation != "demo_check" or set(kwargs) != {"scenario", "request_id"}:
            return _reply("blocked", "Lite supports a single check, result, status and local stop.")
        scenario, request = kwargs["scenario"], kwargs["request_id"]
        if (
            scenario not in ("report_visible", "app_version")
            or not isinstance(request, str)
            or not 1 <= len(request) <= 256
        ):
            return _reply("blocked", "Invalid Lite check.")
        if self._pending:
            return _reply("blocked", "A desktop check is already running.")
        try:
            if not self._reserve(request, scenario):
                return _reply("blocked", "I did not repeat that check.")
        except sqlite3.Error:
            return _reply("blocked", "Local check history is unavailable.")
        self._result = _reply("running", "Checking the demo desktop.")
        self._pending = asyncio.create_task(self._check(scenario))
        try:
            self._result = await self._pending
        except asyncio.CancelledError:
            self._result = _reply(
                "stopped", "The local check stopped. The Lite session remains open."
            )
            if asyncio.current_task().cancelling():
                raise
        except Exception:
            # Subprocess errors or a malformed response can contain sensitive data.
            self._result = _reply(
                "failed", "Check failed. Verify the Lite session, target and ChatGPT sign-in."
            )
        finally:
            self._pending = None
        return self._result.copy()
