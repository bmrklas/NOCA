# SPDX-License-Identifier: Apache-2.0
"""Hardware-free checks from standby to real provider adapters on mock transports."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from vela.controller import Controller
from vela.settings import Settings
from vela.usage import Meter, realtime_cost


class UsageTests(unittest.TestCase):
    def test_cached_audio_and_text_are_not_counted_twice(self):
        usage = {
            "input_token_details": {
                "audio_tokens": 40,
                "text_tokens": 30,
                "cached_tokens_details": {"audio_tokens": 10, "text_tokens": 20},
            },
            "output_tokens": 17,
            "output_token_details": {"audio_tokens": 12, "text_tokens": 5},
        }
        self.assertAlmostEqual(realtime_cost(usage), (300 + 3 + 6 + 1.2 + 240 + 12) / 1e6)

    def test_persistent_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            meter = Meter(Path(folder), 1)
            meter.record(characters=20000)
            meter.close()
            meter = Meter(Path(folder), 1)
            try:
                self.assertAlmostEqual(meter.total, 0.80)
                self.assertFalse(meter.allowed(6000))
            finally:
                meter.close()

    def test_config_is_opt_in(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertFalse(Settings.load(root).enabled)
            example = Path(__file__).resolve().parents[1] / "config.example.toml"
            path = root / "config.toml"
            path.write_bytes(example.read_bytes())
            self.assertEqual(Settings.load(root).mode, "elevenlabs")
            for bad in (
                '[noca]\nenabled="yes"',
                "[voice]\nidle_seconds=1000",
                '[voice]\nsecret="oops"',
                "[voice]\nmonthly_usd=nan",
            ):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    Settings.load(root)


class ActivationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.audio = Mock(pending=False)
        self.audio.read.return_value = None
        self.ui = Mock()
        self.meter = Meter(self.folder, 30.0)
        self.addCleanup(self.meter.close)
        self.app = Controller(Settings(), self.folder, self.audio, self.meter, self.ui)
        self.addAsyncCleanup(self.app.shutdown)

    async def test_no_profile_or_credentials_never_connects(self):
        with (
            patch("vela.providers.connect") as connect,
            patch("vela.controller.credential", return_value=""),
        ):
            self.app.begin("wake")
            await self.app.worker
            self.audio.start.assert_not_called()
            self.app.begin("talk")
            await self.app.worker
            self.audio.close.assert_called()
            connect.assert_not_called()

    async def test_offline_mode_does_not_read_keys_or_contact_providers(self):
        self.app.profile.touch()
        self.audio.read.side_effect = iter([b"local", None]).__next__
        with (
            patch("vela.controller.WakeDetector.load") as detector,
            patch("vela.controller.credential") as key,
        ):
            detector.return_value.feed.return_value = True
            self.app.begin("test")
            await asyncio.sleep(0.04)
            self.audio.cue.assert_called_once()
            self.app.mute()
            await asyncio.gather(self.app.worker, return_exceptions=True)
            key.assert_not_called()
            self.audio.close.assert_called()

    async def test_wake_to_hybrid_reply_then_local_mute(self):
        self.app.profile.touch()
        queue = asyncio.Queue()
        received, played = [], asyncio.Event()
        ws = AsyncMock()

        async def recv():
            return json.dumps(await queue.get())

        ws.recv.side_effect = recv

        async def send(raw):
            data = json.loads(raw)
            received.append(data)
            if data["type"] == "session.update":
                queue.put_nowait({"type": "session.updated", "session": data["session"]})
            elif data["type"] == "input_audio_buffer.append":
                queue.put_nowait({"type": "response.created", "response": {"id": "r"}})
                queue.put_nowait(
                    {
                        "type": "response.done",
                        "response": {
                            "id": "r",
                            "status": "completed",
                            "usage": {"output_tokens": 2},
                            "output": [
                                {
                                    "type": "message",
                                    "id": "m",
                                    "content": [{"type": "output_text", "text": "Hello."}],
                                }
                            ],
                        },
                    }
                )

        ws.send.side_effect = send
        queue.put_nowait({"type": "session.created", "session": {}})
        clips = [b"local"]
        self.audio.read.side_effect = lambda: clips.pop(0) if clips else None
        self.audio.cue.side_effect = lambda: clips.append(b"\x01\x02")
        self.audio.write.side_effect = lambda data: played.set()

        def synth(request):
            self.assertEqual(json.loads(request.content)["text"], "Hello.")
            return httpx.Response(200, content=b"\x02\x05")

        adapter = httpx.AsyncClient(transport=httpx.MockTransport(synth))
        with (
            patch("vela.controller.WakeDetector.load") as detector,
            patch("vela.controller.credential", return_value="example"),
            patch("vela.providers.connect", new_callable=AsyncMock, return_value=ws),
            patch("vela.providers.httpx.AsyncClient", return_value=adapter),
        ):
            detector.return_value.feed.return_value = True
            self.app.begin("wake")
            await asyncio.wait_for(played.wait(), 3)
            self.app.mute()
            await asyncio.gather(self.app.worker, return_exceptions=True)
        self.assertEqual([d["audio"] for d in received if "audio" in d], ["AQI="])
        self.audio.write.assert_called_once_with(b"\x02\x05")
        self.assertAlmostEqual(self.meter.total, 6 * 0.04 / 1000 + 2 * 2.40 / 1e6)
        ws.close.assert_awaited_once()
