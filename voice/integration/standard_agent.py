# SPDX-License-Identifier: Apache-2.0
"""Linux-only integration check. Run from agent/ with its frozen Python environment.

Use the fork's PydanticAI planner, executor and assessor, a real private loopback
relay, mock router alias selection and synthetic desktop and Responses fixtures.
No browser, microphone, provider, OpenAI credentials, or running NOCA required.
"""

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import httpx2
from noca_agent.config import load_settings
from noca_agent.executor import execute_step, configured_model, needs_approval
from noca_agent.clients import ServiceClients
from noca_agent.planner import create_plan, assess_task

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent/tests"), str(ROOT / "voice")]
from interaction_fixtures import PNG, screenshot, type_action  # noqa: E402
from test_config import VALID  # noqa: E402
from vela.standard import ModelSession  # noqa: E402
from vela.plan import Plan  # noqa: E402


async def provider(req):
    global count
    count += 1
    payload = json.loads(req.content)
    role = payload["model"]
    tools = [t["function"]["name"] for t in payload["tools"]]
    if "propose_plan" in tools:
        name, args = (
            "propose_plan",
            {
                "steps": [
                    {"id": "s1", "description": "Read the demo report", "profile": "computer_use"}
                ],
                "requirements": ["Read the demo report"],
            },
        )
    elif "assess" in tools:
        name, args = (
            "assess",
            {
                "conclusion": "Found the demo.",
                "requirements": [
                    {
                        "requirement_id": "r1",
                        "status": "satisfied",
                        "reason": "Seen",
                        "evidence": [{"step_id": "s1", "observation_id": "see-1"}],
                    }
                ],
            },
        )
    elif role == "computer_use":
        prev = [m for m in payload["messages"] if m["role"] == "tool"]
        if not prev:
            name, args = "computer", {"action": "screenshot"}
        else:
            oid = json.loads(prev[-1]["content"])["observation_id"]
            assert PNG in json.dumps(payload)
            name, args = (
                "terminate",
                {"status": "completed", "conclusion": "Verified", "evidence": [oid]},
            )
    elif role == "approval":
        name, args = "computer_action", type_action("Synthetic")
    else:
        name, args = "ask_user", {"question": "Which demo?"}
    assert name in tools
    return await send_mock(payload, name, args)


goal = None


async def send_mock(payload, name, args):
    global goal
    goal = (payload, name, args)
    chat = {**payload, "model": "vela-plan"}
    async with httpx.AsyncClient(trust_env=False) as client:
        result = await client.post(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            headers={"Authorization": "Bearer " + key},
            json=chat,
        )
    assert result.status_code == 200, result.status_code
    return httpx2.Response(
        200, content=result.content, headers={"content-type": result.headers["content-type"]}
    )


async def mocked_openai(req):
    payload, name, args = goal
    assert req.url.path == "/v1/responses"
    assert req.headers["Authorization"] == "Bearer mock-oauth-only"
    body = json.loads(req.content)
    assert body["model"] == "selected-slug"
    assert body["stream"] and not body["store"]
    assert body["input"][0]["type"] == "additional_tools"
    selected = {t["name"]: t for t in body["input"][0]["tools"]}
    assert all(t["type"] == "function" for t in selected.values())
    assert set(selected) == {t["function"]["name"] for t in payload["tools"]}
    for t in payload["tools"]:
        fn = t["function"]
        assert fn["parameters"] == selected[fn["name"]]["parameters"]
    assert body["input"][1]["role"] == "developer"
    if count == 3:
        assert body["input"][3]["name"] == "computer"
        assert body["input"][3]["call_id"] == body["input"][4]["call_id"]
        assert body["input"][4]["type"] == "function_call_output"
        assert PNG in json.dumps(body["input"][5])
    if count == 4:
        assert PNG in json.dumps(body["input"])
    rsp = {
        "id": f"resp_{count}",
        "object": "response",
        "model": "selected-slug",
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": [], "id": f"rs_{count}"},
            {
                "type": "function_call",
                "id": f"fc_{count}",
                "name": name,
                "arguments": json.dumps(args),
                "call_id": f"call_{count}",
                "status": "completed",
            },
        ],
        "usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7},
    }
    events = [
        {"type": "response.created", "response": {"status": "in_progress"}},
        {"type": "response.completed", "response": rsp},
    ]
    sse = "".join("data: " + json.dumps(e) + "\n\n" for e in events)
    return httpx.Response(200, text=sse, headers={"Content-Type": "text/event-stream"})


async def relay_main():
    global key, port
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME": tmp}):
        d = Path(tmp) / ".config/noca-vela"
        d.mkdir(parents=True, mode=0o700)
        key = secrets.token_hex(32)
        f = d / "router.key"
        f.write_text(key)
        f.chmod(0o600)
        router = Path(tmp) / ".noca" / "router.yaml"
        router.parent.mkdir()
        router.write_bytes(b"synthetic")
        (d / "router.sha256").write_text(hashlib.sha256(router.read_bytes()).hexdigest())
        auth = SimpleNamespace(
            selected="test-user", connected=True, token=AsyncMock(return_value="mock-oauth-only")
        )
        plan = Plan(auth, print, transport=httpx.MockTransport(mocked_openai))
        plan.owner = auth.selected
        plan.model = "selected-slug"
        plan.choices = {plan.model: "Synthetic"}
        session = ModelSession(plan, "", print)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        source = (ROOT / "voice/vela/standard_relay.py").read_text()
        with patch.object(
            Path, "read_text", return_value=source.replace("PORT = 18189", f"PORT = {port}")
        ):
            await session.start()
        try:
            async with httpx.AsyncClient(trust_env=False) as client:
                url = f"http://127.0.0.1:{port}/v1/chat/completions"
                assert (await client.post(url, json={})).status_code == 403
                hdr = {"Authorization": "Bearer " + key}
                assert (
                    await client.post(
                        url, headers={**hdr, "Origin": "https://example.org"}, json={}
                    )
                ).status_code == 403
                assert (await client.post(url + "/other", headers=hdr, json={})).status_code == 403
                assert session.requests == 0
            await main()
            assert session.requests == count
            assert auth.token.await_count == count
        finally:
            await session.close()
        assert not session.active
        print("Relay closed")


async def main():
    global count
    count = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        p = root / "c.toml"
        p.write_text(VALID)
        cfg = load_settings(p, environ={})

        async def svc(req):
            print("controller", req.url.path)
            assert "/screenshot/" in req.url.path
            return httpx2.Response(200, json=screenshot())

        async with ServiceClients(cfg, transport=httpx2.MockTransport(svc)) as clients:
            for role in (
                "planner",
                "computer_use",
                "assess",
                "approval",
                "browser_use",
                "terminal_use",
            ):
                params = cfg.model_for("default").model_copy(
                    update={"model": role, "stream": "--stream" in sys.argv}
                )
                async with configured_model(
                    params, 60, transport=httpx2.MockTransport(provider)
                ) as model:
                    if role == "planner":
                        result = await create_plan(
                            "Inspect demo", settings=cfg, request_budget=1, model=model
                        )
                        assert not result.error, result.error
                        assert result.output.steps[0].id == "s1"
                    elif role == "assess":
                        image = root / "img.png"
                        image.write_bytes(base64.b64decode(PNG))
                        result = await assess_task(
                            "Inspect demo",
                            settings=cfg,
                            request_budget=1,
                            model=model,
                            context={},
                            images=[("s1", image, "image/png")],
                        )
                        assert not result.error, result.error
                        assert result.output.conclusion == "Found the demo."
                    else:
                        result = await execute_step(
                            step_id="s1",
                            instructions="Inspect demo",
                            profile="computer_use" if role == "approval" else role,
                            settings=cfg,
                            clients=clients,
                            workspace=root,
                            approval_required=needs_approval,
                            request_budget=2,
                            model=model,
                        )
                        print("executor", result.status, result.error)
                        assert not result.error, result.error
                        if role == "approval":
                            assert (
                                result.status == "awaiting_input" and result.human_request.approvals
                            )
                        elif role == "computer_use":
                            assert result.status == "completed" and result.output.evidence == [
                                result.observations[0].id
                            ]
                        else:
                            assert (
                                result.status == "awaiting_input"
                                and result.human_request.question == "Which demo?"
                            )
    assert count == 7
    print(
        "Verified",
        count,
        "Standard exchanges",
        "with streaming" if "--stream" in sys.argv else "without streaming",
    )


if __name__ == "__main__":
    asyncio.run(relay_main())
