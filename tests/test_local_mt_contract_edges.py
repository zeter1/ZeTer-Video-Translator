"""Synthetic structural dev controls; no model or semantic assessment."""
import unittest
from dataclasses import replace

from tools.local_mt_contracts import Segment, Candidate, assess_batch


class LocalMTContractEdgeTests(unittest.TestCase):
    def test_bad_batch_types_fail_closed(self):
        for bad in (None, 42, '', b'', {}):
            with self.subTest(bad=bad):
                self.assertEqual(assess_batch(bad, ())[0].code, 'INVALID_SOURCE')
                self.assertEqual(assess_batch((), bad)[0].code, 'BATCH_MAPPING')

    def test_unicode_combining_mark_is_not_a_boundary(self):
        s = Segment('a', 'Use BLUE', 0, 1000, ('BLUE',))
        c = Candidate('a', s.source, 0, 1000, 'BLUE\u0301')
        self.assertEqual([f.code for f in assess_batch([s], [c])],
                         ['PROTECTED_LITERAL_CHANGED'])
        for text in ('BLUE!', '«BLUE»', 'BLUE — готово'):
            self.assertEqual(assess_batch([s], [replace(c, text=text)]), ())

    def test_manual_literal_conflict_is_review_not_rewrite(self):
        s = Segment('a', 'Use BLUE', 0, 1000, ('BLUE',), 'СИНИЙ')
        c = Candidate('a', s.source, 0, 1000, s.manual_text)
        findings = assess_batch([s], [c])
        self.assertEqual([(f.code, f.severity) for f in findings],
                         [('MANUAL_LITERAL_CONFLICT', 'warning')])
        findings = assess_batch([s], [replace(c, text='BLUE')])
        self.assertIn('MANUAL_CHANGED', [f.code for f in findings])

    def test_generator_and_adjacent_placeholders(self):
        s = Segment('a', '%s%s', 0, 0, ('%s',))
        c = Candidate('a', s.source, 0, 0, '%s%s')
        self.assertEqual(assess_batch(iter([s]), iter([c])), ())
        self.assertEqual([f.code for f in assess_batch([s], [replace(c, text='%s')])],
                         ['PROTECTED_LITERAL_CHANGED'])

    def test_duplicate_protection_is_idempotent(self):
        s = Segment('a', 'X', 0, 1000, ('X', 'X'))
        c = Candidate('a', s.source, 0, 1000, 'Y')
        self.assertEqual([f.code for f in assess_batch([s], [c])],
                         ['PROTECTED_LITERAL_CHANGED'])

    def test_overlap_policy_does_not_guess_protection(self):
        s = Segment('a', 'C++', 0, 1000, ('C++', 'C'))
        c = Candidate('a', s.source, 0, 1000, 'C++')
        self.assertEqual(assess_batch([s], [c]), ())
        self.assertEqual([f.code for f in assess_batch([s], [replace(c, text='C')])],
                         ['PROTECTED_LITERAL_CHANGED'])

    def test_nonstring_candidate_fields(self):
        s = Segment('a', 'Text', 0, 1000)
        c = Candidate('a', s.source, 0, 1000, 'Текст')
        self.assertEqual(assess_batch([s], [replace(c, id=1)])[0].code, 'BATCH_MAPPING')
        self.assertEqual(assess_batch([s], [replace(c, source=None)])[0].code, 'SOURCE_METADATA_CHANGED')
        self.assertEqual(assess_batch([s], [replace(c, text=None)])[0].code, 'INVALID_OUTPUT')

    def test_valid_semantic_variation_not_blocked(self):
        s = Segment('a', 'The meeting starts at 5.', 0, 1000)
        c = Candidate('a', s.source, 0, 1000, 'Встреча начинается в пять.')
        self.assertEqual(assess_batch([s], [c]), ())
        # Structural acceptance deliberately cannot certify the meaning.
        self.assertEqual(assess_batch([s], [replace(c, text='Встреча отменена.')]), ())
