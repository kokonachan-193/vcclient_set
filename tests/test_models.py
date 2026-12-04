import json
import tempfile
import unittest
from pathlib import Path

from voicecraft import models as m


class ModelLibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "models"
        self.src = Path(self.tmp.name) / "src"
        self.src.mkdir()
        (self.src / "voice.pth").write_bytes(b"PTH")
        (self.src / "voice.index").write_bytes(b"INDEX")
        (self.src / "face.png").write_bytes(b"PNG")

    def tearDown(self):
        self.tmp.cleanup()

    def test_existing_layout_is_detected_without_profile(self):
        d = self.root / "007"
        d.mkdir(parents=True)
        for n in ("007.pth", "007.index", "007.jpg"):
            (d / n).write_bytes(b"x")
        [entry] = m.list_models(self.root)
        self.assertEqual(entry.name, "007")
        self.assertEqual(entry.pth.name, "007.pth")
        self.assertEqual(entry.image.name, "007.jpg")
        self.assertEqual(entry.profile["index_rate"], 0.65)
        self.assertEqual(entry.problems(), [])

    def test_import_copies_files_and_writes_profile(self):
        entry = m.import_model(self.root, "alto", self.src / "voice.pth", self.src / "voice.index",
                               self.src / "face.png", {"voice_f0_hz": 210})
        self.assertEqual(sorted(p.name for p in entry.path.iterdir()),
                         ["alto.index", "alto.png", "alto.pth", "model.json"])
        self.assertEqual(entry.profile["voice_f0_hz"], 210.0)
        self.assertEqual(entry.profile["display_name"], "alto")
        self.assertTrue((self.src / "voice.pth").exists())  # source untouched

    def test_import_refuses_overwrite_and_bad_input(self):
        m.import_model(self.root, "alto", self.src / "voice.pth")
        with self.assertRaises(m.ModelError):
            m.import_model(self.root, "alto", self.src / "voice.pth")
        with self.assertRaises(m.ModelError):
            m.import_model(self.root, "beta", self.src / "voice.index")
        for bad in ("", "../x", "a/b", "con", "_trash", "名前"):
            with self.assertRaises(m.ModelError):
                m.import_model(self.root, bad, self.src / "voice.pth")
        self.assertEqual([e.name for e in m.list_models(self.root)], ["alto"])

    def test_profile_is_clamped_and_saved(self):
        entry = m.import_model(self.root, "alto", self.src / "voice.pth")
        saved = m.save_profile(entry.path, {"pitch": 99, "protect": 2, "index_rate": "x",
                                            "notes": "メモ", "unknown": 1})
        self.assertEqual(saved["pitch"], 24.0)
        self.assertEqual(saved["protect"], 0.5)
        self.assertEqual(saved["index_rate"], 0.65)
        data = json.loads((entry.path / "model.json").read_text(encoding="utf-8"))
        self.assertNotIn("unknown", data)
        self.assertEqual(m.load_profile(entry.path)["notes"], "メモ")

    def test_rename_and_archive(self):
        m.import_model(self.root, "alto", self.src / "voice.pth")
        renamed = m.rename_model(self.root, "alto", "soprano")
        self.assertEqual(renamed.profile["display_name"], "soprano")
        with self.assertRaises(m.ModelError):
            m.rename_model(self.root, "missing", "x")
        archived = m.archive_model(self.root, "soprano")
        self.assertTrue(archived.exists())
        self.assertEqual(m.list_models(self.root), [])  # _trash is not listed

    def test_replace_index_archives_old_one(self):
        entry = m.import_model(self.root, "alto", self.src / "voice.pth", self.src / "voice.index")
        new_index = self.src / "better.index"
        new_index.write_bytes(b"NEW")
        entry = m.add_file(entry, new_index)
        self.assertEqual(entry.index.read_bytes(), b"NEW")
        trash = list((self.root / "_trash").iterdir())
        self.assertEqual(len(trash), 1)
        with self.assertRaises(m.ModelError):
            m.add_file(entry, self.src / "voice.pth")

    def test_file_details_never_unpickles(self):
        entry = m.import_model(self.root, "alto", self.src / "voice.pth")
        info = m.file_details(entry.pth, with_hash=True)
        self.assertEqual(info["bytes"], 3)
        self.assertEqual(len(info["sha256"]), 64)
        self.assertEqual(info["format"], "legacy / unknown")


if __name__ == "__main__":
    unittest.main()
