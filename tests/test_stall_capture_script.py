"""Headless coverage for scripts/stall_capture.py sampling and report (#2276)."""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
_spec = importlib.util.spec_from_file_location("stall_capture_script", ROOT / "scripts" / "stall_capture.py")
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)


class StallCaptureScriptTests(unittest.TestCase):
    def test_sample_with_no_cast_active_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sc, "_ss", return_value={}):
            row = sc.sample(Path(tmp), 8767, {})
        self.assertIn("t", row)
        self.assertNotIn("send_q", row)

    def test_report_without_marks_prompts_for_enter(self):
        self.assertIn("press Enter", sc.report([{"t": 1.0}], [], 12.0))

    def test_load_round_trips_samples_and_marks_and_skips_garbage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.jsonl"
            path.write_text(json.dumps({"t": 1.0}) + "\nnot json\n" + json.dumps({"mark": True, "t": 2.0}) + "\n")
            samples, marks = sc.load(path)
        self.assertEqual((samples, marks), ([{"t": 1.0}], [2.0]))
        self.assertIn("Mark 1", sc.report(samples, marks, 12.0))


if __name__ == "__main__":
    unittest.main()
