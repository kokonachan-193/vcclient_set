import unittest

from voicecraft.recommend import evaluate_output, make_candidates, semitones

INPUT = {  # the user's first real report
    "speech_peak_dbfs": -10.1, "speech_frame_p10_dbfs": -38.1, "noise_floor_proxy_dbfs": -77.3,
    "snr_proxy_db": 49.5, "f0_median_hz": 111.5, "f0_std_hz": 59.3, "f0_variation_semitones": 6.0,
    "pitch_confidence_mean": 0.443,
}
GOOD_OUTPUT = {"f0_median_hz": 222.0, "f0_std_hz": 40.0, "f0_variation_semitones": 5.5,
               "pitch_confidence_mean": 0.6, "spectral_flatness": 0.02, "clipping_percent": 0.0,
               "band_high_5000_12000_ratio": 0.05, "speech_peak_dbfs": -8.0}
CURRENT = {"pitch": 12.0, "index_rate": 0.65, "protect": 0.33, "rms_mix": 0.25}


class CandidateTests(unittest.TestCase):
    def test_three_candidates_with_scores_and_shared_pitch(self):
        cands = make_candidates(INPUT, 220.0, 0.5)
        self.assertEqual({c.key for c in cands}, {"natural", "balanced", "model"})
        for c in cands:
            self.assertEqual(c.values["pitch"], 12.0)
            self.assertEqual(c.values["f0_detector"], "rmvpe")
            self.assertTrue(0 <= c.score <= 100)
            self.assertEqual(len(c.stars), 5)
        self.assertEqual([c.score for c in cands], sorted([c.score for c in cands], reverse=True))

    def test_preference_slider_changes_ranking(self):
        self.assertEqual(make_candidates(INPUT, 220.0, 0.0)[0].key, "natural")
        self.assertEqual(make_candidates(INPUT, 220.0, 1.0)[0].key, "model")

    def test_unknown_model_pitch_keeps_current_and_lowers_model_score(self):
        known = {c.key: c for c in make_candidates(INPUT, 220.0)}
        unknown = {c.key: c for c in make_candidates(INPUT, None, current_pitch=3.0)}
        self.assertEqual(unknown["balanced"].values["pitch"], 3.0)
        self.assertLess(unknown["model"].model_score, known["model"].model_score)

    def test_bad_input_lowers_scores(self):
        quiet = {**INPUT, "speech_peak_dbfs": -33.9}
        a = {c.key: c.score for c in make_candidates(INPUT, 220.0)}
        b = {c.key: c.score for c in make_candidates(quiet, 220.0)}
        self.assertTrue(all(b[k] < a[k] for k in a))

    def test_silence_threshold_between_noise_and_speech(self):
        thr = make_candidates(INPUT, 220.0)[0].values["silent_threshold_db"]
        self.assertTrue(-77.3 < thr < -38.1)
        self.assertEqual(thr % 5, 0)


class EvaluationTests(unittest.TestCase):
    def test_good_output_scores_high_without_big_changes(self):
        ev = evaluate_output(GOOD_OUTPUT, 220.0, CURRENT, INPUT)
        self.assertGreaterEqual(ev.model_score, 90)
        self.assertGreaterEqual(ev.natural_score, 90)
        self.assertNotIn("pitch", ev.adjustments)

    def test_wrong_pitch_is_corrected(self):
        ev = evaluate_output({**GOOD_OUTPUT, "f0_median_hz": 111.0}, 220.0, {**CURRENT, "pitch": 0.0})
        self.assertEqual(ev.adjustments["pitch"], 12.0)
        self.assertLess(ev.model_score, 20)

    def test_robotic_and_metallic_output(self):
        bad = {**GOOD_OUTPUT, "f0_variation_semitones": 1.0, "spectral_flatness": 0.15}
        ev = evaluate_output(bad, 220.0, CURRENT)
        self.assertLess(ev.natural_score, 60)
        self.assertLess(ev.adjustments["index_rate"], 0.65)
        self.assertGreater(ev.adjustments["protect"], 0.33)
        self.assertLess(ev.adjustments["rms_mix"], 0.25)

    def test_pitch_jumps_suggest_rmvpe(self):
        ev = evaluate_output({**GOOD_OUTPUT, "f0_std_hz": 150.0}, 220.0, CURRENT)
        self.assertEqual(ev.adjustments["f0_detector"], "rmvpe")

    def test_vcclient_pitch_mismatch_is_reported(self):
        ev = evaluate_output({**GOOD_OUTPUT, "f0_median_hz": 140.0}, None, CURRENT, INPUT)
        self.assertIsNone(ev.model_score)
        self.assertTrue(any("VCClient 側の Pitch" in f for f in ev.findings))

    def test_semitones(self):
        self.assertAlmostEqual(semitones(110, 220), 12.0)


if __name__ == "__main__":
    unittest.main()
