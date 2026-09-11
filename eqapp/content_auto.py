"""Deterministic content-follow: classify the live mix, ease toward a preset.

This is not a neural net. Each block is an FFT, a few energy ratios, and a
vote. The ratios are the same ideas a mixing desk uses: rumble below 120 Hz,
speech in the 500 Hz–4 kHz STI bands, air above 6 kHz. A one-frame scene cut
cannot yank the curve; a class has to win a majority of the last second and a
half, then the sliders ease toward that class's preset instead of jumping.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from . import dsp, presets

FFT_SIZE = 4096
HISTORY = 45          # ~1.5 s of GUI ticks
MAJORITY = 27         # 60% of HISTORY
BLEND = 0.08          # fraction of the remaining gap closed each tick

# What each class does to the ten bands. These are existing listening-intent
# presets, not a new invented curve.
LABEL_TO_PRESET = {
    "quiet": "Quiet Listening",
    "dialogue": "TV Dialogue",
    "action": "Game Detail",
    "bass": "Punch",
    "music": "In-room",
}

QUIET_RMS = 0.004
RUMBLE_HI = 0.40
SPEECH_IN_ACTION = 0.06
SPEECH_HI = 0.55
RUMBLE_LO = 0.20


@dataclass(frozen=True)
class Features:
    """One snapshot of the mix, as energy ratios and a loudness number."""
    rms: float
    rumble: float
    speech: float
    air: float
    centroid_hz: float


def extract_features(block: np.ndarray, sample_rate: int) -> Features:
    """Measure rumble / speech / air from a mono block.

    Rumble is 20–120 Hz (explosions, 808s, HVAC). Speech is 500 Hz–4 kHz, the
    bands IEC 60268-16 weights most for intelligibility. Air is 6–16 kHz.
    """
    mono = np.asarray(block, dtype=np.float64).reshape(-1)
    if mono.size == 0:
        return Features(0.0, 0.0, 0.0, 0.0, 0.0)
    rms = float(np.sqrt(np.mean(mono * mono)))
    if rms < 1e-8:
        return Features(rms, 0.0, 0.0, 0.0, 0.0)

    n = min(mono.size, FFT_SIZE)
    work = np.zeros(FFT_SIZE, dtype=np.float64)
    work[-n:] = mono[-n:]
    window = np.hanning(FFT_SIZE)
    spectrum = np.abs(np.fft.rfft(work * window))
    power = spectrum * spectrum
    freqs = np.fft.rfftfreq(FFT_SIZE, 1.0 / sample_rate)
    total = float(power.sum()) + 1e-20

    def band(lo: float, hi: float) -> float:
        mask = (freqs >= lo) & (freqs < hi)
        return float(power[mask].sum()) / total

    rumble = band(20.0, 120.0)
    speech = band(500.0, 4000.0)
    air = band(6000.0, 16000.0)
    centroid = float((freqs * power).sum() / total)
    return Features(rms=rms, rumble=rumble, speech=speech, air=air, centroid_hz=centroid)


def classify_features(features: Features) -> str:
    """Pick one listening class. Order matters: quiet first, then action
    (rumble *and* speech, typical of a movie), then bass-only, then dialogue."""
    if features.rms < QUIET_RMS:
        return "quiet"
    if features.rumble >= RUMBLE_HI and features.speech >= SPEECH_IN_ACTION:
        return "action"
    if features.rumble >= RUMBLE_HI:
        return "bass"
    if features.speech >= SPEECH_HI and features.rumble < RUMBLE_LO:
        return "dialogue"
    return "music"


def _preset_gains(label: str) -> np.ndarray:
    name = LABEL_TO_PRESET[label]
    return np.asarray(presets.BUILTIN_PRESETS[name], dtype=np.float64)


class ContentAuto:
    """Holds votes and the currently easing curve."""

    def __init__(self):
        self._buffer = np.zeros(FFT_SIZE, dtype=np.float32)
        self._votes: deque[str] = deque(maxlen=HISTORY)
        self.label = "music"
        self.gains = _preset_gains("music").copy()

    @property
    def preset_name(self) -> str:
        return LABEL_TO_PRESET[self.label]

    def reset(self) -> None:
        self._votes.clear()
        self.label = "music"
        self.gains = _preset_gains("music").copy()
        self._buffer[:] = 0.0

    def observe(self, block: np.ndarray, sample_rate: int) -> tuple[str, np.ndarray]:
        """Fold one capture block in, maybe change class, ease the curve."""
        if block is None or np.asarray(block).size == 0:
            return self.label, self.gains.copy()
        mono = np.asarray(block, dtype=np.float32)
        if mono.ndim > 1:
            mono = mono.mean(axis=1)
        count = min(len(mono), FFT_SIZE)
        if count == FFT_SIZE:
            self._buffer[:] = mono[-FFT_SIZE:]
        else:
            self._buffer[:-count] = self._buffer[count:]
            self._buffer[-count:] = mono[-count:]

        features = extract_features(self._buffer, sample_rate)
        vote = classify_features(features)
        self._votes.append(vote)
        winner = max(set(self._votes), key=self._votes.count)
        if self._votes.count(winner) >= MAJORITY:
            self.label = winner

        target = _preset_gains(self.label)
        self.gains += (target - self.gains) * BLEND
        self.gains = np.clip(self.gains, -dsp.MAX_GAIN_DB, dsp.MAX_GAIN_DB)
        return self.label, self.gains.copy()
