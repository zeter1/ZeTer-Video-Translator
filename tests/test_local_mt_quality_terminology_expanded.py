"""Expanded synthetic dev experiment contracts; no native inference."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from tools.local_mt_quality.terminology_dev import (
    corpus, expanded_corpus, evaluate_terms, scoped_terms, native_prompt,
)


class ExpandedTerminologyContracts(unittest.TestCase):
    def test_original_frozen(self):
        raw = json.dumps(corpus(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "d76b92de4cc8301f6093d693114ab8cedbc726f7525196c516617d0b5b43426f")

    def test_expanded_corpus_is_distinct_and_frozen_on_disk(self):
        rows = expanded_corpus()
        self.assertEqual(len(rows), 72)
        self.assertEqual(len({r["id"] for r in rows}), 72)
        self.assertEqual(len({r["scene"] for r in rows}), 12)
        self.assertFalse({r["id"] for r in corpus()} & {r["id"] for r in rows})
        self.assertTrue(all(r["split"] == "dev" for r in rows))
        self.assertTrue(all(r["source"].strip() or not r["reference"].strip() for r in rows))
        self.assertEqual(rows, expanded_corpus())
        first = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        second = hashlib.sha256(json.dumps(expanded_corpus(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(first, second)

    def test_positive_and_negative_controls(self):
        counts = {}
        for row in expanded_corpus():
            label = row["hint_expectation"]
            counts[label] = counts.get(label, 0) + 1
            terms = scoped_terms(row["source"], row["domain"])
            if label in ("intended", "ambiguous"):
                self.assertTrue(terms, row["id"])
            elif label in ("no_match", "morphology"):
                self.assertFalse(terms, row["id"])
            else:
                self.fail(label)
        self.assertTrue(all(counts.get(k, 0) >= 5 for k in
                            ("intended", "ambiguous", "morphology", "no_match")))

    def test_review_metadata_never_passed_to_inference(self):
        cases = expanded_corpus()
        calls = []
        def translate(source, terms):
            calls.append((source, terms))
            return source
        with tempfile.TemporaryDirectory() as tmp:
            report = {"rows": [], "quality_acceptance": "NOT_EVALUATED"}
            evaluate_terms(cases, translate, report, Path(tmp) / "report.json")
            self.assertEqual(len(calls), 216)
            for i, row in enumerate(report["rows"]):
                expected = [(cases[i]["source"], scoped_terms(cases[i]["source"], cases[i]["domain"])
                             if variant == "terms" else None) for variant in row["order"]]
                self.assertEqual(calls[i*3:i*3+3], expected)
                self.assertEqual(row["hint_expectation"], cases[i]["hint_expectation"])
                for source, terms in expected:
                    self.assertTrue(native_prompt(source, terms).endswith(source))
            self.assertEqual(report["status"], "OUTPUTS_READY_FOR_REVIEW")
            self.assertEqual(report["quality_acceptance"], "NOT_EVALUATED")
            self.assertEqual(report["control_mismatches"], 0)

    def test_holdout_is_rejected_before_any_call(self):
        rows = expanded_corpus()
        with self.assertRaises(ValueError):
            evaluate_terms([*rows, dict(rows[0], id="holdout", split="holdout")],
                           lambda *_: self.fail("unexpected inference"), {}, Path("unused"))


if __name__ == "__main__":
    unittest.main()
