# SPDX-License-Identifier: Apache-2.0
"""Local 24 kHz mono PCM16 audio. Use a headset for full duplex without echo."""

import time
from collections import deque
from contextlib import suppress
from threading import Lock

import numpy as np

RATE = 24_000
FRAME_BYTES = RATE // 50 * 2  # 20 ms
MAX_OUTPUT = RATE * 2 * 60

# Windowed low-pass filter for devices that only support 48 kHz. Preserve
# history across blocks to avoid a click every 20 ms.
_FIR = np.sinc(0.46 * np.arange(-16, 17)) * np.hamming(33)
_FIR /= _FIR.sum()


class _Convert:
    def __init__(self):
        self.history = np.zeros(len(_FIR) - 1)

    def convert(self, raw, *, up):
        samples = np.frombuffer(raw, dtype="<i2")
        if up:
            expanded = np.zeros(len(samples) * 2)
            expanded[::2] = samples
            samples = expanded * 2
        block = np.concatenate((self.history, samples))
        self.history[:] = block[-len(self.history) :]
        output = np.convolve(block, _FIR, mode="valid")
        if not up:
            output = output[::2]
        return np.rint(output).clip(-32768, 32767).astype("<i2").tobytes()


def _open(factory, callback):
    for rate in (RATE, RATE * 2):
        stream = None
        try:
            stream = factory(
                samplerate=rate,
                blocksize=rate // 50,
                channels=1,
                dtype="int16",
                latency="low",
                callback=callback,
            )
            stream.start()
            return stream
        except Exception as exc:
            if stream is not None:
                with suppress(Exception):
                    stream.close()
            if rate == RATE * 2:
                raise RuntimeError("Cannot open the default 24/48 kHz audio device.") from exc


class Audio:
    """One local owner. Device callbacks only touch bounded, in-memory buffers."""

    def __init__(self):
        self._mic = self._speaker = None
        self._input = deque(maxlen=50)
        self._lock = Lock()
        self._down, self._up = _Convert(), _Convert()
        self.clear()

    def start(self):
        if self._mic is not None:
            return
        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise RuntimeError("Install sounddevice and PortAudio for microphone mode.") from exc
        try:
            self._speaker = _open(sd.RawOutputStream, self._render)
            self._mic = _open(sd.RawInputStream, self._capture)
        except Exception:
            self.close()
            raise

    def _capture(self, data, frames, timing, status):
        self._input.append(bytes(data))

    def read(self) -> bytes | None:
        if self._mic is not None and not (self._mic.active and self._speaker.active):
            raise RuntimeError("Audio device stopped. Check the headset and reconnect.")
        try:
            data = self._input.popleft()
        except IndexError:
            return None
        if len(data) == FRAME_BYTES * 2:
            return self._down.convert(data, up=False)
        return data if len(data) == FRAME_BYTES else None

    def discard_input(self):
        self._input.clear()
        self._down.history.fill(0)

    def write(self, pcm: bytes):
        with self._lock:
            if len(self._output) + len(pcm) > MAX_OUTPUT:
                raise BufferError("Vela speech buffer full.")
            self._output.extend(pcm)

    def _render(self, data, frames, timing, status):
        # PortAudio must always get a complete block, even if a writer is busy.
        if not self._lock.acquire(blocking=False):
            data[:] = bytes(frames * 2)
            return
        try:
            size = min(len(self._output) // 2 * 2, FRAME_BYTES)
            block = bytes(self._output[:size]).ljust(FRAME_BYTES, b"\x00")
            del self._output[:size]
            if size:
                # Estimate the audio the listener heard, excluding padding.
                latency = min(0.5, max(0, timing.outputBufferDacTime - timing.currentTime))
                self._until = max(self._until, time.monotonic() + latency) + size / (2 * RATE)
                self._submitted += size // 2
            data[:] = self._up.convert(block, up=True) if frames == RATE * 2 // 50 else block
        finally:
            self._lock.release()

    def cue(self):
        t = np.arange(int(RATE * 0.08)) / RATE
        wave = 4700 * np.sin(2 * np.pi * 880 * t) * np.hanning(len(t))
        self.write(wave.astype("<i2").tobytes())

    @property
    def pending(self) -> bool:
        with self._lock:
            return len(self._output) >= 2 or self._until > time.monotonic()

    @property
    def played_ms(self) -> int:
        with self._lock:
            queued = max(0, self._until - time.monotonic())
            return max(0, int(1000 * (self._submitted / RATE - queued)))

    def clear(self):
        """Flush software buffers. Frames already sent to the device cannot be recalled."""
        with self._lock:
            self._output = bytearray()
            self._up.history.fill(0)
            self._until = self._submitted = 0

    def close(self):
        for stream in (self._mic, self._speaker):
            if stream is not None:
                with suppress(Exception):
                    stream.close()
        self._mic = self._speaker = None
        self.discard_input()
        self.clear()
