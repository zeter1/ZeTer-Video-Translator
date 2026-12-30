import threading
import tempfile
import sqlite3
from contextlib import closing
import os
import subprocess
import sys
from pathlib import Path
import unittest
from dataclasses import replace

from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot, ProviderFailure
from tools.local_mt_attempt_ledger import AttemptLedger
from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy
from tools.local_mt_contracts import Candidate, Segment
from tools.local_mt_fake_transport import BoundedFakeAdapter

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

    def start_bounded(self, *, max_bytes=64):
        adapter = BoundedFakeAdapter(max_bytes=max_bytes, timeout_s=5)
        self.executor.providers['online'] = adapter
        self.executor.set_allowed(frozenset({'online'}))
        results, errors = [], []
        def work():
            try:
                results.extend(self.executor.run((self.s,)))
            except BaseException as exc:
                errors.append(exc)
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        self.assertTrue(adapter.started.wait(2))
        handle = adapter.active
        self.assertIsNotNone(handle)
        self.addCleanup(adapter.close, handle)
        def finish():
            worker.join(2)
            self.assertFalse(worker.is_alive())
            if errors:
                raise errors[0]
            self.assertIsNone(adapter.active)
            self.assertFalse(handle.feed(b'late'))
            return results[0]
        return handle, finish

    def test_bounded_success_uses_original_source_and_budget(self):
        handle, finish = self.start_bounded()
        self.assertTrue(handle.feed(b'online X'))
        self.assertTrue(handle.finish())
        result = finish()
        self.assertEqual((result.status, result.provider), ('STRUCTURAL_PASS', 'online'))
        self.assertEqual((result.candidate.id, result.candidate.source,
                          result.candidate.start_ms, result.candidate.end_ms),
                         (self.s.id, self.s.source, self.s.start_ms, self.s.end_ms))
        self.assertEqual((self.executor.calls, self.executor.online_chars), (1, len(self.s.source)))

    def test_bounded_timeout_falls_back_with_frozen_job_clock(self):
        adapter = BoundedFakeAdapter(timeout_s=0.03)
        self.executor.providers['online'] = adapter
        self.executor.set_allowed(frozenset({'online'}))
        result = self.executor.run((self.s,))[0]
        self.assertEqual(result.provider, 'local')
        self.assertIn('TIMEOUT', result.failures)
        self.assertEqual((self.executor.calls, self.executor.online_chars), (2, len(self.s.source)))
        self.assertIsNone(adapter.active)

    def test_bounded_overflow_falls_back_without_accepting_partial(self):
        handle, finish = self.start_bounded(max_bytes=8)
        self.assertTrue(handle.feed(b'X'))
        self.assertFalse(handle.feed(b'12345678'))
        result = finish()
        self.assertEqual(result.provider, 'local')
        self.assertIn('OVERSIZED_OUTPUT', result.failures)

    def test_bounded_cancel_stops_wait_without_response(self):
        handle, finish = self.start_bounded()
        self.executor.cancel()
        self.assertEqual(finish().status, 'CANCELLED')
        self.assertIsNone(self.executor.read('s'))
        self.assertEqual(self.adapters['local'].calls, [])

    def test_bounded_revoke_regrant_falls_back_without_response(self):
        handle, finish = self.start_bounded()
        self.executor.set_allowed(frozenset())
        self.executor.set_allowed(frozenset({'online'}))
        result = finish()
        self.assertEqual(result.provider, 'local')
        self.assertIn('DISPATCH_INVALIDATED', result.failures)

    def test_bounded_manual_edit_interrupts_wait_without_fallback(self):
        handle, finish = self.start_bounded()
        self.executor.manual_edit(replace(self.s, manual_text='manual X'))
        result = finish()
        self.assertEqual((result.status, result.candidate.text), ('MANUAL', 'manual X'))
        self.assertEqual(self.adapters['local'].calls, [])

    def test_bounded_job_deadline_interrupts_wait(self):
        now = [0]
        self.executor.clock = lambda: now[0]
        handle, finish = self.start_bounded()
        now[0] = 10
        result = finish()
        self.assertEqual(result.status, 'BLOCKED')
        self.assertIn('DEADLINE', result.failures)
        self.assertEqual(self.adapters['local'].calls, [])

class DurableDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'attempts.sqlite'
        self.s = Segment('s', 'source X', 0, 100, ('X',))
        self.local = InventoryEntry('local', 'local', frozenset({PAIR}), True, True, True, 1, 0)
        self.online = replace(self.local, id='online', kind='online')
        self.policy = RoutePolicy(True, frozenset({'online'}), 10, 0)

    def snapshot(self):
        return Snapshot((self.local, self.online), self.policy, {'online': 0, 'local': 1}, 0)

    def build(self, *, budget=None, expires_at=4102444800, explicit=True):
        # A simulated restart must close the previous owner, not create
        # two live executors with independent in-memory result states.
        previous = getattr(self, '_durable_executor', None)
        if previous is not None:
            previous.close()
        self.ledger = AttemptLedger(self.path, job='job', pair=PAIR, policy_version='fake-v1',
                                    max_calls=5, max_online_chars=100, expires_at=expires_at,
                                    models={'local': ('local', 'test-rev', 'a' * 64),
                                            'online': ('online', 'unknown', 'unknown')})
        self.adapters = {p: FakeAdapter(p) for p in ('local', 'online')}
        executor = self.current_executor(budget=budget, explicit=explicit)
        self._durable_executor = executor
        self.addCleanup(executor.close)
        return executor

    def current_executor(self, *, budget=None, explicit=True):
        return AutoExecutor(PAIR, self.snapshot, self.adapters, budget or Budget(5, 100, 10),
                            lambda: 0, lambda: False, explicit_consent=explicit, attempt_ledger=self.ledger)

    def test_concurrent_restore_cannot_acquire_ownership_during_active_dispatch(self):
        first = self.build()
        adapter = self.adapters['local']
        adapter.block = True
        results, errors = [], []
        def work():
            try:
                results.extend(first.run((self.s,)))
            except BaseException as exc:
                errors.append(exc)
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        try:
            self.assertTrue(adapter.started.wait(2))
            with self.assertRaisesRegex(RuntimeError, 'JOB_ALREADY_OWNED'):
                self.current_executor()
            with self.assertRaisesRegex(RuntimeError, 'JOB_BUSY'):
                first.close()
            self.assertEqual(adapter.calls, ['s'])
        finally:
            adapter.release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, 'STRUCTURAL_PASS')
        first.close()
        second = self.build()
        self.assertEqual(second.run((self.s,))[0], results[0])
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.ledger.counts(), (1, 0))

    def test_closed_owner_cannot_expose_stale_state_or_edit_new_owner_result(self):
        first = self.build()
        old = first.run((self.s,))[0]
        second = self.build()
        restored = second.run((self.s,))[0]
        self.assertEqual(restored, old)
        manual = second.manual_edit(replace(self.s, manual_text='confirmed X'))
        for operation in (lambda: first.read(self.s.id),
                          lambda: first.accept(self.s.id, old),
                          lambda: first.manual_edit(replace(self.s, manual_text='stale X')),
                          lambda: first.run((self.s,)),
                          lambda: first.set_allowed(frozenset({'online'})),
                          first.cancel):
            with self.assertRaisesRegex(RuntimeError, 'JOB_CLOSED'):
                operation()
        self.assertEqual(second.read(self.s.id), manual)
        self.assertEqual(self.ledger.read_checkpoint(self.s).text, 'confirmed X')
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.ledger.counts(), (1, 0))

    def test_failed_constructor_releases_job_lease(self):
        first = self.build()
        first.close()
        with self.assertRaisesRegex(ValueError, 'Executor scope or budget mismatch'):
            self.current_executor(budget=Budget(6, 100, 10))
        second = self.build()
        self.assertEqual(second.run((self.s,))[0].provider, 'local')
        self.assertEqual(self.ledger.counts(), (1, 0))

    def _contended_reservation(self, action):
        executor = self.build()
        executor.set_allowed(frozenset({'online'}))
        entered, proceed, trying, done = (threading.Event() for _ in range(4))
        results, errors = [], []
        original = self.ledger.reserve

        def reserve(*args):
            # All earlier source/restore transactions have finished.
            if args[1] == 'online':
                entered.set()
                if not proceed.wait(5):
                    raise AssertionError('reservation not released')
                trying.set()
            return original(*args)

        def work():
            try:
                results.extend(executor.run((self.s,)))
            except BaseException as exc:
                errors.append(exc)

        def control():
            try:
                action(executor)
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()

        self.ledger.reserve = reserve
        worker = threading.Thread(target=work, daemon=True)
        controller = threading.Thread(target=control, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            with closing(sqlite3.connect(self.path, isolation_level=None)) as blocker:
                blocker.execute('BEGIN IMMEDIATE')
                try:
                    proceed.set()
                    self.assertTrue(trying.wait(2))
                    controller.start()
                    self.assertTrue(done.wait(2), 'consent/cancel blocked by SQLite reservation')
                    self.assertEqual(self.adapters['online'].calls, [])
                finally:
                    blocker.rollback()
        finally:
            proceed.set()
            worker.join(8)
            if controller.ident is not None:
                controller.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(controller.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        self.assertEqual(self.adapters['online'].calls, [])
        return executor, results[0]

    def test_cancel_during_contended_reservation_blocks_all_sends_and_keeps_charge(self):
        executor, result = self._contended_reservation(lambda e: e.cancel())
        self.assertEqual(result.status, 'CANCELLED')
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual((executor.calls, executor.online_chars), (1, len(self.s.source)))
        self.assertEqual(self.ledger.counts(), (1, len(self.s.source)))
        self.assertIsNone(self.ledger.read_checkpoint(self.s))
        second = self.build()
        second.set_allowed(frozenset({'online'}))
        restored = second.run((self.s,))[0]
        self.assertEqual((restored.status, restored.failures),
                         ('UNRESOLVED', ('PREVIOUS_ATTEMPT_OUTCOME_UNKNOWN',)))
        self.assertEqual(self.adapters['local'].calls + self.adapters['online'].calls, [])

    def test_revoke_regrant_during_contended_reservation_allows_only_fresh_local_route(self):
        def change(e):
            e.set_allowed(frozenset())
            e.set_allowed(frozenset({'online'}))
        executor, result = self._contended_reservation(change)
        self.assertEqual((result.status, result.provider), ('STRUCTURAL_PASS', 'local'))
        self.assertIn('CONSENT_CHANGED', result.failures)
        self.assertEqual(self.adapters['local'].calls, ['s'])
        self.assertEqual((executor.calls, executor.online_chars), (2, len(self.s.source)))
        self.assertEqual(self.ledger.counts(), (2, len(self.s.source)))
        self.assertEqual(self.ledger.read_checkpoint(self.s).receipt, result.receipt)

    def test_abrupt_exit_before_publish_keeps_unknown_outcome_across_boundaries(self):
        root = str(Path(__file__).resolve().parents[1])
        script = """import os, sys, runpy
m = runpy.run_path("tests/test_local_mt_integrated_dispatch.py")
t = m["DurableDispatchTests"]()
t.setUp()
t.path = m["Path"](sys.argv[1])
e = t.build()
e.set_allowed(frozenset({"online"}))
stage = sys.argv[2]
def exit_after(fn):
    def wrapped(*args, **kwargs):
        fn(*args, **kwargs)
        os._exit(7)
    return wrapped
if stage == "reserve":
    t.ledger.reserve = exit_after(t.ledger.reserve)
elif stage == "initiate":
    t.adapters["online"].initiate = exit_after(t.adapters["online"].initiate)
elif stage == "response":
    t.adapters["online"].wait = exit_after(t.adapters["online"].wait)
elif stage == "publish":
    t.ledger.save_checkpoint = exit_after(t.ledger.save_checkpoint)
else:
    raise AssertionError(stage)
e.run((t.s,))
raise AssertionError("crash boundary not reached")
"""
        env = dict(os.environ, TMP=self.tmp.name, TEMP=self.tmp.name, TMPDIR=self.tmp.name)
        for stage in ('reserve', 'initiate', 'response', 'publish'):
            with self.subTest(stage=stage):
                self.path = Path(self.tmp.name) / (stage + '.sqlite')
                run = subprocess.run([sys.executable, '-c', script, str(self.path), stage],
                                     cwd=root, env=env, capture_output=True, timeout=20)
                self.assertEqual(run.returncode, 7, run.stderr.decode(errors='replace'))
                second = self.build()
                second.set_allowed(frozenset({'online'}))
                restored = second.run((self.s,))[0]
                self.assertEqual(restored.status, 'UNRESOLVED')
                if stage == 'publish':
                    self.assertEqual(restored.provider, 'online')
                    self.assertIsNotNone(restored.receipt)
                    self.assertIn('CACHED_ONLINE_POLICY_CHANGED', restored.failures)
                else:
                    self.assertEqual(restored.failures, ('PREVIOUS_ATTEMPT_OUTCOME_UNKNOWN',))
                    self.assertIsNone(restored.candidate)
                self.assertEqual(self.adapters['local'].calls + self.adapters['online'].calls, [])
                self.assertEqual(self.ledger.counts(), (1, len(self.s.source)))

    def test_committed_reservation_precedes_dispatch_and_freezes_limits(self):
        budget = Budget(5, 100, 10)
        executor = self.build(budget=budget)
        budget.max_calls = 0
        budget.max_online_chars = 0
        executor.set_allowed(frozenset({'online'}))
        original = self.adapters['online'].initiate

        def initiate(row, deadline):
            self.assertEqual(self.ledger.counts(), (1, len(row.source)))
            return original(row, deadline)

        self.adapters['online'].initiate = initiate
        result = executor.run((self.s,))[0]
        self.assertEqual(result.provider, 'online')
        self.assertEqual(result.receipt, self.ledger.read_receipt(result.receipt.attempt_id))
        self.assertEqual(result.receipt.generation, result.consent_epoch)
        self.assertEqual((result.receipt.job, result.receipt.pair, result.receipt.segment), ('job', PAIR, 's'))
        executor.accept(self.s.id, result)
        self.assertEqual(executor.read(self.s.id).receipt, result.receipt)

    def test_restart_default_deny_then_fresh_consent_cannot_replay_attempt(self):
        first = self.build()
        first.set_allowed(frozenset({'online'}))
        old = first.run((self.s,))[0]
        second = self.build()
        other = replace(self.s, id='other')
        self.assertEqual(second.run((other,))[0].provider, 'local')
        self.assertEqual(self.adapters['online'].calls, [])
        result = second.run((self.s,))[0]
        self.assertEqual((result.status, result.provider), ('UNRESOLVED', 'online'))
        self.assertEqual(result.receipt, old.receipt)
        second.set_allowed(frozenset({'online'}))
        self.assertEqual(second.run((self.s,))[0], result)
        self.assertEqual(self.adapters['local'].calls, ['other'])
        self.assertEqual(self.adapters['online'].calls, [])
        self.assertEqual((second.calls, second.online_chars), (2, len(self.s.source)))
        with self.assertRaises(ValueError):
            second.accept(self.s.id, result)

    def test_restart_rejects_rebinding_and_manual_edit_of_different_source(self):
        self.build().run((self.s,))
        executor = self.build()
        altered = replace(self.s, source='changed X')
        with self.assertRaises(ValueError):
            executor.run((altered,))
        with self.assertRaises(ValueError):
            executor.manual_edit(replace(altered, manual_text='manual X'))
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.adapters['online'].calls, [])
        self.assertEqual(self.ledger.counts(), (1, 0))

    def test_failed_fake_initiation_does_not_refund_reservation(self):
        executor = self.build()
        executor.set_allowed(frozenset({'online'}))

        def fail(row, deadline):
            self.assertEqual(self.ledger.counts(), (1, len(row.source)))
            raise ProviderFailure('TIMEOUT')

        self.adapters['online'].initiate = fail
        result = executor.run((self.s,))[0]
        self.assertEqual(result.provider, 'local')
        self.assertIn('TIMEOUT', result.failures)
        self.assertEqual((result.receipt.calls, result.receipt.online_chars), (2, len(self.s.source)))

    def test_expired_persisted_deadline_blocks_all_adapters(self):
        executor = self.build(expires_at=1)
        executor.set_allowed(frozenset({'online'}))
        result = executor.run((self.s,))[0]
        self.assertEqual((result.status, result.failures), ('BLOCKED', ('DEADLINE',)))
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.adapters['online'].calls, [])
        self.assertEqual(self.ledger.counts(), (0, 0))

    def test_ledger_requires_explicit_consent_authority(self):
        with self.assertRaises(ValueError):
            self.build(explicit=False)

    def test_local_draft_resume_accept_and_resume_again_without_dispatch(self):
        first = self.build()
        old = first.run((self.s,))[0]
        second = self.build()
        restored = second.run((self.s,))[0]
        self.assertEqual(restored, old)
        self.assertEqual(self.adapters['local'].calls, [])
        second.accept(self.s.id, restored)
        third = self.build()
        accepted = third.run((self.s,))[0]
        self.assertEqual((accepted.status, accepted.receipt), ('ACCEPTED', old.receipt))
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.ledger.counts(), (1, 0))

    def test_accepted_online_resume_does_not_restore_authority(self):
        first = self.build()
        first.set_allowed(frozenset({'online'}))
        old = first.run((self.s,))[0]
        first.accept(self.s.id, old)
        second = self.build()
        restored = second.run((self.s,))[0]
        self.assertEqual((restored.status, restored.provider, restored.receipt),
                         ('ACCEPTED', 'online', old.receipt))
        other = replace(self.s, id='other')
        self.assertEqual(second.run((other,))[0].provider, 'local')
        self.assertEqual(self.adapters['local'].calls, ['other'])
        self.assertEqual(self.adapters['online'].calls, [])

    def test_manual_conflict_survives_restart_and_preserves_no_model_claim(self):
        first = self.build()
        old = first.run((self.s,))[0]
        first.accept(self.s.id, old)
        manual = first.manual_edit(replace(self.s, manual_text='manual without protected token'))
        self.assertEqual(manual.status, 'UNRESOLVED')
        second = self.build()
        self.assertEqual(second.run((self.s,))[0], manual)
        self.assertIsNone(manual.receipt)
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.ledger.counts(), (1, 0))

    def test_unknown_previous_attempt_blocks_all_new_automatic_calls(self):
        self.build()
        self.ledger.bind(self.s)
        self.ledger.reserve(self.s, 'online', 'online', 1, 'old')
        second = self.build()
        second.set_allowed(frozenset({'online'}))
        result = second.run((self.s,))[0]
        self.assertEqual((result.status, result.failures),
                         ('UNRESOLVED', ('PREVIOUS_ATTEMPT_OUTCOME_UNKNOWN',)))
        self.assertIsNone(result.candidate)
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.adapters['online'].calls, [])
        self.assertEqual(self.ledger.counts(), (1, len(self.s.source)))

    def test_corrupt_saved_result_blocks_resume_before_dispatch(self):
        self.build().run((self.s,))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE result_checkpoints SET text='corrupted'")
        second = self.build()
        with self.assertRaisesRegex(ValueError, 'integrity mismatch'):
            second.run((self.s,))
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.adapters['online'].calls, [])

    def test_checkpoint_write_failure_does_not_publish_and_resume_is_unresolved(self):
        first = self.build()
        def fail(*args, **kwargs):
            raise OSError('synthetic checkpoint failure')
        self.ledger.save_checkpoint = fail
        with self.assertRaisesRegex(OSError, 'synthetic checkpoint failure'):
            first.run((self.s,))
        self.assertIsNone(first.read(self.s.id))
        self.assertEqual(self.ledger.counts(), (1, 0))
        second = self.build()
        self.assertEqual(second.run((self.s,))[0].status, 'UNRESOLVED')
        self.assertEqual(self.adapters['local'].calls, [])

    def test_accepted_checkpoint_survives_abrupt_executor_exit(self):
        root = str(Path(__file__).resolve().parents[1])
        script = ('import os,sys,runpy; m=runpy.run_path("tests/test_local_mt_integrated_dispatch.py"); '
                  't=m["DurableDispatchTests"](); t.setUp(); t.path=m["Path"](sys.argv[1]); '
                  'e=t.build(); r=e.run((t.s,))[0]; e.accept(t.s.id,r); os._exit(7)')
        env = dict(os.environ, TMP=self.tmp.name, TEMP=self.tmp.name, TMPDIR=self.tmp.name)
        run = subprocess.run([sys.executable, '-c', script, str(self.path)], cwd=root, env=env,
                             capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 7, run.stderr.decode(errors='replace'))
        second = self.build()
        result = second.run((self.s,))[0]
        self.assertEqual(result.status, 'ACCEPTED')
        self.assertEqual(result.candidate.text, 'local X')
        self.assertEqual(self.adapters['local'].calls, [])
        self.assertEqual(self.ledger.counts(), (1, 0))
