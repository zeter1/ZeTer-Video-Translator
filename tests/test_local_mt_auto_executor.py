import unittest
from dataclasses import replace

from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy
from tools.local_mt_contracts import Candidate, Segment
from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot, ProviderFailure

PAIR = ('en', 'ru')


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.local = InventoryEntry('local', 'local', frozenset({PAIR}), True, True, True, 1, 0)
        self.online = InventoryEntry('online', 'online', frozenset({PAIR}), False, False, True, 0, 0)
        self.policy = RoutePolicy(True, frozenset({'online'}), 10, 0)
        self.ranks = {'local': 1, 'online': 0}
        self.inventory = (self.local, self.online)
        self.epoch = 0
        self.clock = 0
        self.cancelled = False
        self.calls = []
        self.effects = {}
        self.budget = Budget(12, 100, 10)
        self.executor = AutoExecutor(PAIR, self.snapshot, {p: self.adapter(p) for p in self.ranks},
                                     self.budget, lambda: self.clock, lambda: self.cancelled)

    def snapshot(self):
        return Snapshot(self.inventory, self.policy, dict(self.ranks), self.epoch)

    def adapter(self, p):
        def call(s, deadline):
            self.calls.append((p, s.id))
            if p in self.effects:
                return self.effects[p](s)
            return Candidate(s.id, s.source, s.start_ms, s.end_ms, 'text X')
        return call

    def seg(self, i='1', **kw):
        return Segment(i, 'source X', 0, 100, ('X',), **kw)

    def test_one_job_switches_four_times_and_resume(self):
        self.inventory = (self.local, replace(self.online, ready=False))
        a = self.executor.run((self.seg('1'),))[0]
        self.inventory = (self.local, self.online)
        b = self.executor.run((self.seg('2'),))[0]
        self.inventory = (self.local, replace(self.online, ready=False))
        c = self.executor.run((self.seg('3'),))[0]
        self.inventory = (self.local, self.online)
        d = self.executor.run((self.seg('4'),))[0]
        self.assertEqual([x.provider for x in (a, b, c, d)], ['local', 'online', 'local', 'online'])
        self.assertEqual(self.executor.run(tuple(self.seg(str(i)) for i in range(1, 5))), (a, b, c, d))
        self.assertEqual(len(self.calls), 4)

    def test_strict_local(self):
        self.policy = replace(self.policy, allow_online=False)
        self.assertEqual(self.executor.run((self.seg(),))[0].provider, 'local')
        self.assertEqual(self.calls, [('local', '1')])

    def test_no_installed_or_allowed(self):
        self.inventory = (replace(self.local, installed=False), self.online)
        self.policy = replace(self.policy, allowed_online=frozenset())
        self.assertEqual(self.executor.run((self.seg(),))[0].status, 'BLOCKED')
        self.assertEqual(self.calls, [])

    def test_failure_fallback(self):
        for code in ('TIMEOUT', '429', '403', 'OOM', 'INVALID_OUTPUT'):
            with self.subTest(code=code):
                def fail(s):
                    raise ProviderFailure(code)
                self.effects['online'] = fail
                result = self.executor.run((self.seg(code),))[0]
                self.assertEqual((result.provider, result.status), ('local', 'STRUCTURAL_PASS'))
                self.assertIn(code, result.failures)
        self.assertEqual(len(self.calls), 10)

    def test_wrong_metadata_and_literal_fallback(self):
        for i, bad in enumerate((Candidate('other', 'source X', 0, 100, 'text X'),
                                 Candidate('1', 'source X', 0, 101, 'text X'),
                                 Candidate('2', 'source X', 0, 100, 'text'))):
            self.effects['online'] = lambda s: bad
            r = self.executor.run((self.seg(str(i)),))[0]
            self.assertEqual(r.provider, 'local')
            self.assertIn('INVALID_OUTPUT', r.failures)

    def test_revocation_during_call_discards_result(self):
        def revoke(s):
            self.policy = replace(self.policy, allow_online=False)
            self.epoch += 1
            return Candidate(s.id, s.source, 0, 100, 'text X')
        self.effects['online'] = revoke
        r = self.executor.run((self.seg(),))[0]
        self.assertEqual(r.provider, 'local')
        self.assertIn('CONSENT_CHANGED', r.failures)

    def test_cancel_during_call(self):
        def cancel(s):
            self.cancelled = True
            return Candidate(s.id, s.source, 0, 100, 'text X')
        self.effects['online'] = cancel
        r = self.executor.run((self.seg(),))[0]
        self.assertEqual(r.status, 'CANCELLED')
        self.assertIsNone(r.candidate)
        self.assertEqual(len(self.calls), 1)

    def test_deadline_and_request_budget(self):
        self.budget.max_calls = 1
        self.effects['online'] = lambda s: Candidate(s.id, s.source, 0, 100, '')
        self.assertEqual(self.executor.run((self.seg(),))[0].status, 'BLOCKED')
        self.assertEqual(len(self.calls), 1)
        self.clock = 11
        self.assertEqual(self.executor.run((self.seg('2'),))[0].status, 'BLOCKED')
        self.assertEqual(len(self.calls), 1)

    def test_online_char_budget_local_fallback(self):
        self.budget.max_online_chars = 1
        self.assertEqual(self.executor.run((self.seg(),))[0].provider, 'local')
        self.assertEqual(self.calls, [('local', '1')])

    def test_manual_literal_conflict_not_overwritten(self):
        r = self.executor.run((self.seg(manual_text='manual'),))[0]
        self.assertEqual(r.status, 'UNRESOLVED')
        self.assertEqual(r.candidate.text, 'manual')
        self.assertEqual(self.calls, [])

    def test_cached_online_not_relabelled_local(self):
        self.assertEqual(self.executor.run((self.seg(),))[0].provider, 'online')
        self.policy = replace(self.policy, allow_online=False)
        r = self.executor.run((self.seg(),))[0]
        self.assertEqual(r.status, 'UNRESOLVED')
        self.assertEqual(r.provider, 'online')
        self.assertEqual(len(self.calls), 1)

    def test_duplicate_invalid_input_before_calls(self):
        with self.assertRaises(ValueError):
            self.executor.run((self.seg(), self.seg()))
        with self.assertRaises(ValueError):
            self.executor.run((replace(self.seg(), end_ms=-1),))
        self.assertEqual(self.calls, [])

    def test_same_id_changed_source_rejected(self):
        self.executor.run((self.seg(),))
        with self.assertRaises(ValueError):
            self.executor.run((replace(self.seg(), source='another X'),))
        self.assertEqual(len(self.calls), 1)

    def test_manual_edit_after_result_not_retranslated(self):
        self.executor.run((self.seg(),))
        r = self.executor.run((self.seg(manual_text='manual X'),))[0]
        self.assertEqual((r.provider, r.candidate.text), ('manual', 'manual X'))
        self.assertEqual(len(self.calls), 1)

    def test_empty_segment_no_provider(self):
        r = self.executor.run((Segment('empty', '', 0, 1),))[0]
        self.assertEqual(r.candidate.text, '')
        self.assertEqual(self.calls, [])

    def test_one_batch_switches_on_live_inventory(self):
        self.inventory = (self.local, replace(self.online, ready=False))
        def change(s, ready):
            self.inventory = (self.local, replace(self.online, ready=ready))
            return Candidate(s.id, s.source, 0, 100, 'text X')
        self.effects['local'] = lambda s: change(s, True)
        self.effects['online'] = lambda s: change(s, False)
        results = self.executor.run(tuple(self.seg(str(i)) for i in range(4)))
        self.assertEqual([r.provider for r in results], ['local', 'online', 'local', 'online'])
        self.assertEqual(len(self.calls), 4)
