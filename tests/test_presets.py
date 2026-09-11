"""Built-in curves must fit the ten ISO octave sliders and stay inside ±12 dB."""

from __future__ import annotations

import unittest

from eqapp import dsp, presets


class BuiltinPresetTests(unittest.TestCase):
    def test_every_builtin_has_ten_bands_inside_the_slider_range(self):
        self.assertEqual(presets.AUTO_PRESET, "Auto")
        self.assertNotIn("Auto", presets.BUILTIN_PRESETS)
        self.assertIn("Flat", presets.BUILTIN_PRESETS)
        self.assertEqual(presets.BUILTIN_PRESETS["Flat"], [0] * dsp.NUM_BANDS)
        for name, gains in presets.BUILTIN_PRESETS.items():
            with self.subTest(name=name):
                self.assertEqual(len(gains), dsp.NUM_BANDS)
                self.assertTrue(all(abs(g) <= dsp.MAX_GAIN_DB + 1e-9 for g in gains), gains)

    def test_sourced_listening_intents_are_present(self):
        names = set(presets.BUILTIN_PRESETS)
        for name in (
            "Quiet Listening",
            "Very Quiet",
            "In-room",
            "Bass and Air",
            "TV Dialogue",
            "Small Speakers",
            "Punch",
            "Vocal",
        ):
            self.assertIn(name, names)

    def test_quiet_listening_follows_iso226_60_vs_80_phon_shape(self):
        # 60-phon vs 80-phon difference is bass-up, slight 2–4 kHz dip, air at 16 kHz.
        gains = presets.BUILTIN_PRESETS["Quiet Listening"]
        self.assertGreater(gains[0], gains[2])
        self.assertGreater(gains[2], gains[5])
        self.assertLess(gains[6], 0.5)
        self.assertGreater(gains[9], 2.0)

    def test_in_room_is_olive_2013_bass_shelf_and_treble_cut(self):
        gains = presets.BUILTIN_PRESETS["In-room"]
        self.assertGreater(gains[0], 5.0)
        self.assertGreater(gains[1], 5.0)
        self.assertLess(gains[8], 0.0)
        self.assertLess(gains[9], 0.0)
