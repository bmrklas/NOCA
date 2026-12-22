# SPDX-License-Identifier: Apache-2.0
"""Vela's two network adapters. All audio is mono signed PCM16 LE at 24 kHz."""

import asyncio
import base64
import json
import re
from collections.abc import AsyncIterator
from urllib.parse import urlencode

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

PCM = {"type": "audio/pcm", "rate": 24000}


class ProviderError(RuntimeError):
    """An actionable failure that is safe to show without the provider payload."""


class Realtime:
    """One connection per active conversation. No networking until entry."""

    def __init__(
        self, key: str, *, model: str, instructions: str, tools: list, native_voice: str = ""
    ):
        self._key = key
        self._url = "wss://api.openai.com/v1/realtime?" + urlencode({"model": model})
        audio = {
            "input": {
                "format": PCM,
                "turn_detection": {
                    "type": "server_vad",
                    "silence_duration_ms": 550,
                    "prefix_padding_ms": 300,
                    "create_response": True,
                    "interrupt_response": True,
                },
            }
        }
        if native_voice:
            audio["output"] = {"format": PCM, "voice": native_voice}
        self._session = {
            "type": "realtime",
            "instructions": instructions,
            "output_modalities": ["audio" if native_voice else "text"],
            "audio": audio,
            "tools": tools,
        }

    async def __aenter__(self):
        if not self._key.strip():
            raise ProviderError("Missing OpenAI API key.")
        try:
            self._ws = await connect(
                self._url,
                additional_headers={"Authorization": f"Bearer {self._key}"},
                open_timeout=8,
                close_timeout=2,
                compression=None,
            )
        except InvalidStatus as exc:
            raise ProviderError(
                f"OpenAI connection rejected ({exc.response.status_code})."
            ) from None
        try:
            async with asyncio.timeout(8):
                await self._expect("session.created")
                await self.send({"type": "session.update", "session": self._session})
                session = await self._expect("session.updated")
                if session.get("output_modalities") != self._session["output_modalities"]:
                    raise ProviderError("OpenAI did not confirm the selected voice mode.")
        except BaseException:
            # __aexit__ doesn't run on a failed or cancelled handshake.
            await self._ws.close()
            raise
        return self

    async def __aexit__(self, *args):
        await self._ws.close()

    async def _expect(self, kind: str) -> dict:
        event = await self.__anext__()
        if event["type"] != kind or not isinstance(event.get("session"), dict):
            raise ProviderError(f"OpenAI setup failed at {kind}. Check model access and settings.")
        return event["session"]

    async def send(self, event: dict):
        await self._ws.send(json.dumps(event, allow_nan=False))

    async def audio(self, frame: bytes):
        if not frame or len(frame) % 2:
            raise ValueError("Expected complete 16-bit PCM samples.")
        await self.send(
            {"type": "input_audio_buffer.append", "audio": base64.b64encode(frame).decode("ascii")}
        )

    def __aiter__(self):
        return self

    async def __anext__(self) -> dict:
        # Propagate transport closure so the caller can reset listening state.
        raw = await self._ws.recv()
        try:
            event = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ProviderError("Invalid OpenAI event.") from None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise ProviderError("Malformed OpenAI event.")
        return event


class ElevenLabs:
    """Stream one approved phrase at a time without creating files or retrying."""

    def __init__(self, key: str, *, voice_id: str, model: str):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", voice_id):
            raise ProviderError("Set a valid ElevenLabs voice ID.")
        self._url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream"
        self._key = key
        self._model = model

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        if not text.strip():
            return
        if not self._key.strip():
            raise ProviderError("Missing ElevenLabs API key.")
        tail = b""
        received = False
        try:
            async with httpx.AsyncClient(timeout=12) as client:
                async with client.stream(
                    "POST",
                    self._url,
                    headers={"xi-api-key": self._key},
                    params={"output_format": "pcm_24000"},
                    json={"text": text, "model_id": self._model},
                ) as response:
                    if response.status_code != 200:
                        raise ProviderError(f"ElevenLabs request failed ({response.status_code}).")
                    mime = response.headers.get("content-type", "").split(";")[0].lower()
                    if mime.startswith("text/") or "json" in mime:
                        raise ProviderError("Expected ElevenLabs audio.")
                    async for chunk in response.aiter_bytes():
                        data = tail + chunk
                        end = len(data) - len(data) % 2
                        tail = data[end:]
                        if end:
                            received = True
                            yield data[:end]
        except httpx.HTTPError:
            raise ProviderError("ElevenLabs connection failed.") from None
        if tail or not received:
            raise ProviderError("Incomplete ElevenLabs audio.")
