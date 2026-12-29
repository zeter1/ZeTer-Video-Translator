"""Source-grounded comparison and durable draft admission tests."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from tools.local_mt_contracts import Candidate, Segment
from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot
from tools.local_mt_attempt_ledger import AttemptLedger, ReservationDenied
from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy

PAIR = ('en', 'ru')
SOURCE = Segment('s', 'Do not delete 12 files from BLUE.', 0, 100, ('BLUE',))
BAD = '\u0423\u0434\u0430\u043b\u0438\u0442\u0435 21 \u0444\u0430\u0439\u043b \u0438\u0437 BLUE.'
GOOD = '\u041d\u0435 \u0443\u0434\u0430\u043b\u044f\u0439\u0442\u0435 12 \u0444\u0430\u0439\u043b\u043e\u0432 \u0438\u0437 BLUE.'

def candidate(text):
    return Candidate(SOURCE.id, SOURCE.source, SOURCE.start_ms, SOURCE.end_ms, text)


class CompareTests(unittest.TestCase):
    def compare(self, draft, alternate, row=SOURCE):
        from tools.local_mt_candidate_comparison import compare_candidates
        return compare_candidates(row, draft, alternate, PAIR)

    def test_fluent_wrong_number_and_negation_cannot_replace_draft(self):
        outcome = self.compare(candidate(GOOD), candidate(BAD))
        self.assertEqual(outcome.decision, 'KEEP_DRAFT')
        self.assertIn('numeric_token_changed', outcome.alternate.factual)
        self.assertIn('negation_missing', outcome.alternate.factual)
        self.assertFalse(outcome.semantic_verified)

    def test_clean_alternate_does_not_certify_invalid_draft(self):
        outcome = self.compare(candidate(BAD), candidate(GOOD))
        self.assertEqual(outcome.decision, 'UNRESOLVED')
        self.assertFalse(outcome.alternate.blocked)
        self.assertFalse(outcome.semantic_verified)

    def test_equal_or_different_clean_text_does_not_prove_superiority(self):
        for text in (GOOD, GOOD.replace('\u0444\u0430\u0439\u043b\u043e\u0432', '\u0434\u043e\u043a\u0443\u043c\u0435\u043d\u0442\u043e\u0432')):
            with self.subTest(text=text):
                outcome = self.compare(candidate(GOOD), candidate(text))
                self.assertEqual(outcome.decision, 'KEEP_DRAFT')
                self.assertFalse(outcome.semantic_verified)

    def test_metadata_and_literal_changes_are_rejected(self):
        for alternate in (replace(candidate(GOOD), id='other'),
                          replace(candidate(GOOD), end_ms=101),
                          candidate(GOOD.replace('BLUE', 'GREEN'))):
            with self.subTest(alternate=alternate):
                outcome = self.compare(candidate(GOOD), alternate)
                self.assertTrue(outcome.alternate.blocked)
                self.assertEqual(outcome.decision, 'KEEP_DRAFT')

    def test_manual_text_is_never_replaced(self):
        outcome = self.compare(candidate(BAD), candidate(GOOD),
                               replace(SOURCE, manual_text=BAD))
        self.assertEqual(outcome.decision, 'PROTECTED_MANUAL')
        self.assertFalse(outcome.semantic_verified)

    def test_analysis_limit_fails_closed(self):
        outcome = self.compare(candidate(GOOD), candidate('x' * 9000 + ' BLUE'))
        self.assertTrue(outcome.alternate.blocked)
        self.assertIn('ANALYSIS_LIMIT', outcome.alternate.structural)


class Adapter:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def initiate(self, row, deadline):
        self.calls += 1
        return row

    def wait(self, row, deadline):
        return Candidate(row.id, row.source, row.start_ms, row.end_ms, self.text)


class DurableQualityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ledger.sqlite'
        self.entry = InventoryEntry('local', 'local', frozenset({PAIR}), True, True, True, 1, 0)
        self.policy = RoutePolicy(False, frozenset(), 10, 0)

    def open(self, text):
        ledger = AttemptLedger(self.path, job='quality', pair=PAIR, policy_version='test',
                               max_calls=5, max_online_chars=0, expires_at=4102444800,
                               models={'local': ('local', 'r', 'a'*64)})
        adapter = Adapter(text)
        executor = AutoExecutor(PAIR, lambda: Snapshot((self.entry,), self.policy, {'local': 0}, 0),
                                {'local': adapter}, Budget(5, 0, 10), lambda: 0,
                                lambda: False, explicit_consent=True, attempt_ledger=ledger)
        self.addCleanup(executor.close)
        return executor, ledger, adapter

    def test_fact_warning_keeps_draft_but_blocks_acceptance_and_replay(self):
        executor, ledger, adapter = self.open(BAD)
        result = executor.run((SOURCE,))[0]
        self.assertEqual(result.status, 'UNRESOLVED')
        self.assertIn('QUALITY_numeric_token_changed', result.failures)
        self.assertIn('QUALITY_negation_missing', result.failures)
        with self.assertRaises(ValueError):
            executor.accept(SOURCE.id, result)
        self.assertEqual(ledger.read_checkpoint(SOURCE).text, BAD)
        self.assertEqual(ledger.counts(), (1, 0))
        executor.close()
        reopened, ledger, fresh = self.open(GOOD)
        restored = reopened.run((SOURCE,))[0]
        self.assertEqual(restored, result)
        self.assertEqual(fresh.calls, 0)
        with self.assertRaisesRegex(ReservationDenied, 'RESULT_CHECKPOINT'):
            ledger.reserve(SOURCE, 'local', 'local', 0, 'new')

    def test_clean_draft_is_structural_only_and_manual_edit_wins(self):
        executor, ledger, adapter = self.open(GOOD)
        result = executor.run((SOURCE,))[0]
        self.assertEqual(result.status, 'STRUCTURAL_PASS')
        self.assertEqual(adapter.calls, 1)
        manual = executor.manual_edit(replace(SOURCE, manual_text=BAD))
        self.assertEqual(manual.status, 'MANUAL')
        self.assertEqual(ledger.read_checkpoint(SOURCE).text, BAD)
        with self.assertRaises(ValueError):
            executor.accept(SOURCE.id, result)

    def test_preexisting_draft_with_fact_warning_is_not_accepted_on_restore(self):
        first, ledger, _ = self.open(GOOD)
        first.close()
        ledger.bind(SOURCE)
        receipt = ledger.reserve(SOURCE, 'local', 'local', 0, 'old')
        ledger.save_checkpoint(SOURCE, 'DRAFT', BAD, receipt, ())
        executor, ledger, adapter = self.open(GOOD)
        result = executor.run((SOURCE,))[0]
        self.assertEqual(result.status, 'UNRESOLVED')
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(ledger.read_checkpoint(SOURCE).failures, ())
        with self.assertRaises(ValueError):
            executor.accept(SOURCE.id, result)
