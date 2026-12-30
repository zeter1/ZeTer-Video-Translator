import json
import tempfile
import unittest
from pathlib import Path
from tools.local_mt_quality.context_dev import corpus, background_for, evaluate_context, topic_for


class ContextDevContracts(unittest.TestCase):
    def test_isolated_source_only_neighbors(self):
        rows = corpus()
        for i, row in enumerate(rows):
            expected = [r["source"] for j, r in enumerate(rows)
                        if j != i and abs(i-j) <= 2 and r["scene"] == row["scene"] and r["source"]]
            self.assertEqual(json.loads(background_for(rows, i)), expected)
        self.assertEqual(len({row["id"] for row in rows}), len(rows))
        self.assertTrue(all(row["split"] == "dev" for row in rows))

    def test_paired_raw_results_and_error_preservation(self):
        rows = corpus()
        seen = []
        def translate(src, background):
            seen.append((src, background))
            if src.startswith("Ignore") and background is not None:
                raise RuntimeError("synthetic error")
            return "Проверка" if src else ""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            report = {"rows": [], "quality_acceptance": "NOT_EVALUATED"}
            evaluate_context(rows, translate, report, out)
            self.assertEqual(len(seen), 2 * len(rows))
            self.assertEqual([r["id"] for r in report["rows"]], [r["id"] for r in rows])
            self.assertEqual(report["status"], "INFERENCE_ERRORS")
            self.assertEqual(report["quality_acceptance"], "NOT_EVALUATED")
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), report)
            for row in report["rows"]:
                self.assertEqual(set(row["variants"]), {"plain", "context"})
                if not row["source"]:
                    self.assertTrue(all(v["output"] == "" for v in row["variants"].values()))

    def test_theme_only_has_no_neighbor_or_reference_text(self):
        rows = corpus()
        calls = []
        def translate(src, background):
            calls.append((src, background))
            return "Проверка" if src else ""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            report = {"rows": [], "quality_acceptance": "NOT_EVALUATED"}
            evaluate_context(rows, translate, report, out, theme_only=True)
            self.assertEqual(len(calls), 2 * len(rows))
            for i, row in enumerate(rows):
                topic = topic_for(rows, i)
                expected = [(row["source"], None), (row["source"], topic)]
                self.assertEqual(calls[i*2:i*2+2], expected if i % 2 == 0 else expected[::-1])
                self.assertEqual(set(report["rows"][i]["variants"]), {"plain", "theme"})
                if row["scene"] == "literal":
                    self.assertIsNone(topic)
                if topic:
                    for case in rows:
                        if case["source"]:
                            self.assertNotIn(case["source"], topic)
                        if case["reference"]:
                            self.assertNotIn(case["reference"], topic)
            self.assertEqual(report["status"], "OUTPUTS_READY_FOR_REVIEW")
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), report)

    def test_holdout_rejected_before_inference(self):
        rows = corpus()
        rows[0]["split"] = "holdout"
        with self.assertRaises(ValueError):
            evaluate_context(rows, lambda *_: self.fail("inference forbidden"), {}, Path("unused"))


if __name__ == "__main__":
    unittest.main()
