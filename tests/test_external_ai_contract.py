import json
import unittest
from dataclasses import replace

from videotranslator.translation.external_contract import (
    Batch, ContractError, Manifest, Segment, export_task, parse_result,
)


class ExternalContractTests(unittest.TestCase):
    def setUp(self):
        self.manifest = Manifest(
            job_id="job-01", transcript_revision="r1", source_language="en",
            target_language="ru", source_fingerprint="local-secret-fingerprint",
            segments=(Segment("s1", 0, 1000, "Open settings."),
                      Segment("s2", 1500, 3000, "Save the changes."),
                      Segment("s3", 4000, 5000, "Done.")),
            batches=(Batch("p01", ("s1", "s2"), ("s3",)),
                     Batch("p02", ("s3",), ("s2",))),
        )
        self.result = {
            "schema_version": 1, "job_id": "job-01",
            "transcript_revision": "r1", "batch_id": "p01",
            "target_language": "ru", "segments": [
                {"id": "s1", "translation": "\u041e\u0442\u043a\u0440\u043e\u0439\u0442\u0435."},
                {"id": "s2", "translation": "\u0421\u043e\u0445\u0440\u0430\u043d\u0438\u0442\u0435."},
            ],
        }

    def parse(self, **changes):
        return parse_result(json.dumps(dict(self.result, **changes)).encode(), self.manifest)

    def test_roundtrip(self):
        task = export_task(self.manifest, "p01")
        self.assertIn("Open settings.", task)
        self.assertIn("context_only", task)
        self.assertNotIn("local-secret-fingerprint", task)
        parsed = self.parse()
        self.assertTrue(parsed.complete)
        self.assertEqual(parsed.translations, (("s1", self.result["segments"][0]["translation"]),
                                              ("s2", self.result["segments"][1]["translation"])))

    def test_partial(self):
        parsed = self.parse(segments=self.result["segments"][:1])
        self.assertFalse(parsed.complete)
        self.assertEqual(parsed.missing_ids, ("s2",))

    def test_reject_wrong_identity(self):
        for key, value in (("job_id", "foreign"), ("transcript_revision", "r0"),
                           ("batch_id", "foreign"), ("target_language", "fr"),
                           ("schema_version", True), ("schema_version", 2)):
            with self.subTest(key=key):
                with self.assertRaises(ContractError):
                    self.parse(**{key: value})

    def test_reject_unknown_fields(self):
        with self.assertRaises(ContractError):
            self.parse(path="C:/other.mp4")

    def test_reject_bad_segments(self):
        valid = self.result["segments"][0]
        for rows in ([valid, valid], [{"id": "s3", "translation": "context"}],
                     [{"id": "s1", "translation": "  "}],
                     [{"id": "s1", "translation": 42}],
                     [{"id": "s1", "translation": "x", "start_ms": 0}],
                     [{"id": "s1", "translation": "\ud800"}]):
            with self.subTest(rows=repr(rows)):
                with self.assertRaises(ContractError):
                    self.parse(segments=rows)

    def test_reject_duplicate_keys(self):
        raw = json.dumps(self.result).replace('"schema_version": 1', '"schema_version": 1, "schema_version": 1')
        with self.assertRaises(ContractError):
            parse_result(raw.encode(), self.manifest)

    def test_reject_non_json_and_limits(self):
        for raw in (b"not JSON", b"\xff", b"[" * 100 + b"]" * 100, b" " * 2_000_001, b"NaN"):
            with self.subTest(size=len(raw)):
                with self.assertRaises(ContractError):
                    parse_result(raw, self.manifest)

    def test_unicode_rtl_and_inert_text(self):
        raw = "\u0645\u0631\u062d\u0628\u0627 <script> C:/file"
        parsed = self.parse(segments=[{"id": "s1", "translation": raw}])
        self.assertEqual(parsed.translations, (("s1", raw),))

    def test_invalid_manifest(self):
        with self.assertRaises(ContractError):
            export_task(replace(self.manifest, batches=(Batch("p1", ("s1",), ()),)), "p1")

    def test_result_order_canonical(self):
        parsed = self.parse(segments=list(reversed(self.result["segments"])))
        self.assertEqual(tuple(k for k, _ in parsed.translations), ("s1", "s2"))


if __name__ == "__main__":
    unittest.main()
