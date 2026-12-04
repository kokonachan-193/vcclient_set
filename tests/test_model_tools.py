import pickle
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import fake_ml  # noqa: E402

from voicecraft import model_tools as mt  # noqa: E402
from voicecraft import models as lib  # noqa: E402


def write_ckpt(path, ckpt):
    with open(path, "wb") as f:
        pickle.dump(ckpt, f)


class WithoutLibrariesTests(unittest.TestCase):
    def test_friendly_error_when_torch_missing(self):
        fake_ml.uninstall()
        real = sys.modules.get("torch")
        sys.modules["torch"] = None  # makes "import torch" raise ImportError
        try:
            with self.assertRaises(mt.ModelToolError) as cm:
                mt.read_metadata(Path("x.pth"))
            self.assertIn("setup_tools.bat", str(cm.exception))
        finally:
            sys.modules.pop("torch", None)
            if real is not None:
                sys.modules["torch"] = real


class ModelToolTests(unittest.TestCase):
    def setUp(self):
        fake_ml.install()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        fake_ml.uninstall()
        self.tmp.cleanup()

    # ---------------- metadata

    def test_metadata(self):
        p = self.dir / "a.pth"
        write_ckpt(p, fake_ml.rvc_checkpoint())
        meta = mt.read_metadata(p)
        self.assertTrue(meta["is_rvc_inference_model"])
        self.assertEqual(meta["sample_rate"], "40k")
        self.assertTrue(meta["pitch_guidance"])
        self.assertEqual(meta["version"], "v2")
        self.assertEqual(meta["parameters"], 192 * 768 + 512 * 192 * 7 + 256)
        text = mt.format_metadata(meta)
        self.assertIn("サンプルレート: 40k", text)
        self.assertIn("ピッチ対応 (f0): あり", text)

    def test_training_checkpoint_is_identified(self):
        p = self.dir / "G_100.pth"
        write_ckpt(p, {"model": {}, "iteration": 100})
        meta = mt.read_metadata(p)
        self.assertFalse(meta["is_rvc_inference_model"])
        self.assertIn("学習途中", mt.format_metadata(meta))

    def test_unsafe_file_is_refused(self):
        p = self.dir / "evil.pth"
        p.write_bytes(b"UNSAFE pickle")
        with self.assertRaises(mt.ModelToolError) as cm:
            mt.read_metadata(p)
        self.assertIn("安全", str(cm.exception))

    # ---------------- blend

    def test_blend_is_weighted_average_and_keeps_dtype(self):
        a, b = fake_ml.rvc_checkpoint(1), fake_ml.rvc_checkpoint(2)
        out = mt.blend_checkpoints(a, b, 0.7, "007", "alto")
        k = "emb_g.weight"
        expected = (a["weight"][k].a.astype(np.float32) * 0.7 + b["weight"][k].a.astype(np.float32) * 0.3)
        np.testing.assert_allclose(out["weight"][k].a.astype(np.float32), expected, rtol=1e-2, atol=1e-2)
        self.assertEqual(out["weight"][k].dtype, np.float16)
        self.assertEqual(out["sr"], "40k")
        self.assertEqual(out["info"], "VoiceCraft blend: 007 70% + alto 30%")
        self.assertEqual(a["info"], "trained")  # inputs untouched

    def test_blend_extremes_equal_inputs(self):
        a, b = fake_ml.rvc_checkpoint(1, dtype=np.float32), fake_ml.rvc_checkpoint(2, dtype=np.float32)
        out = mt.blend_checkpoints(a, b, 1.0)
        for k in a["weight"]:
            np.testing.assert_array_equal(out["weight"][k].a, a["weight"][k].a)

    def test_incompatible_models_are_refused(self):
        a = fake_ml.rvc_checkpoint(1)
        for b in (fake_ml.rvc_checkpoint(2, sr="48k"), fake_ml.rvc_checkpoint(2, f0=0),
                  fake_ml.rvc_checkpoint(2, version="v1"), fake_ml.rvc_checkpoint(2, speakers=3)):
            self.assertTrue(mt.check_merge_compatible(a, b))
            with self.assertRaises(mt.ModelToolError):
                mt.blend_checkpoints(a, b, 0.5)
        with self.assertRaises(mt.ModelToolError):
            mt.blend_checkpoints(a, fake_ml.rvc_checkpoint(2), 1.5)

    def test_blend_files_never_overwrites(self):
        pa, pb, out = self.dir / "a.pth", self.dir / "b.pth", self.dir / "c.pth"
        write_ckpt(pa, fake_ml.rvc_checkpoint(1))
        write_ckpt(pb, fake_ml.rvc_checkpoint(2))
        before = pa.read_bytes()
        steps = []
        meta = mt.blend_model_files(pa, pb, 0.5, out, steps.append)
        self.assertTrue(out.exists())
        self.assertTrue(meta["is_rvc_inference_model"])
        self.assertEqual(pa.read_bytes(), before)
        self.assertTrue(steps)
        with self.assertRaises(mt.ModelToolError):
            mt.blend_model_files(pa, pb, 0.5, out)

    # ---------------- index

    def _write_index(self, path, n, d=32):
        faiss = sys.modules["faiss"]
        rng = np.random.default_rng(0)
        faiss.write_index(fake_ml.FakeIndex(d, rng.normal(size=(n, d)), nlist=50), str(path))

    def test_shrink_index(self):
        src, dest = self.dir / "big.index", self.dir / "small.index"
        self._write_index(src, 5000)
        before = src.read_bytes()
        result = mt.shrink_index(src, dest, target_vectors=500)
        self.assertEqual(result["before_vectors"], 5000)
        info = mt.read_index_info(dest)
        self.assertEqual(info["vectors"], 500)
        self.assertEqual(info["dimension"], 32)
        self.assertEqual(info["ivf_lists"], mt.ivf_list_count(500))
        self.assertEqual(src.read_bytes(), before)

    def test_shrink_refuses_small_or_existing(self):
        src = self.dir / "s.index"
        self._write_index(src, 300)
        with self.assertRaises(mt.ModelToolError):
            mt.shrink_index(src, self.dir / "o.index", target_vectors=1000)
        self._write_index(self.dir / "big.index", 2000)
        (self.dir / "exists.index").write_bytes(b"x")
        with self.assertRaises(mt.ModelToolError):
            mt.shrink_index(self.dir / "big.index", self.dir / "exists.index", target_vectors=500)

    def test_ivf_list_rule_matches_rvc(self):
        self.assertEqual(mt.ivf_list_count(10000), min(int(16 * 100), 10000 // 39))

    def test_install_generated_index_archives_old(self):
        root = self.dir / "models"
        (root / "m").mkdir(parents=True)
        (root / "m" / "m.pth").write_bytes(b"p")
        (root / "m" / "m.index").write_bytes(b"OLD")
        gen = root / "m" / ".m.shrunk.index"
        gen.write_bytes(b"NEW")
        entry = lib.scan_model(root / "m")
        self.assertEqual([p.name for p in entry.index_files], ["m.index"])  # dotfile hidden
        final = lib.install_generated_index(entry, gen)
        self.assertEqual(final.read_bytes(), b"NEW")
        self.assertEqual(len(list((root / "_trash").iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
