# SPDX-License-Identifier: Apache-2.0
"""Local, user-enrolled Vela detector for isolated words. Never use for identity."""

from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import tempfile

import numpy as np

_SAMPLES = 480  # 20 ms of mono 24 kHz signed 16-bit PCM
_MIN_FRAMES, _MAX_FRAMES = 12, 60
_GAP = 7  # 140 ms of silence to close a candidate
_COEFFICIENTS = 13


def _filterbank():
    """Triangular mel filters and non-DC DCT-II basis for cepstral features."""
    edges = 700 * np.expm1(np.linspace(np.log1p(90 / 700), np.log1p(7600 / 700), 34))
    bins = np.fft.rfftfreq(1024, 1 / 24000)[:, None]
    slopes = (bins - edges[:-1]) / np.diff(edges)
    filters = np.maximum(0, np.minimum(slopes[:, :-1], 1 - slopes[:, 1:]))
    basis = np.cos(np.pi / 32 * (np.arange(32)[:, None] + 0.5) * np.arange(1, _COEFFICIENTS + 1))
    return filters / filters.sum(axis=0), basis


_MEL, _DCT = _filterbank()
_WINDOW = np.hanning(_SAMPLES * 2)


def _features(samples: np.ndarray) -> np.ndarray:
    frames = np.lib.stride_tricks.sliding_window_view(samples, len(_WINDOW))[::_SAMPLES]
    power = np.abs(np.fft.rfft(frames * _WINDOW, n=1024)) ** 2
    # Limit the effect of quiet spectral bins and discard absolute loudness.
    bands = power @ _MEL
    cepstra = np.log(np.maximum(bands, bands.max() * 1e-5 + 1e-12)) @ _DCT
    return cepstra / np.maximum(np.linalg.norm(cepstra, axis=1, keepdims=True), 1e-8)


def _distance(a: np.ndarray, b: np.ndarray) -> float:
    """Dynamic time warping with a small penalty for stretching either word."""
    rows, cols = len(a), len(b)
    if max(rows, cols) > 1.65 * min(rows, cols):
        return 2.0
    cost = 1 - a @ b.T
    prev = [0.0] + [float("inf")] * cols
    for row in cost:
        cur = [float("inf")]
        for j, value in enumerate(row):
            cur.append(float(value) + min(prev[j], prev[j + 1] + 0.03, cur[j] + 0.03))
        prev = cur
    return prev[-1] / max(rows, cols)


def _cutoff(templates: list[np.ndarray]) -> float:
    # Require each enrollment clip to match at least two others. Limit the
    # threshold even if poor recordings would give very high distances.
    distances = [[_distance(a, b) for b in templates if a is not b] for a in templates]
    typical = [sorted(row)[1] for row in distances]
    if max(typical) > 0.24:
        raise ValueError("Inconsistent samples. Say Vela the same way in all five clips.")
    return float(np.clip(np.median(typical) * 1.55 + 0.02, 0.04, 0.23))


def _samples(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<i2").astype(np.float64) / 32768


def _template(data: bytes) -> np.ndarray:
    if len(data) != 100 * _SAMPLES * 2:
        raise ValueError("Record two seconds of mono 24 kHz PCM for each Vela sample.")
    frames = _samples(data).reshape(100, _SAMPLES)
    levels = np.sqrt(np.mean(frames**2, axis=1))
    noise = np.median(np.r_[levels[:8], levels[-8:]])
    if np.mean(np.abs(frames) > 0.995) > 0.005:
        raise ValueError("Microphone clipped. Reduce the gain and try again.")
    if levels.max() < max(0.008, 6 * noise):
        raise ValueError("Vela was too quiet. Move closer or reduce background noise.")
    indices = np.flatnonzero(levels >= max(0.003, 3 * noise, levels.max() * 0.05))
    start, end = indices[0], indices[-1] + 1
    if (
        start < 8
        or end > 92
        or not _MIN_FRAMES <= end - start <= _MAX_FRAMES
        or np.diff(indices).max(initial=0) > _GAP
    ):
        raise ValueError("Say Vela once, with a short silence before and after.")
    features = _features(frames[start:end].ravel())
    if np.mean(np.var(features, axis=0)) < 0.001:
        raise ValueError("No clear speech variation. Say Vela once in a quiet room.")
    return features


def enroll(path: Path, clips: list[bytes]) -> None:
    """Validate five independent 2 s samples and atomically replace the local profile."""
    if len(clips) != 5:
        raise ValueError("Record exactly five Vela samples.")
    templates = [_template(clip) for clip in clips]
    _cutoff(templates)
    profile = {"version": 1, "features": [t.round(6).tolist() for t in templates]}
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w")
    tmp = Path(out.name)
    try:
        with out:
            json.dump(profile, out, allow_nan=False)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class WakeDetector:
    def __init__(self, templates: list[np.ndarray]):
        self.templates = templates
        self.threshold = _cutoff(templates)
        self.reset()

    @classmethod
    def load(cls, path: Path) -> WakeDetector:
        """Load only a bounded JSON feature set. Never deserialize executable objects."""
        try:
            with path.open("rb") as source:
                data = source.read(128 * 1024)
            if len(data) >= 128 * 1024:
                raise ValueError
            profile = json.loads(data)
            if profile["version"] != 1 or len(profile["features"]) != 5:
                raise ValueError
            templates = []
            for raw in profile["features"]:
                mat = np.asarray(raw, dtype=np.float64)
                if (
                    mat.ndim != 2
                    or mat.shape[1] != _COEFFICIENTS
                    or not _MIN_FRAMES - 1 <= len(mat) <= _MAX_FRAMES - 1
                    or not np.isfinite(mat).all()
                    or np.abs(mat).max() > 1
                    or np.mean(np.var(mat, axis=0)) < 0.00099
                ):
                    raise ValueError
                templates.append(mat)
            return cls(templates)
        except (TypeError, KeyError, ValueError, OverflowError, RecursionError) as exc:
            raise ValueError("Invalid Vela wake profile. Please re-enroll.") from exc

    def reset(self) -> None:
        self._levels: deque[float] = deque(maxlen=100)
        self._frames: list[np.ndarray] = []
        self._silent = 0
        self._too_long = False

    def feed(self, frame: bytes) -> bool:
        """Consume one 20 ms frame. Return true once, after the word ends."""
        if len(frame) != _SAMPLES * 2:
            raise ValueError("Expected 20 ms mono PCM16 at 24 kHz.")
        samples = _samples(frame)
        rms = float(np.sqrt(np.mean(samples**2)))
        # Keep only energy statistics across candidates. A fixed floor alone
        # can leave a fan or a new microphone gain looking like endless speech.
        self._levels.append(rms)
        if len(self._levels) < 8:
            return False
        noise = sorted(self._levels)[len(self._levels) // 10]
        active = rms >= max(0.003, 3 * noise)
        if not self._frames and not active:
            return False
        self._silent = 0 if active else self._silent + 1
        if len(self._frames) < _MAX_FRAMES + _GAP:
            self._frames.append(samples)
        else:
            self._too_long = True
        if self._silent < _GAP:
            return False
        frames, too_long = self._frames[:-_GAP], self._too_long
        self._frames, self._silent, self._too_long = [], 0, False
        if too_long or len(frames) < _MIN_FRAMES:
            return False
        levels = np.sqrt(np.mean(np.square(frames), axis=1))
        indices = np.flatnonzero(levels >= levels.max() * 0.05)
        start, end = indices[0], indices[-1] + 1
        if end - start < _MIN_FRAMES:
            return False
        features = _features(np.concatenate(frames[start:end]))
        return sum(_distance(features, t) < self.threshold for t in self.templates) >= 3
