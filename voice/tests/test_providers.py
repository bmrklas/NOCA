# SPDX-License-Identifier: Apache-2.0
"""Offline wire-format and cleanup checks for the speech adapters."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from vela.providers import ElevenLabs, ProviderError, Realtime


def setup_events(mode="text"):
    return [
        json.dumps({"type": "session.created", "session": {}}),
        json.dumps({"type": "session.updated", "session": {"output_modalities": [mode]}}),
    ]


class RealtimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ws = AsyncMock()
        connection = patch("vela.providers.connect", new_callable=AsyncMock)
        self.connect = connection.start()
        self.addCleanup(connection.stop)
        self.connect.return_value = self.ws
        self.tool = {"type": "function", "name": "job_status"}

    def make(self, voice=""):
        return Realtime(
            "dummy",
            model="gpt-realtime-2.1-mini",
            instructions="Brief",
            tools=[self.tool],
            native_voice=voice,
        )

    async def test_realtime_text_audio_and_error_event(self):
        error = {"type": "error", "error": {"code": "invalid_request"}}
        self.ws.recv.side_effect = [*setup_events(), json.dumps(error)]
        async with self.make() as rt:
            await rt.audio(b"\x01\x02")
            self.assertEqual(await anext(rt), error)
        self.ws.close.assert_awaited_once()
        url = self.connect.call_args.args[0]
        self.assertEqual(url, "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini")
        self.assertEqual(
            self.connect.call_args.kwargs["additional_headers"]["Authorization"], "Bearer dummy"
        )
        update, append = [json.loads(c.args[0]) for c in self.ws.send.await_args_list]
        self.assertEqual(update["type"], "session.update")
        config = update["session"]
        self.assertEqual(config["tools"], [self.tool])
        self.assertEqual(config["output_modalities"], ["text"])
        self.assertNotIn("output", config["audio"])
        incoming = config["audio"]["input"]
        self.assertEqual(incoming["format"]["rate"], 24000)
        self.assertTrue(incoming["turn_detection"]["interrupt_response"])
        self.assertTrue(incoming["turn_detection"]["create_response"])
        self.assertEqual(append, {"type": "input_audio_buffer.append", "audio": "AQI="})

    async def test_native_mode(self):
        self.ws.recv.side_effect = setup_events("audio")
        async with self.make("marin"):
            session = json.loads(self.ws.send.call_args.args[0])["session"]
            self.assertEqual(session["output_modalities"], ["audio"])
            self.assertEqual(session["audio"]["output"]["voice"], "marin")

    async def test_bad_setup_closes_socket_without_echoing_provider_error(self):
        self.ws.recv.side_effect = [setup_events()[0], '{"type":"error","message":"sensitive"}']
        with self.assertRaises(ProviderError) as error:
            async with self.make():
                self.fail("Unexpectedly opened")
        self.assertNotIn("sensitive", str(error.exception))
        self.ws.close.assert_awaited_once()

    async def test_cancelled_handshake_closes_socket(self):
        self.ws.recv.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            async with self.make():
                self.fail("Unexpectedly opened")
        self.ws.close.assert_awaited_once()

    async def test_unexpected_modality_fails_closed(self):
        self.ws.recv.side_effect = setup_events("audio")
        with self.assertRaises(ProviderError):
            async with self.make():
                self.fail("Unexpectedly opened")
        self.ws.close.assert_awaited_once()


class Chunks(httpx.AsyncByteStream):
    closed = False

    async def __aiter__(self):
        for data in (b"a", b"bc", b"def"):
            yield data

    async def aclose(self):
        self.closed = True


class ElevenLabsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.voice = ElevenLabs("dummy", voice_id="example", model="eleven_v4_turbo")
        self.chunks = Chunks()
        self.response = httpx.Response(200, stream=self.chunks)
        self.requests = []

        def reply(request):
            self.requests.append(request)
            return self.response

        client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        mock = patch("vela.providers.httpx.AsyncClient", return_value=client)
        mock.start()
        self.addCleanup(mock.stop)
        self.addAsyncCleanup(client.aclose)

    async def test_stream_sends_only_approved_text_and_emits_whole_samples(self):
        chunks = [chunk async for chunk in self.voice.speak("Done.")]
        self.assertEqual(chunks, [b"ab", b"cdef"])
        (request,) = self.requests
        self.assertEqual(request.url.path, "/v1/text-to-speech/example/stream")
        self.assertEqual(request.url.params["output_format"], "pcm_24000")
        self.assertEqual(request.headers["xi-api-key"], "dummy")
        self.assertEqual(
            json.loads(request.content), {"text": "Done.", "model_id": "eleven_v4_turbo"}
        )
        self.assertTrue(self.chunks.closed)

    async def test_cancel_closes_stream(self):
        audio = self.voice.speak("Interrupted.")
        await anext(audio)
        await audio.aclose()
        self.assertTrue(self.chunks.closed)

    async def test_no_retry_or_response_body_on_http_failure(self):
        self.response = httpx.Response(429, content=b"sensitive")
        with self.assertRaises(ProviderError) as err:
            await anext(self.voice.speak("Done."))
        self.assertIn("429", str(err.exception))
        self.assertNotIn("sensitive", str(err.exception))
        self.assertEqual(len(self.requests), 1)

    async def test_partial_sample_is_rejected(self):
        self.response = httpx.Response(200, content=b"a")
        with self.assertRaises(ProviderError):
            await anext(self.voice.speak("Done."))

    async def test_blank_text_never_billed(self):
        self.assertFalse([chunk async for chunk in self.voice.speak(" ")])
        self.assertFalse(self.requests)
