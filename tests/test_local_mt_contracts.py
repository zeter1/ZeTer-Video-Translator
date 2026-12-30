import unittest
from dataclasses import replace

from tools.local_mt_contracts import Segment, Candidate, assess_batch


class LocalMTContractsTests(unittest.TestCase):
    def setUp(self):
        self.a = Segment('a', 'Label %s', 0, 1000, ('%s',))
        self.b = Segment('b', '', 1000, 2000)
        self.x = Candidate('a', self.a.source, 0, 1000, 'Метка %s')
        self.y = Candidate('b', '', 1000, 2000, '')

    def codes(self, sources, outputs):
        return [f.code for f in assess_batch(sources, outputs)]

    def test_valid_batch_and_empty_segment(self):
        self.assertEqual(self.codes([self.a, self.b], [self.x, self.y]), [])

    def test_missing_reordered_duplicate_or_extra_ids_fail(self):
        for outputs in ([self.x], [self.y, self.x], [self.x, self.x],
                        [self.x, self.y, self.y]):
            with self.subTest(outputs=outputs):
                self.assertIn('BATCH_MAPPING', self.codes([self.a, self.b], outputs))
        self.assertIn('INVALID_SOURCE', self.codes([self.a, self.a], [self.x, self.x]))

    def test_source_and_timestamps_immutable(self):
        for bad in (replace(self.x, source='Changed'), replace(self.x, start_ms=1),
                    replace(self.x, end_ms=999)):
            self.assertIn('SOURCE_METADATA_CHANGED', self.codes([self.a], [bad]))

    def test_empty_and_manual_preservation(self):
        self.assertIn('EMPTY_MISMATCH', self.codes([self.a], [replace(self.x, text=' ')]))
        self.assertIn('EMPTY_MISMATCH', self.codes([self.b], [replace(self.y, text='лишнее')]))
        approved = replace(self.a, manual_text='Моя метка %s')
        self.assertIn('MANUAL_CHANGED', self.codes([approved], [self.x]))
        self.assertEqual(self.codes([approved], [replace(self.x, text=approved.manual_text)]), [])

    def test_explicit_literals_exact_case_and_multiplicity(self):
        source = Segment('z', 'Use BLUE, BLUE and %s', 0, 1000, ('BLUE', '%s'))
        for text in ('Используй СИНИЙ, BLUE и %s', 'BLUE BLUE BLUE %s', 'BLUE BLUE %S'):
            output = Candidate('z', source.source, 0, 1000, text)
            self.assertIn('PROTECTED_LITERAL_CHANGED', self.codes([source], [output]))
        self.assertEqual(self.codes([source], [Candidate('z', source.source, 0, 1000, 'BLUE BLUE %s')]), [])

    def test_invalid_source_metadata(self):
        for source in (replace(self.a, id=''), replace(self.a, end_ms=-1),
                       replace(self.a, start_ms=True), replace(self.a, protected=('absent',)),
                       replace(self.a, protected=('',))):
            self.assertIn('INVALID_SOURCE', self.codes([source], [self.x]))

    def test_findings_do_not_expose_text_or_claim_semantic_acceptance(self):
        findings = assess_batch([self.a], [replace(self.x, text='другой текст')])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, 'critical')
        self.assertEqual(findings[0].segment_id, 'a')
        self.assertNotIn(self.a.source, repr(findings))


if __name__ == '__main__':
    unittest.main()
