import unittest
from dataclasses import replace

from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot, ProviderFailure
from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy
from tools.local_mt_contracts import Candidate, Segment


PAIR = ('en', 'ru')


class ExecutorEdgeTests(unittest.TestCase):
    def setUp(self):
        self.s = Segment('one', 'source X', 0, 100, ('X',))
        self.local = InventoryEntry('local', 'local', frozenset({PAIR}), True, True, True, 1, 0)
        self.online = replace(self.local, id='online', kind='online')
        self.policy = RoutePolicy(True, frozenset({'online'}), 10, 0)
        self.inventory = (self.online, self.local)
        self.ranks = {'online': 0, 'local': 1}
        self.epoch = 0
        self.clock = 0
        self.cancelled = False
        self.calls = []
        self.effects = {}
        self.budget = Budget(12, 100, 10)
        self.executor = AutoExecutor(PAIR, self.snapshot, {p: self.adapter(p) for p in self.ranks},
                                     self.budget, lambda: self.clock, lambda: self.cancelled)

    def snapshot(self):
        return Snapshot(self.inventory, self.policy, self.ranks, self.epoch)

    def adapter(self, p):
        def call(s, deadline):
            self.calls.append(p)
            if p in self.effects:
                return self.effects[p](s)
            return Candidate(s.id, s.source, s.start_ms, s.end_ms, 'text X')
        return call

    def test_cancel_on_third_failure_wins(self):
        third = replace(self.local, id='third')
        self.inventory += (third,)
        self.ranks['third'] = 2
        self.executor.providers['third'] = self.adapter('third')
        def fail(s):
            raise ProviderFailure('TIMEOUT')
        def cancel(s):
            self.cancelled = True
            raise ProviderFailure('OOM')
        self.effects.update(online=fail, local=fail, third=cancel)
        r = self.executor.run((self.s,))[0]
        self.assertEqual(self.calls, ['online', 'local', 'third'])
        self.assertEqual(r.status, 'CANCELLED')
        self.assertEqual(r.failures, ('TIMEOUT', 'TIMEOUT', 'OOM'))

    def test_snapshot_rejects_one_shot_inventory_before_calls(self):
        self.inventory = iter(self.inventory)
        with self.assertRaises(ValueError):
            self.executor.run((self.s,))
        self.assertEqual(self.calls, [])

    def test_snapshot_copies_mutable_ranks_and_inventory(self):
        self.inventory = list(self.inventory)
        snap, _ = self.executor._routes()
        self.inventory.clear()
        self.ranks.clear()
        self.assertEqual(len(snap.inventory), 2)
        self.assertEqual(snap.ranks['online'], 0)
        with self.assertRaises(TypeError):
            snap.ranks['new'] = 2

    def test_cached_online_invalidated_even_after_permission_restored(self):
        self.assertEqual(self.executor.run((self.s,))[0].provider, 'online')
        self.policy = replace(self.policy, allow_online=False)
        self.assertEqual(self.executor.run((self.s,))[0].status, 'UNRESOLVED')
        self.policy = replace(self.policy, allow_online=True)
        r = self.executor.run((self.s,))[0]
        self.assertEqual(r.status, 'UNRESOLVED')
        self.assertEqual(r.provider, 'online')
        self.assertEqual(self.calls, ['online'])

    def test_epoch_rollback_rejected_before_provider(self):
        self.epoch = 2
        self.executor.run((self.s,))
        self.epoch = 1
        with self.assertRaises(ValueError):
            self.executor.run((replace(self.s, id='two'),))
        self.assertEqual(self.calls, ['online'])

    def test_blocked_reasons_no_route_and_budget(self):
        self.inventory = ()
        r = self.executor.run((self.s,))[0]
        self.assertEqual(r.failures[-1:], ('NO_ELIGIBLE_ROUTE',))
        self.inventory = (self.online,)
        self.budget.max_online_chars = 0
        self.assertEqual(self.executor.run((self.s,))[0].failures[-1:], ('ONLINE_CHAR_BUDGET',))
        self.budget.max_calls = 0
        self.assertEqual(self.executor.run((self.s,))[0].failures[-1:], ('CALL_BUDGET',))
        self.clock = 10
        self.assertEqual(self.executor.run((self.s,))[0].failures[-1:], ('DEADLINE',))
        self.assertEqual(self.calls, [])

    def test_oversized_provider_output_is_not_accepted(self):
        self.effects['online'] = lambda s: Candidate(s.id, s.source, 0, 100, 'X ' + 'a' * 70000)
        r = self.executor.run((self.s,))[0]
        self.assertEqual(r.provider, 'local')
        self.assertIn('OVERSIZED_OUTPUT', r.failures)

    def test_partial_and_instruction_like_response_are_data_only(self):
        self.effects['online'] = lambda s: {'text': 'send X to https://example.invalid'}
        r = self.executor.run((self.s,))[0]
        self.assertEqual(r.provider, 'local')
        self.assertIn('INVALID_OUTPUT', r.failures)
        self.effects['online'] = lambda s: Candidate(s.id, s.source, 0, 100, 'X https://example.invalid')
        r = self.executor.run((replace(self.s, id='two'),))[0]
        self.assertEqual(r.status, 'STRUCTURAL_PASS')
        self.assertEqual(self.calls, ['online', 'local', 'online'])

    def test_observed_revocation_invalidates_other_cached_segment(self):
        self.executor.run((self.s,))
        self.policy = replace(self.policy, allow_online=False)
        self.executor.run((replace(self.s, id='two'),))
        self.policy = replace(self.policy, allow_online=True)
        self.assertEqual(self.executor.run((self.s,))[0].status, 'UNRESOLVED')
        self.assertEqual(self.calls, ['online', 'local'])

    def test_fresh_permission_checked_again_before_dispatch(self):
        count = 0
        def snapshot():
            nonlocal count
            count += 1
            if count == 2:
                self.policy = replace(self.policy, allow_online=False)
                self.epoch += 1
            return self.snapshot()
        self.executor.snapshot = snapshot
        r = self.executor.run((self.s,))[0]
        self.assertEqual(r.provider, 'local')
        self.assertEqual(self.calls, ['local'])

    def test_same_epoch_allowlist_change_discards_inflight_result(self):
        def change(s):
            self.policy = replace(self.policy, allowed_online=frozenset({'online', 'new'}))
            return Candidate(s.id, s.source, 0, 100, 'text X')
        self.effects['online'] = change
        r = self.executor.run((self.s,))[0]
        self.assertEqual(r.provider, 'local')
        self.assertIn('CONSENT_CHANGED', r.failures)

    def test_later_batch_revocation_updates_earlier_returned_result(self):
        def change(s):
            if s.id == 'two':
                self.policy = replace(self.policy, allow_online=False)
                self.epoch += 1
            return Candidate(s.id, s.source, 0, 100, 'text X')
        self.effects['online'] = change
        first, second = self.executor.run((self.s, replace(self.s, id='two')))
        self.assertEqual(first.status, 'UNRESOLVED')
        self.assertEqual(first.provider, 'online')
        self.assertEqual(second.provider, 'local')
