# SPDX-License-Identifier: Apache-2.0
"""Run without PortAudio, microphones or cloud accounts."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from vela.audio import Audio, FRAME_BYTES, RATE


class Stream:
    def __init__(self, **options):
        self.__dict__.update(options)
        self.active = False

    def start(self):
        self.active = True

    def close(self):
        self.active = False


class AudioTest(unittest.TestCase):
    def setUp(self):
        self.sd = SimpleNamespace(RawInputStream=Stream, RawOutputStream=Stream)
        self.enterContext(patch.dict("sys.modules", sounddevice=self.sd))
        self.device = Audio()
        self.addCleanup(self.device.close)

    def render(self):
        stream = self.device._speaker
        data = bytearray(stream.blocksize * 2)
        timing = SimpleNamespace(outputBufferDacTime=1.01, currentTime=1)
        stream.callback(memoryview(data), stream.blocksize, timing, None)
        return data

    def capture(self, value):
        stream = self.device._mic
        raw = np.full(stream.blocksize, value, dtype="<i2").tobytes()
        stream.callback(raw, stream.blocksize, None, None)

    def test_input_bounded_discard_and_close(self):
        self.device.start()
        for value in range(52):
            self.capture(value)
        self.assertEqual(self.device.read(), b"\x02\x00" * 480)
        self.device.discard_input()
        self.assertIsNone(self.device.read())
        self.capture(1234)
        self.device.cue()
        self.assertTrue(self.device.pending)
        mic, speaker = self.device._mic, self.device._speaker
        self.device.close()
        self.assertFalse(mic.active or speaker.active or self.device.pending)
        self.assertIsNone(self.device.read())

    @patch("vela.audio.time.monotonic")
    def test_split_samples_padding_and_played_duration(self, clock):
        clock.return_value = 12.0
        self.device.start()
        self.device.write(b"\x02")
        self.assertEqual(self.render(), bytes(FRAME_BYTES))
        self.device.write(b"\x00" + b"\x02\x00" * 119)
        self.assertEqual(self.render(), b"\x02\x00" * 120 + bytes(720))
        self.assertEqual(self.device.played_ms, 0)
        self.assertTrue(self.device.pending)
        clock.return_value = 12.02
        self.assertFalse(self.device.pending)
        self.assertEqual(self.device.played_ms, 5)
        self.device.cue()
        self.device.clear()
        self.assertEqual(self.device.played_ms, 0)
        self.assertFalse(self.device.pending)
        self.assertEqual(self.render(), bytes(FRAME_BYTES))

    def test_48k_fallback_and_filter_reset(self):
        def native_only(**options):
            if options["samplerate"] == RATE:
                raise ValueError
            return Stream(**options)

        self.sd.RawInputStream = self.sd.RawOutputStream = native_only
        self.device.start()
        self.capture(15000)
        frame = self.device.read()
        self.assertEqual(len(frame), FRAME_BYTES)
        self.assertEqual(np.frombuffer(frame, "<i2")[-1], 15000)
        self.device.write(frame)
        played = np.frombuffer(self.render(), "<i2")
        self.assertEqual(len(played), 960)
        self.assertAlmostEqual(played[-1], 15000, delta=30)
        self.device.discard_input()
        self.device.clear()
        self.capture(0)
        self.assertEqual(self.device.read(), bytes(FRAME_BYTES))
        self.assertEqual(self.render(), bytes(FRAME_BYTES * 2))

    @patch("vela.audio.MAX_OUTPUT", 4)
    def test_lag_and_device_failure(self):
        self.device.start()
        self.device.write(bytes(4))
        with self.assertRaises(BufferError):
            self.device.write(bytes(2))
        self.device._speaker.active = False
        with self.assertRaises(RuntimeError):
            self.device.read()

    def test_input_start_failure_releases_output(self):
        stream = Stream()
        self.sd.RawOutputStream = lambda **opts: stream
        self.sd.RawInputStream = lambda **opts: None
        with self.assertRaises(RuntimeError):
            self.device.start()
        self.assertFalse(stream.active)
