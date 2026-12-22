# SPDX-License-Identifier: Apache-2.0
"""Offline protocol fixtures for NOCA planning, desktop execution and assessment."""

import json
import unittest
from copy import deepcopy

from vela.standard_protocol import from_responses, stream_chat, to_responses

IMAGE = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


def fn(name):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "local fixture",
            "parameters": {"type": "object", "properties": {"action": {"type": "string"}}},
        },
    }


def call(name="computer", cid="call_1", args='{"action":"screenshot"}'):
    return {
        "type": "function_call",
        "name": name,
        "arguments": args,
        "id": "fc_1",
        "call_id": cid,
        "status": "completed",
    }


def chat(**kwargs):
    return {
        "model": "noca/general",
        "messages": [
            {"role": "system", "content": "Inspect only"},
            {"role": "user", "content": "What is visible?"},
        ],
        "tools": [fn("computer"), fn("computer_action")],
        **kwargs,
    }


def final(*items, **kwargs):
    return {"status": "completed", "output": list(items), **kwargs}


def message(value):
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": value}],
    }


def frames(completion):
    raw = stream_chat(completion).decode()
    assert raw.endswith("data: [DONE]\n\n")
    return [json.loads(line.removeprefix("data: ")) for line in raw.split("\n\n")[:-2]]


class StandardProtocolTests(unittest.TestCase):
    def test_planner_and_assessor_tools_are_local_declarations(self):
        for name in ("propose_plan", "assess"):
            request = chat(
                model="noca/planning",
                tools=[fn(name), fn("clarify")],
                tool_choice="required",
                parallel_tool_calls=False,
                temperature=0.2,
                reasoning_effort="medium",
                stream=False,
                user="private",
                store=True,
                stream_options={"include_usage": True},
            )
            saved = deepcopy(request)
            body = to_responses(request, "chosen-model")
            self.assertEqual(request, saved)
            self.assertEqual(body["model"], "chosen-model")
            self.assertIs(body["store"], False)
            self.assertIs(body["stream"], True)
            self.assertEqual(body["reasoning"], {"effort": "medium"})
            self.assertEqual(body["tool_choice"], "required")
            self.assertIs(body["parallel_tool_calls"], False)
            self.assertEqual(
                set(body),
                {
                    "model",
                    "input",
                    "store",
                    "stream",
                    "tool_choice",
                    "parallel_tool_calls",
                    "reasoning",
                },
            )
            decl, instructions, question = body["input"]
            self.assertEqual(decl["role"], "developer")
            self.assertEqual(decl["type"], "additional_tools")
            self.assertEqual(
                decl["tools"][0], {"type": "function", "strict": False, **fn(name)["function"]}
            )
            self.assertEqual(instructions, {"role": "developer", "content": "Inspect only"})
            self.assertEqual(question, request["messages"][-1])
            response = from_responses(final(call(name)), request)
            self.assertEqual(response["choices"][0]["finish_reason"], "tool_calls")

    def test_function_call_history_and_inline_images(self):
        request = chat()
        reply = from_responses(final(call()), request)
        answer = reply["choices"][0]["message"]
        self.assertEqual(answer["tool_calls"][0]["id"], "call_1")
        self.assertIsNone(answer["content"])
        request["messages"] += [
            answer,
            {"role": "tool", "tool_call_id": "call_1", "content": "image follows"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Screen"},
                    {"type": "image_url", "image_url": {"url": IMAGE, "detail": "high"}},
                ],
            },
        ]
        body = to_responses(request, "chosen")
        self.assertEqual(
            body["input"][-3],
            {
                "type": "function_call",
                "call_id": "call_1",
                "name": "computer",
                "arguments": '{"action":"screenshot"}',
            },
        )
        self.assertEqual(
            body["input"][-2],
            {"type": "function_call_output", "call_id": "call_1", "output": "image follows"},
        )
        self.assertEqual(
            body["input"][-1]["content"],
            [
                {"type": "input_text", "text": "Screen"},
                {"type": "input_image", "image_url": IMAGE, "detail": "high"},
            ],
        )
        with self.assertRaises(ValueError):
            from_responses(final(call()), request)
        result = from_responses(final(message("Visible")), request)
        self.assertEqual(result["choices"][0]["message"]["content"], "Visible")

    def test_call_result_order_and_missing_history(self):
        request = chat()
        request["messages"].append({"role": "tool", "tool_call_id": "orphan", "content": "no"})
        with self.assertRaises(ValueError):
            to_responses(request, "selected")
        request = chat()
        request["messages"].append(from_responses(final(call()), request)["choices"][0]["message"])
        with self.assertRaises(ValueError):
            to_responses(request, "selected")

    def test_only_local_function_type_and_inline_images_allowed(self):
        for t in ["computer", "computer_use_preview", "mcp", "web_search", "tool_search", "custom"]:
            with self.subTest(t=t), self.assertRaises(ValueError):
                to_responses(chat(tools=[{"type": t}]), "selected")
        for url in (
            "file:///private",
            "https://example.org/image.png",
            "data:image/png;base64,YQ!!!",
            "data:text/plain;base64,YQ==",
            "data:image/svg+xml;base64,PHN2Zy8+",
        ):
            part = {"type": "image_url", "image_url": {"url": url}}
            with self.subTest(url=url), self.assertRaises(ValueError):
                to_responses(chat(messages=[{"role": "user", "content": [part]}]), "selected")
        for part in [{"type": "input_audio"}, {"type": "file"}, {"type": "video_url"}]:
            with self.assertRaises(ValueError):
                to_responses(chat(messages=[{"role": "user", "content": [part]}]), "selected")

    def test_choice_restrictions_and_unsupported_caps(self):
        request = chat(tool_choice={"type": "function", "function": {"name": "computer"}})
        self.assertEqual(
            to_responses(request, "model")["tool_choice"], {"type": "function", "name": "computer"}
        )
        for kwargs in (
            {"n": 2},
            {"max_tokens": 60},
            {"max_completion_tokens": 60},
            {"stop": ["end"]},
            {"tool_choice": "required", "tools": []},
            {"tools": [fn("computer"), fn("computer")]},
            {"tool_choice": {"type": "function", "function": {"name": "unknown"}}},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                to_responses(chat(**kwargs), "model")
        for result, original in [
            (final(call("computer_action")), request),
            (final(call()), chat(tool_choice="none")),
            (final(message("text")), chat(tool_choice="required")),
            (final(call(), call(cid="call_2")), chat(parallel_tool_calls=False)),
        ]:
            with self.assertRaises(ValueError):
                from_responses(result, original)

    def test_no_output_on_late_error_or_unrequested_tools(self):
        for result in (
            final(call(), status="incomplete"),
            final(call(), error={"code": "quota"}),
            final(call(), incomplete_details={"reason": "max_output_tokens"}),
            final(),
            final(call(), {"type": "computer_call"}),
            final(call("cannot_execute")),
            final(call(), call()),
            final(dict(call(), status="in_progress")),
            final(dict(call(), namespace="foreign")),
            final({"type": "reasoning"}),
            final({"type": "message", "content": [{"type": "refusal"}]}),
        ):
            with self.subTest(result=result), self.assertRaises(ValueError):
                from_responses(result, chat())

    def test_strict_object_arguments_no_repair_or_unsafe_error(self):
        for value in (
            "secret",
            '{"secret":1,"secret":2}',
            '{"secret":[{"x":0,"x":1}]}',
            '{"secret":NaN}',
            '{"secret":1e999}',
            '["secret"]',
            '{"secret":1} ...',
            {},
            None,
        ):
            with self.subTest(value=value), self.assertRaises(ValueError) as exc:
                from_responses(final(call(args=value)), chat())
            self.assertNotIn("secret", str(exc.exception))

    def test_completed_chat_text_stream_usage_no_reasoning(self):
        usage = {
            "input_tokens": 10,
            "input_tokens_details": {"cached_tokens": 5},
            "output_tokens": 7,
            "output_tokens_details": {"reasoning_tokens": 4},
        }
        result = final(
            {"type": "reasoning", "summary": "private"}, message("Hello\n🌎"), usage=usage
        )
        reply = from_responses(result, chat(tools=[]))
        self.assertEqual(
            reply["usage"],
            {
                "prompt_tokens": 10,
                "completion_tokens": 7,
                "total_tokens": 17,
                "prompt_tokens_details": {"cached_tokens": 5},
                "completion_tokens_details": {"reasoning_tokens": 4},
            },
        )
        events = frames(reply)
        self.assertEqual(events[-1]["usage"], reply["usage"])
        self.assertEqual(events[-2]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(events[1]["choices"][0]["delta"]["content"], "Hello\n🌎")
        self.assertNotIn(b"private", stream_chat(reply))
        self.assertTrue(all(e["object"] == "chat.completion.chunk" for e in events))
        self.assertTrue(all(e["id"] == reply["id"] for e in events))

    def test_parallel_sse_call_ids_names_and_argument_deltas(self):
        calls = [call(), call("computer_action", "call_2", '{"action":"inspect"}')]
        reply = from_responses(final(*calls), chat(stream=True))
        events = frames(reply)
        self.assertEqual(events[0]["choices"][0]["delta"]["role"], "assistant")
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "tool_calls")
        for i, expected in enumerate(calls):
            declaration = events[1 + 2 * i]["choices"][0]["delta"]["tool_calls"][0]
            arguments = events[2 + 2 * i]["choices"][0]["delta"]["tool_calls"][0]
            self.assertEqual(declaration["id"], expected["call_id"])
            self.assertEqual(declaration["function"]["name"], expected["name"])
            self.assertEqual(arguments["index"], i)
            self.assertEqual(arguments["function"]["arguments"], expected["arguments"])

    def test_sse_rejects_incomplete_or_malformed_completions(self):
        reply = from_responses(final(call()), chat())
        reply["choices"][0]["finish_reason"] = "length"
        for value in (None, {}, {"choices": []}, reply):
            with self.assertRaises(ValueError):
                stream_chat(value)
