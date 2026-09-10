"""Routing rules for system-wide EQ.

The production change that would fail these tests is treating loopback as an
in-place insert into the speakers. Loopback is only a copy: unless Windows'
default output is the silent capture device, the user still hears the dry mix.
"""

from __future__ import annotations

import unittest

from eqapp.engine import AudioDevice
from eqapp.routing import (
    is_feedback_pair,
    normalize_endpoint_name,
    plan_route,
    prefer_virtual_capture,
)


def loopback(name: str, rate: int = 48000) -> AudioDevice:
    return AudioDevice(index=1, name=name, sample_rate=rate, channels=2, is_loopback=True)


def output(name: str, rate: int = 44100) -> AudioDevice:
    return AudioDevice(index=2, name=name, sample_rate=rate, channels=2, is_loopback=False)


SOUND = "Headphones (onn. 20'' Soundbar)"
STEAM = "Speakers (Steam Streaming Speakers)"


class NormalizeNameTests(unittest.TestCase):
    def test_loopback_suffix_and_quotes_collapse_to_the_same_endpoint(self):
        left = normalize_endpoint_name(SOUND + "  (system audio)")
        right = normalize_endpoint_name(SOUND.replace("''", '"'))
        self.assertEqual(left, right)


class FeedbackTests(unittest.TestCase):
    def test_same_headphones_on_both_sides_is_feedback(self):
        self.assertTrue(is_feedback_pair(loopback(SOUND), output(SOUND)))

    def test_steam_into_headphones_is_not_feedback(self):
        self.assertFalse(is_feedback_pair(loopback(STEAM), output(SOUND)))


class TakeoverTests(unittest.TestCase):
    def test_loopback_route_requires_windows_default_to_follow_the_capture_device(self):
        plan = plan_route(loopback(STEAM), output(SOUND), default_playback=SOUND)
        self.assertTrue(plan.takeover_required)
        self.assertEqual(plan.takeover_render_name, STEAM)
        self.assertFalse(plan.illegal_feedback)

    def test_same_device_pair_is_illegal_even_if_windows_default_already_matches(self):
        plan = plan_route(loopback(SOUND), output(SOUND), default_playback=SOUND)
        self.assertTrue(plan.illegal_feedback)
        self.assertFalse(plan.takeover_required)

    def test_dry_mix_warning_when_default_is_still_the_speakers(self):
        plan = plan_route(loopback(STEAM), output(SOUND), default_playback=SOUND)
        self.assertIn("dry", plan.user_hint.lower())

    def test_virtual_capture_prefers_steam_streaming_speakers(self):
        sources = [loopback(SOUND), loopback(STEAM), loopback("50S425 (NVIDIA High Definition Audio)")]
        picked = prefer_virtual_capture(sources, avoid=output(SOUND))
        self.assertIsNotNone(picked)
        self.assertEqual(picked.name, STEAM)


if __name__ == "__main__":
    unittest.main()
