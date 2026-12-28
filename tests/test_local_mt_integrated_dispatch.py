import threading
import unittest
from dataclasses import replace

from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot
from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy
from tools.local_mt_contracts import Candidate, Segment

PAIR = ('en', 'ru')


class FakeAdapter:
    def __init__(self, provider, block=False):
        self.provider = provider
        self.block = block
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def initiate(self, row, deadline):
        self.calls.append(row.id)
        self.started.set()
        return row

    def wait(self, row, deadline):
        if self.block and not self.release.wait(3):
            raise AssertionError('test did not release wait')
        return Candidate(row.id, row.source, row.start_ms, row.end_ms, self.provider + ' X')


class IntegratedDispatchTests(unittest.TestCase):
    def setUp(self):
        self.s = Segment('s', 'source X', 0, 100, ('X',))
        self.local = InventoryEntry('local', 'local', frozenset({PAIR}), True, True, True, 1, 0)
        self.online = replace(self.local, id='online', kind='online')
        self.policy = RoutePolicy(True, frozenset({'online'}), 10, 0)
        self.adapters = {'local': FakeAdapter('local'), 'online': FakeAdapter('online', True)}
        self.executor = AutoExecutor(PAIR, self.snapshot, self.adapters, Budget(5, 100, 10),
                                     lambda: 0, lambda: False, explicit_consent=True)

    def snapshot(self):
        return Snapshot((self.local, self.online), self.policy, {'online': 0, 'local': 1}, 0)

    def run_in_thread(self):
        result, errors = [], []
        def work():
            try:
                result.extend(self.executor.run((self.s,)))
            except BaseException as exc:
                errors.append(exc)
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        self.addCleanup(self.adapters['online'].release.set)
        self.assertTrue(self.adapters['online'].started.wait(2))
        def finish():
            self.adapters['online'].release.set()
            worker.join(3)
            self.assertFalse(worker.is_alive())
            if errors:
                raise errors[0]
            return result[0]
        return finish

    def test_default_deny_stale_snapshot_cannot_grant(self):
        result = self.executor.run((self.s,))[0]
        self.assertEqual(result.provider, 'local')
        self.assertEqual(self.adapters['online'].calls, [])

    def test_revoke_regrant_while_waiting_does_not_publish_online(self):
        self.executor.set_allowed(frozenset({'online'}))
        finish = self.run_in_thread()
        self.executor.set_allowed(frozenset())
        self.executor.set_allowed(frozenset({'online'}))
        result = finish()
        self.assertEqual(result.provider, 'local')
        self.assertEqual(self.adapters['online'].calls, ['s'])
        self.assertIn('CONSENT_CHANGED', result.failures)
        self.assertEqual(self.executor.read('s'), result)

    def test_manual_edit_wins_during_wait(self):
        self.executor.set_allowed(frozenset({'online'}))
        finish = self.run_in_thread()
        self.executor.manual_edit(replace(self.s, manual_text='manual X'))
        result = finish()
        self.assertEqual((result.status, result.candidate.text), ('MANUAL', 'manual X'))
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.executor.read('s'), result)

    def test_cancel_wins_during_wait(self):
        self.executor.set_allowed(frozenset({'online'}))
        finish = self.run_in_thread()
        self.executor.cancel()
        result = finish()
        self.assertEqual(result.status, 'CANCELLED')
        self.assertIsNone(self.executor.read('s'))
        self.assertEqual(self.adapters['local'].calls, [])

    def test_stale_draft_cannot_be_accepted(self):
        self.executor.set_allowed(frozenset({'online'}))
        self.adapters['online'].release.set()
        draft = self.executor.run((self.s,))[0]
        self.executor.set_allowed(frozenset())
        self.executor.set_allowed(frozenset({'online'}))
        self.assertEqual(self.executor.read('s').status, 'UNRESOLVED')
        with self.assertRaises(ValueError):
            self.executor.accept(self.s.id, draft)

    def test_accepted_result_retains_original_provenance(self):
        self.executor.set_allowed(frozenset({'online'}))
        self.adapters['online'].release.set()
        draft = self.executor.run((self.s,))[0]
        self.executor.accept(self.s.id, draft)
        self.executor.set_allowed(frozenset())
        accepted = self.executor.read('s')
        self.assertEqual((accepted.status, accepted.provider, accepted.consent_epoch),
                         ('ACCEPTED', 'online', draft.consent_epoch))

    def test_cancelled_rerun_does_not_return_cached_draft(self):
        draft = self.executor.run((self.s,))[0]
        self.executor.cancel()
        self.assertEqual(self.executor.run((self.s,))[0].status, 'CANCELLED')
        self.assertEqual(self.executor.read('s'), draft)

    def test_revoke_regrant_between_route_snapshots_blocks_first_send(self):
        self.executor.set_allowed(frozenset({'online'}))
        count = 0
        def snapshot():
            nonlocal count
            count += 1
            if count == 2:
                self.executor.set_allowed(frozenset())
                self.executor.set_allowed(frozenset({'online'}))
            return self.snapshot()
        self.executor.snapshot = snapshot
        result = self.executor.run((self.s,))[0]
        self.assertEqual(result.provider, 'local')
        self.assertEqual(self.adapters['online'].calls, [])

    def test_explicit_mode_rejects_legacy_callable_without_invoking(self):
        self.executor.set_allowed(frozenset({'online'}))
        def forbidden(*args):
            self.fail('legacy adapter called')
        self.executor.providers['online'] = forbidden
        result = self.executor.run((self.s,))[0]
        self.assertEqual(result.provider, 'local')
        self.assertIn('UNSUPPORTED', result.failures)

    def test_manual_edit_cannot_rebind_inflight_source(self):
        self.executor.set_allowed(frozenset({'online'}))
        finish = self.run_in_thread()
        with self.assertRaises(ValueError):
            self.executor.manual_edit(replace(self.s, source='different X', manual_text='manual X'))
        self.assertEqual(finish().provider, 'online')
