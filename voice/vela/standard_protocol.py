# SPDX-License-Identifier: Apache-2.0
"""Translate NOCA's local function protocol. No network, tool execution or credentials.

Only the declared local function type is supported. In particular NOCA's own
function named "computer" is distinct from a hosted "computer" tool. NOCA
retains ownership of argument schema checks, approvals and execution.
"""

import base64
import json
import re
import time
from uuid import uuid4


def _require(ok):
    if not ok:
        # No provider payload, arguments or desktop contents in error messages.
        raise ValueError("Unsupported or incomplete NOCA model exchange.")


def _dict(value):
    _require(isinstance(value, dict))
    return value


def _list(value):
    _require(isinstance(value, list))
    return value


def _name(value):
    _require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value))
    return value


def _call_id(value):
    _require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,256}", value))
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _arguments(value):
    # Do not normalize, repair or coerce model arguments before NOCA sees them.
    _require(isinstance(value, str) and len(value) <= 1_000_000)
    try:
        obj = _dict(json.loads(value, object_pairs_hook=_unique))
        # Reject NaN, Infinity, overflowed numbers and invalid Unicode.
        json.dumps(obj, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (ValueError, OverflowError, RecursionError):
        raise ValueError("Invalid NOCA function arguments.") from None
    return value


def _tools(chat):
    tools = {}
    for entry in _list(chat.get("tools", [])):
        _require(_dict(entry).get("type") == "function")
        fn = _dict(entry.get("function"))
        name = _name(fn.get("name"))
        _require(name not in tools)
        params = _dict(fn.get("parameters", {"type": "object", "properties": {}}))
        strict = fn.get("strict", False)
        _require(isinstance(strict, bool) and params.get("type", "object") == "object")
        tool = {"type": "function", "name": name, "parameters": params, "strict": strict}
        if fn.get("description") is not None:
            _require(isinstance(fn["description"], str))
            tool["description"] = fn["description"]
        tools[name] = tool
    return tools


def _choice(chat, tools):
    choice = chat.get("tool_choice")
    if isinstance(choice, dict):
        _require(choice.get("type") == "function")
        name = _name(_dict(choice.get("function")).get("name"))
        _require(name in tools)
        return {"type": "function", "name": name}
    _require(choice in (None, "auto", "none", "required"))
    _require(choice != "required" or tools)
    return choice


def _image(part):
    image = _dict(part.get("image_url"))
    url = image.get("url")
    _require(isinstance(url, str))
    prefix, _, data = url.partition(",")
    _require(
        prefix
        in (
            "data:image/png;base64",
            "data:image/jpeg;base64",
            "data:image/webp;base64",
            "data:image/gif;base64",
        )
    )
    _require(data and len(data) <= 24_000_000)
    try:
        base64.b64decode(data, validate=True)
    except ValueError:
        raise ValueError("Invalid inline image.") from None
    detail = image.get("detail", "auto")
    _require(detail in ("auto", "low", "high", "original"))
    return {"type": "input_image", "image_url": url, "detail": detail}


def _content(content, role):
    if isinstance(content, str):
        return content
    blocks = []
    for part in _list(content):
        kind = _dict(part).get("type")
        if kind == "text":
            _require(isinstance(part.get("text"), str))
            blocks.append({"type": "input_text", "text": part["text"]})
        elif kind == "image_url" and role in ("user", "tool"):
            blocks.append(_image(part))
        else:
            raise ValueError("Unsupported NOCA message content.")
    _require(blocks)
    if role == "assistant":
        return "".join(part["text"] for part in blocks)
    return blocks


def _history(messages):
    pending, seen = set(), set()
    items = []
    for message in _list(messages):
        role = _dict(message).get("role")
        if role == "system":
            role = "developer"
        content = message.get("content")
        if role == "tool":
            cid = _call_id(message.get("tool_call_id"))
            _require(cid in pending)
            pending.remove(cid)
            items.append(
                {"type": "function_call_output", "call_id": cid, "output": _content(content, role)}
            )
            continue
        _require(role in ("developer", "user", "assistant"))
        calls = _list(message.get("tool_calls", []))
        _require(not message.get("function_call") and not message.get("refusal"))
        _require(not calls or role == "assistant")
        if content is not None and (content or not calls):
            items.append({"role": role, "content": _content(content, role)})
        else:
            _require(calls)
        for call in calls:
            _require(_dict(call).get("type") == "function")
            fn = _dict(call.get("function"))
            cid = _call_id(call.get("id"))
            _require(cid not in seen)
            seen.add(cid)
            pending.add(cid)
            items.append(
                {
                    "type": "function_call",
                    "call_id": cid,
                    "name": _name(fn.get("name")),
                    "arguments": _arguments(fn.get("arguments")),
                }
            )
    _require(items and not pending)
    return items


def to_responses(chat: dict, model: str) -> dict:
    """Build a fresh, nonpersistent Responses request using only allowed fields."""
    _require(isinstance(model, str) and model.strip())
    _require(_dict(chat).get("n", 1) == 1)
    _require(not chat.get("functions") and not chat.get("function_call"))
    _require(not chat.get("audio") and chat.get("modalities", ["text"]) == ["text"])
    _require(isinstance(chat.get("stream", False), bool))
    _require(chat.get("response_format") in (None, {"type": "text"}))
    tools = _tools(chat)
    choice = _choice(chat, tools)
    history = _history(chat.get("messages"))
    body = {"model": model, "input": history, "store": False, "stream": True}
    if tools:
        history.insert(
            0, {"type": "additional_tools", "role": "developer", "tools": list(tools.values())}
        )
        if choice is not None:
            body["tool_choice"] = choice
        if chat.get("parallel_tool_calls") is not None:
            _require(isinstance(chat["parallel_tool_calls"], bool))
            body["parallel_tool_calls"] = chat["parallel_tool_calls"]
    if chat.get("reasoning_effort") is not None:
        effort = chat["reasoning_effort"]
        _require(effort in ("none", "minimal", "low", "medium", "high", "xhigh"))
        body["reasoning"] = {"effort": effort}
    # The plan API cannot enforce Chat Completions token budgets. Never discard
    # a caller's explicit cap or stop sequence and proceed with unbounded usage.
    for key in ("max_completion_tokens", "max_tokens", "max_output_tokens", "stop"):
        _require(chat.get(key) is None)
    return body


def _count(value):
    _require(type(value) is int and value >= 0)
    return value


def _usage(usage):
    prompt = _count(_dict(usage).get("input_tokens", 0))
    generated = _count(usage.get("output_tokens", 0))
    result = {
        "prompt_tokens": prompt,
        "completion_tokens": generated,
        "total_tokens": _count(usage.get("total_tokens", prompt + generated)),
    }
    for src, dst, key in (
        ("input_tokens_details", "prompt_tokens_details", "cached_tokens"),
        ("output_tokens_details", "completion_tokens_details", "reasoning_tokens"),
    ):
        if usage.get(src) is not None and key in _dict(usage[src]):
            result[dst] = {key: _count(usage[src][key])}
    return result


def from_responses(completed: dict, chat: dict) -> dict:
    """Accept only final, complete output. No action can come from a delta."""
    _require(_dict(completed).get("status") == "completed")
    _require(not completed.get("error") and not completed.get("incomplete_details"))
    tools = _tools(_dict(chat))
    choice = _choice(chat, tools)
    # The request was already validated. Avoid decoding every screenshot twice.
    seen = {
        _call_id(_dict(call).get("id"))
        for m in _list(chat.get("messages", []))
        for call in _list(_dict(m).get("tool_calls", []))
    }
    texts, calls = [], []
    for item in _list(completed.get("output")):
        kind = _dict(item).get("type")
        _require(item.get("status", "completed") in (None, "completed"))
        if kind == "reasoning":
            continue
        if kind == "message":
            _require(item.get("role", "assistant") == "assistant")
            for part in _list(item.get("content")):
                _require(
                    _dict(part).get("type") == "output_text" and isinstance(part.get("text"), str)
                )
                texts.append(part["text"])
        elif kind == "function_call":
            name = _name(item.get("name"))
            _require(name in tools and choice != "none" and not item.get("namespace"))
            _require(not isinstance(choice, dict) or name == choice["name"])
            cid = _call_id(item.get("call_id"))
            _require(cid not in seen)
            seen.add(cid)
            calls.append(
                {
                    "id": cid,
                    "type": "function",
                    "function": {"name": name, "arguments": _arguments(item.get("arguments"))},
                }
            )
        else:
            raise ValueError("Unsupported ChatGPT result type.")
    _require(len(calls) <= 1 or chat.get("parallel_tool_calls", True))
    content = "".join(texts)
    _require(calls or (content.strip() and choice in (None, "auto", "none")))
    message = {"role": "assistant", "content": content or None}
    if calls:
        message["tool_calls"] = calls
    model = chat.get("model") or completed.get("model")
    _require(isinstance(model, str) and model)
    completion = {
        "id": "chatcmpl-" + uuid4().hex,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}
        ],
    }
    if completed.get("usage") is not None:
        completion["usage"] = _usage(completed["usage"])
    return completion


def stream_chat(completion: dict) -> bytes:
    """Re-encode an already validated completion for streaming Chat clients."""
    choices = _list(_dict(completion).get("choices"))
    _require(len(choices) == 1)
    choice = _dict(choices[0])
    message = _dict(choice.get("message"))
    _require(message.get("role") == "assistant" and "content" in message)
    calls = _list(message.get("tool_calls", []))
    _require(choice.get("finish_reason") == ("tool_calls" if calls else "stop"))
    _require(calls or message["content"])
    header = {key: completion.get(key) for key in ("id", "model", "created")}
    _require(all(value is not None for value in header.values()))
    header["object"] = "chat.completion.chunk"
    frames = []

    def emit(**fields):
        data = json.dumps({**header, **fields}, separators=(",", ":"), allow_nan=False)
        frames.append("data: " + data + "\n\n")

    def delta(part, finish=None):
        emit(choices=[{"index": 0, "delta": part, "finish_reason": finish}])

    delta({"role": "assistant"})
    if message["content"]:
        delta({"content": message["content"]})
    for i, call in enumerate(calls):
        _require(_dict(call).get("type") == "function")
        fn = _dict(call.get("function"))
        _call_id(call.get("id"))
        _name(fn.get("name"))
        _arguments(fn.get("arguments"))
        delta(
            {
                "tool_calls": [
                    {
                        "index": i,
                        "id": call["id"],
                        "type": "function",
                        "function": {"name": fn["name"], "arguments": ""},
                    }
                ]
            }
        )
        delta({"tool_calls": [{"index": i, "function": {"arguments": fn["arguments"]}}]})
    delta({}, choice["finish_reason"])
    if "usage" in completion:
        emit(choices=[], usage=completion["usage"])
    frames.append("data: [DONE]\n\n")
    return "".join(frames).encode("ascii")
