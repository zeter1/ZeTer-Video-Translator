import json
from pathlib import Path
import tempfile
import unittest

from tools.local_mt_quality.terminology_dev import (
    corpus, evaluate_terms, findings, native_prompt, scoped_terms,
)


class TerminologyDevContracts(unittest.TestCase):
    def test_domain_and_word_boundary(self):
        self.assertEqual(scoped_terms("CURRENT", "electrical"), (("current", "электрический ток"),))
        self.assertEqual(scoped_terms("current", "water"), (("current", "течение"),))
        self.assertFalse(scoped_terms("current", "unknown"))
        self.assertFalse(scoped_terms("grounded", "electrical"))
        self.assertFalse(scoped_terms("branch", "literal"))
        self.assertFalse(scoped_terms("ground", "water"))

    def test_prompt_only_matching_terms(self):
        source = "The current is stronger."
        self.assertIn("current translates to течение", native_prompt(source, scoped_terms(source, "water")))
        self.assertNotIn("электрический ток", native_prompt(source, scoped_terms(source, "water")))
        self.assertEqual(native_prompt(source, ()), native_prompt(source, None))
        self.assertTrue(native_prompt(source, scoped_terms(source, "water")).endswith(source))

    def test_diagnostic_signals_not_quality_verdict(self):
        self.assertEqual(findings("5 A\n%s", "5 А\n%s"), [])
        self.assertEqual(findings("1.5 A", "1,5 А"), [])
        self.assertEqual(findings("5 A\n%s", "7 А"), [
            "NUMERIC_LITERAL_MISMATCH", "PLACEHOLDER_MISMATCH", "LINE_COUNT_MISMATCH"])
        self.assertEqual(findings("x", ""), ["EMPTY_MISMATCH", "LINE_COUNT_MISMATCH"])

    def test_triplets_isolate_sources_and_track_repeat(self):
        rows = corpus()
        calls = []
        def translate(source, terms):
            calls.append((source, terms))
            return "Проверка" if source else ""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            report = {"rows": [], "quality_acceptance": "NOT_EVALUATED"}
            evaluate_terms(rows, translate, report, out)
            self.assertEqual(len(calls), 3 * len(rows))
            for i, row in enumerate(report["rows"]):
                self.assertEqual(row["id"], rows[i]["id"])
                self.assertEqual(set(row["variants"]), {"plain", "terms", "repeat"})
                expected = [(row["source"], scoped_terms(row["source"], row["domain"])
                             if v == "terms" else None) for v in row["order"]]
                self.assertEqual(calls[i*3:i*3+3], expected)
                self.assertTrue(row["control_equal"])
            self.assertEqual(report["control_mismatches"], 0)
            self.assertEqual(report["status"], "OUTPUTS_READY_FOR_REVIEW")
            self.assertEqual(report["quality_acceptance"], "NOT_EVALUATED")
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), report)

    def test_repeat_mismatch_and_error_are_not_hidden(self):
        rows = corpus()[:2]
        count = 0
        def translate(source, terms):
            nonlocal count
            count += 1
            if count == 5:
                raise RuntimeError("synthetic failure")
            return str(count)
        with tempfile.TemporaryDirectory() as tmp:
            report = {"rows": []}
            evaluate_terms(rows, translate, report, Path(tmp) / "out.json")
            self.assertFalse(report["rows"][0]["control_equal"])
            self.assertIsNone(report["rows"][1]["control_equal"])
            self.assertEqual(report["control_mismatches"], 1)
            self.assertEqual(report["status"], "INFERENCE_ERRORS")

    def test_holdout_and_duplicate_rejected(self):
        rows = corpus()
        for bad in ([dict(rows[0], split="holdout")], [rows[0], rows[0]]):
            with self.assertRaises(ValueError):
                evaluate_terms(bad, lambda *_: self.fail("inference forbidden"), {}, Path("unused"))


if __name__ == "__main__":
    unittest.main()
