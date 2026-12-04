import unittest

from voicecraft.tuning import suggest_tuning

# Values from a real VoiceCraft report (18.9 s recording).
REPORT = {
    "speech_peak_dbfs": -10.1, "clipping_percent": 0.0, "speech_dynamic_range_db": 14.8,
    "snr_proxy_db": 49.5, "f0_median_hz": 111.5, "f0_std_hz": 59.3,
    "pitch_confidence_mean": 0.443, "band_low_80_250_ratio": 0.790,
    "band_presence_2000_5000_ratio": 0.015,
}


class SuggestTuningTests(unittest.TestCase):
    def test_real_report_without_model_f0_keeps_pitch(self):
        s = suggest_tuning(REPORT, None, current_pitch=3.0)
        self.assertEqual(s.values["pitch"], 3.0)
        self.assertEqual(s.values["index_rate"], 0.65)
        self.assertAlmostEqual(s.values["protect"], 0.38)
        self.assertEqual(s.values["rms_mix"], 0.25)
        self.assertTrue(any("未設定" in r for r in s.reasons))
        self.assertTrue(any("約 6 dB" in a for a in s.advice))
        self.assertTrue(any("2〜5kHz" in a for a in s.advice))

    def test_pitch_from_model_f0(self):
        self.assertEqual(suggest_tuning(REPORT, 223.0).values["pitch"], 12.0)
        self.assertEqual(suggest_tuning(REPORT, 111.5).values["pitch"], 0.0)
        self.assertEqual(suggest_tuning(REPORT, 55.75).values["pitch"], -12.0)

    def test_pitch_is_clamped(self):
        self.assertEqual(suggest_tuning(REPORT, 111.5 * 64).values["pitch"], 24.0)

    def test_missing_f0(self):
        s = suggest_tuning({**REPORT, "f0_median_hz": None}, 220.0)
        self.assertEqual(s.values["pitch"], 0.0)

    def test_noisy_input_lowers_index_rate(self):
        self.assertEqual(suggest_tuning({**REPORT, "snr_proxy_db": 15.0}).values["index_rate"], 0.50)
        self.assertEqual(suggest_tuning({**REPORT, "snr_proxy_db": 25.0}).values["index_rate"], 0.60)
        self.assertEqual(suggest_tuning({**REPORT, "snr_proxy_db": None}).values["index_rate"], 0.60)

    def test_protect_rules(self):
        stable = {**REPORT, "pitch_confidence_mean": 0.8, "f0_std_hz": 10.0}
        self.assertEqual(suggest_tuning(stable).values["protect"], 0.33)
        weak = {**REPORT, "pitch_confidence_mean": 0.2, "f0_std_hz": 10.0}
        self.assertEqual(suggest_tuning(weak).values["protect"], 0.40)
        self.assertLessEqual(suggest_tuning({**REPORT, "pitch_confidence_mean": 0.1}).values["protect"], 0.5)

    def test_rms_mix_rules(self):
        self.assertEqual(suggest_tuning({**REPORT, "speech_dynamic_range_db": 25}).values["rms_mix"], 0.40)
        self.assertEqual(suggest_tuning({**REPORT, "speech_dynamic_range_db": 5}).values["rms_mix"], 0.15)

    def test_clipping_advice(self):
        s = suggest_tuning({**REPORT, "clipping_percent": 1.2})
        self.assertTrue(any("音割れ" in a for a in s.advice))


if __name__ == "__main__":
    unittest.main()
