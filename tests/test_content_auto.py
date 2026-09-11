"""Content-follow classifies the live mix from its spectrum, not a neural net.

These tests use synthetic tones so the rules stay pinned: speech-band energy
is dialogue, rumble plus speech is action, rumble without speech is bass music.
"""

from __future__ import annotations

import unittest

import numpy as np

from eqapp.content_auto import ContentAuto, classify_features, extract_features


def tone(freq: float, seconds: float = 0.12, rate: int = 48000, amp: float = 0.2) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def mix(*parts: np.ndarray) -> np.ndarray:
    length = min(len(p) for p in parts)
    stacked = np.stack([p[:length] for p in parts], axis=0)
    return stacked.mean(axis=0).astype(np.float32)


class FeatureClassifyTests(unittest.TestCase):
    def test_silence_is_quiet(self):
        features = extract_features(np.zeros(4096, dtype=np.float32), 48000)
        self.assertEqual(classify_features(features), "quiet")

    def test_speech_band_tones_are_dialogue(self):
        signal = mix(tone(800), tone(1500), tone(2500))
        self.assertEqual(classify_features(extract_features(signal, 48000)), "dialogue")

    def test_sub_bass_without_speech_is_bass(self):
        signal = mix(tone(40, amp=0.4), tone(70, amp=0.35))
        self.assertEqual(classify_features(extract_features(signal, 48000)), "bass")

    def test_rumble_plus_speech_is_action(self):
        signal = mix(tone(40, amp=0.45), tone(70, amp=0.3), tone(2000, amp=0.22))
        self.assertEqual(classify_features(extract_features(signal, 48000)), "action")

    def test_broadband_music_is_music(self):
        signal = mix(tone(80, amp=0.12), tone(250, amp=0.12), tone(1000, amp=0.12),
                     tone(4000, amp=0.1), tone(8000, amp=0.08))
        self.assertEqual(classify_features(extract_features(signal, 48000)), "music")


class FollowerTests(unittest.TestCase):
    def test_one_frame_of_speech_does_not_yank_a_music_curve(self):
        follower = ContentAuto()
        music = mix(tone(80), tone(250), tone(1000), tone(4000), tone(8000))
        speech = mix(tone(800), tone(1500), tone(2500))
        for _ in range(60):
            follower.observe(music, 48000)
        before = follower.label
        follower.observe(speech, 48000)
        self.assertEqual(follower.label, before)

    def test_sustained_dialogue_lands_on_tv_dialogue_gains(self):
        follower = ContentAuto()
        speech = mix(tone(800), tone(1500), tone(2500))
        for _ in range(80):
            label, gains = follower.observe(speech, 48000)
        self.assertEqual(label, "dialogue")
        self.assertEqual(follower.preset_name, "TV Dialogue")
        self.assertGreater(gains[6], gains[0])
