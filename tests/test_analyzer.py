from __future__ import annotations

import unittest

import numpy as np

from voicecraft.analyzer import analyze, recommendations


class AnalyzerTests(unittest.TestCase):
    def test_silence_is_reported_without_crashing(self):
        result = analyze(np.zeros(48_000, dtype=np.float32), 48_000)
        self.assertEqual(result["speech_activity_percent"], 0.0)
        self.assertEqual(result["f0_median_hz"], 0.0)
        self.assertIsNone(result["snr_proxy_db"])
        self.assertTrue(recommendations(result))

    def test_voiced_tone_produces_pitch_estimate(self):
        rate = 48_000
        t = np.arange(rate, dtype=np.float32) / rate
        signal = (0.08 * np.sin(2 * np.pi * 180 * t)).astype(np.float32)
        result = analyze(signal, rate)
        self.assertGreater(result["f0_median_hz"], 150)
        self.assertLess(result["f0_median_hz"], 210)
        self.assertGreaterEqual(result["voiced_frame_percent"], 0)
        self.assertLessEqual(result["voiced_frame_percent"], 100)

    def test_clipping_and_duration_are_measured(self):
        signal = np.zeros(24_000, dtype=np.float32)
        signal[5_000:15_000] = 1.0
        result = analyze(signal, 48_000)
        self.assertAlmostEqual(result["duration_s"], 0.5, places=3)
        self.assertGreater(result["clipping_percent"], 0)


if __name__ == "__main__":
    unittest.main()
