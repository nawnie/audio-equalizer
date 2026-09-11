"""The live path is a Windows routing problem, but the filter still has to
move energy or takeover would just play a delayed copy of the dry mix."""

from __future__ import annotations

import unittest

import numpy as np

from eqapp.dsp import EqualizerProcessor


class ProcessorGainTests(unittest.TestCase):
    def test_one_kilohertz_band_boost_raises_a_one_kilohertz_tone(self):
        sample_rate = 48000
        time = np.arange(sample_rate) / sample_rate
        tone = np.stack([0.1 * np.sin(2 * np.pi * 1000 * time)] * 2, axis=1).astype(np.float32)
        processor = EqualizerProcessor(sample_rate, 2)
        flat = processor.process(tone.copy())
        processor.set_gains([0, 0, 0, 0, 0, 12, 0, 0, 0, 0])
        boosted = processor.process(tone.copy())
        flat_rms = float(np.sqrt(np.mean(flat ** 2)))
        boosted_rms = float(np.sqrt(np.mean(boosted ** 2)))
        ratio_db = 20.0 * np.log10(boosted_rms / max(flat_rms, 1e-12))
        self.assertGreater(ratio_db, 10.0)
        self.assertLess(ratio_db, 13.0)

    def test_preamp_range_is_minus_eight_to_plus_six(self):
        from eqapp import dsp
        self.assertEqual(dsp.PREAMP_MIN_DB, -8.0)
        self.assertEqual(dsp.PREAMP_MAX_DB, 6.0)
        self.assertEqual(dsp.clamp_preamp_db(-19.0), -8.0)
        self.assertEqual(dsp.clamp_preamp_db(12.0), 6.0)
        self.assertEqual(dsp.clamp_preamp_db(-4.2), -4.2)
        # All-band +12dB wants about -19dB of headroom; Auto must stop at -8.
        self.assertEqual(dsp.suggested_preamp_db([12] * dsp.NUM_BANDS), -8.0)
        self.assertEqual(dsp.nudge_preamp_db(0.0, 1), 0.5)
        self.assertEqual(dsp.nudge_preamp_db(-8.0, -1), -8.0)
        self.assertEqual(dsp.nudge_preamp_db(6.0, 1), 6.0)

    def test_highpass_at_80_hz_kills_rumble_and_leaves_one_kilohertz(self):
        from eqapp import dsp
        sample_rate = 48000
        time = np.arange(sample_rate) / sample_rate
        rumble = np.stack([0.5 * np.sin(2 * np.pi * 30 * time)] * 2, axis=1)
        voice = np.stack([0.5 * np.sin(2 * np.pi * 1000 * time)] * 2, axis=1)
        processor = dsp.EqualizerProcessor(sample_rate, 2)
        processor.set_highpass_hz(80.0)
        rumble_out = processor.process(rumble.astype(np.float32))
        processor = dsp.EqualizerProcessor(sample_rate, 2)
        processor.set_highpass_hz(80.0)
        voice_out = processor.process(voice.astype(np.float32))
        rumble_db = 20 * np.log10(max(float(np.sqrt(np.mean(rumble_out[2000:] ** 2))), 1e-12))
        voice_db = 20 * np.log10(max(float(np.sqrt(np.mean(voice_out[2000:] ** 2))), 1e-12))
        self.assertLess(rumble_db, voice_db - 10.0)
        self.assertGreater(voice_db, -12.0)
