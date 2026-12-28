import json
import tempfile
import unittest
from pathlib import Path
from tools.local_mt_quality.evaluate import CORPUS, validate_corpus, hints, evaluate


class QualityRunnerTest(unittest.TestCase):
    def test_frozen_corpus_and_unique_ids(self):
        cases = validate_corpus(json.loads(CORPUS.read_bytes()))
        self.assertEqual(len(cases), 26)
        self.assertEqual(sum(c["split"] == "holdout" for c in cases), 14)

    def test_duplicate_rejected(self):
        data = json.loads(CORPUS.read_bytes())
        data["cases"].append(data["cases"][0])
        with self.assertRaises(ValueError):
            validate_corpus(data)

    def test_hints_not_acceptance(self):
        case = {"source": "Do not move 42.", "must_preserve": ["42", "не"]}
        result = hints(case, "Двигайтесь.")
        self.assertEqual(result["missing_literal_hints"], ["42", "не"])

    def test_raw_results_and_error_preserved(self):
        cases = validate_corpus(json.loads(CORPUS.read_bytes()))[:2]
        seen = []
        def translate(src):
            seen.append(src)
            if len(seen) == 2:
                raise RuntimeError("synthetic failure")
            return "Проверка."
        report = {"rows": [], "quality_acceptance": "NOT_EVALUATED"}
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "report.json"
            evaluate(cases, translate, report, out)
            self.assertEqual(report["status"], "INFERENCE_ERRORS")
            self.assertEqual(seen, [c["source"] for c in cases])
            self.assertEqual(report["rows"][0]["output"], "Проверка.")
            self.assertIn("synthetic failure", report["rows"][1]["error"])
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["rows"], report["rows"])
            self.assertEqual(report["quality_acceptance"], "NOT_EVALUATED")


if __name__ == "__main__":
    unittest.main()
