# SPDX-License-Identifier: Apache-2.0
"""Offline MFCC and streaming tests. These fixtures are not a speech benchmark."""

import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from vela.wake import WakeDetector, enroll


def sample(seed, length=0.55, pitch=120, gain=0.07, noise=0.00035, reverse=False):
    # Voiced harmonic stacks with two changing formants and a vowel transition.
    rng = np.random.default_rng(seed)
    wave = rng.normal(0, noise, 48000)
    t = np.arange(round(length * 24000)) / 24000
    phase = t / length
    formant1 = np.interp(phase, [0, 0.35, 0.6, 0.9], [250, 610, 310, 530])
    formant2 = np.interp(phase, [0, 0.35, 0.6, 0.9], [900, 1920, 1250, 1350])
    utterance = np.zeros_like(t)
    for hz in pitch * np.arange(1, 25):
        weight = np.exp(-(((hz - formant1) / 155) ** 2)) + 0.6 * np.exp(
            -(((hz - formant2) / 180) ** 2)
        )
        utterance += weight * np.sin(2 * np.pi * hz * t + rng.random() * 4)
    utterance *= gain * np.sin(np.pi * phase) ** 0.4
    wave[8400 : 8400 + len(t)] += utterance[::-1] if reverse else utterance
    return (np.clip(wave, -1, 1) * 32767).astype("<i2").tobytes()


def scan(detector, clip):
    return [
        offset // 960
        for offset in range(0, len(clip), 960)
        if detector.feed(clip[offset : offset + 960])
    ]


class WakeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "user" / "profile.json"
        self.clips = [sample(i, 0.48 + 0.03 * i, 110 + 4 * i) for i in range(5)]
        enroll(self.path, self.clips)
        self.detector = WakeDetector.load(self.path)

    def test_held_out_and_repeated(self):
        times = scan(self.detector, sample(6, 0.62, 126, 0.046))
        self.assertEqual(len(times), 1)
        self.assertTrue(50 <= times[0] <= 58)
        self.assertEqual(len(scan(self.detector, sample(7) * 2)), 2)

    def test_fan_noise(self):
        self.assertEqual(len(scan(self.detector, sample(8, noise=0.006))), 1)
        self.assertFalse(scan(self.detector, sample(8, noise=0.006, gain=0)))

    def test_reject_other_patterns(self):
        self.assertFalse(scan(self.detector, sample(9, reverse=True)))
        self.assertFalse(scan(self.detector, sample(9, gain=0, noise=0.009)))
        self.assertFalse(scan(self.detector, bytes(48000 * 2)))
        self.assertFalse(scan(self.detector, sample(9, length=0.09)))

    def test_reset_and_frame_size(self):
        clip = sample(9)
        self.assertFalse(scan(self.detector, clip[: 960 * 45]))
        self.detector.reset()
        self.assertFalse(scan(self.detector, clip[960 * 45 :]))
        with self.assertRaises(ValueError):
            self.detector.feed(b"bad")

    def test_invalid_enrollment_preserves_profile(self):
        saved = self.path.read_bytes()
        for bad in (b"short", bytes(96000), b"\xff\x7f" * 48000, sample(9, length=0.1)):
            with self.assertRaises(ValueError):
                enroll(self.path, [bad] + self.clips[1:])
        with self.assertRaises(ValueError):
            enroll(self.path, self.clips[:4])
        self.assertEqual(saved, self.path.read_bytes())

    def test_profile_structure_and_corruption(self):
        profile = json.loads(self.path.read_bytes())
        self.assertEqual(set(profile), {"features", "version"})
        self.assertEqual(len(profile["features"][0][0]), 13)
        profile["features"][0][0][0] = float("nan")
        for raw in (json.dumps(profile), "{}", "x" * 140000):
            self.path.write_text(raw)
            with self.assertRaises(ValueError):
                WakeDetector.load(self.path)
