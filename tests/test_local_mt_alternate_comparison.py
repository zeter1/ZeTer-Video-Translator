"""Native pilot alternate candidate admission and evidence."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
from time import monotonic
import unittest

from test_local_mt_candidate_comparison import Adapter, BAD, GOOD, PAIR, SOURCE
from tools.local_mt_attempt_ledger import AttemptLedger, ReservationDenied
from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot
from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy


class AlternateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ledger.sqlite'

    def open(self, primary=BAD, alternate=GOOD, *, budget=5, primary_kind='local', other_kind='local'):
        models = {'primary': (primary_kind, 'r', 'a'*64),
                  'alternate': (other_kind, 'r', 'b'*64)}
        ledger = AttemptLedger(self.path, job='alternate', pair=PAIR, policy_version='test',
                               max_calls=budget, max_online_chars=1000, expires_at=4102444800,
                               models=models)
        entries = tuple(InventoryEntry(p, m[0], frozenset({PAIR}), True, True, True, 1, 0)
                        for p, m in models.items())
        adapters = {'primary': Adapter(primary), 'alternate': Adapter(alternate)}
        policy = RoutePolicy(False, frozenset(), 10, 0)
        executor = AutoExecutor(PAIR, lambda: Snapshot(entries, policy,
                                {'primary': 0, 'alternate': 1}, 0),
                                adapters, Budget(budget, 1000, 10), lambda: 0,
                                lambda: False, explicit_consent=True, attempt_ledger=ledger)
        self.addCleanup(executor.close)
        return executor, ledger, adapters

    def test_flagged_draft_uses_one_alternate_without_replacing(self):
        executor, ledger, adapters = self.open()
        result = executor.run((SOURCE,))[0]
        self.assertEqual(result.status, 'UNRESOLVED')
        self.assertEqual(result.candidate.text, BAD)
        self.assertEqual(adapters['alternate'].calls, 1)
        self.assertEqual(ledger.counts(), (2, 0))
        evidence = ledger.read_comparison(SOURCE)
        self.assertEqual(evidence['decision'], 'UNRESOLVED')
        self.assertEqual(evidence['alternate_text'], GOOD)
        self.assertFalse(evidence['semantic_verified'])
        self.assertEqual(ledger.read_checkpoint(SOURCE).text, BAD)
        executor.close()
        resumed, ledger, fresh = self.open()
        self.assertEqual(resumed.run((SOURCE,))[0].status, 'UNRESOLVED')
        self.assertEqual(sum(a.calls for a in fresh.values()), 0)
        self.assertEqual(ledger.read_comparison(SOURCE), evidence)

    def test_clean_draft_does_not_dispatch_alternate(self):
        executor, ledger, adapters = self.open(primary=GOOD)
        self.assertEqual(executor.run((SOURCE,))[0].status, 'STRUCTURAL_PASS')
        self.assertEqual(adapters['alternate'].calls, 0)
        self.assertEqual(ledger.counts(), (1, 0))

    def test_strict_local_blocks_online_alternate(self):
        executor, ledger, adapters = self.open(other_kind='online')
        self.assertEqual(executor.run((SOURCE,))[0].status, 'UNRESOLVED')
        self.assertEqual(adapters['alternate'].calls, 0)
        self.assertEqual(ledger.counts(), (1, 0))

    def test_no_budget_no_alternate(self):
        executor, ledger, adapters = self.open(budget=1)
        self.assertEqual(executor.run((SOURCE,))[0].status, 'UNRESOLVED')
        self.assertEqual(adapters['alternate'].calls, 0)
        self.assertEqual(ledger.counts(), (1, 0))

    def test_normal_reserve_stays_closed_after_checkpoint(self):
        executor, ledger, _ = self.open(budget=1)
        executor.run((SOURCE,))
        with self.assertRaisesRegex(ReservationDenied, 'RESULT_CHECKPOINT'):
            ledger.reserve(SOURCE, 'alternate', 'local', 0, 'other')

    def thread_run(self, fn):
        values, errors = [], []
        done = Event()
        def run():
            try:
                values.append(fn())
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()
        worker = Thread(target=run, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 8)
        return worker, done, values, errors

    def test_explicitly_granted_online_alternate_and_multiple_segments(self):
        executor, ledger, adapters = self.open(other_kind='online')
        executor.set_allowed(frozenset({'alternate'}))
        second = replace(SOURCE, id='second', start_ms=100, end_ms=200)
        wait = adapters['primary'].wait
        def mixed(row, deadline):
            result = wait(row, deadline)
            return replace(result, text=GOOD) if row.id == second.id else result
        adapters['primary'].wait = mixed
        results = executor.run((SOURCE, second))
        self.assertEqual([r.status for r in results], ['UNRESOLVED', 'STRUCTURAL_PASS'])
        self.assertEqual([r.candidate.id for r in results], [SOURCE.id, second.id])
        self.assertEqual([r.candidate.start_ms for r in results], [0, 100])
        self.assertEqual([adapters[p].calls for p in ('primary', 'alternate')], [2, 1])
        evidence = ledger.read_comparison(SOURCE)
        receipt = ledger.read_receipt(evidence['alternate_attempt'])
        self.assertEqual((receipt.provider, receipt.kind), ('alternate', 'online'))
        self.assertEqual(ledger.counts(), (3, len(SOURCE.source)))
        self.assertIsNone(ledger.read_comparison(second))

    def test_manual_edit_while_alternate_is_waiting(self):
        executor, ledger, adapters = self.open()
        entered, release = Event(), Event()
        wait = adapters['alternate'].wait
        def blocked(row, deadline):
            entered.set()
            self.assertTrue(release.wait(5))
            return wait(row, deadline)
        adapters['alternate'].wait = blocked
        worker, _, values, errors = self.thread_run(lambda: executor.run((SOURCE,)))
        try:
            self.assertTrue(entered.wait(3), errors)
            with self.assertRaises(ValueError):
                executor.accept(SOURCE.id, executor.read(SOURCE.id))
            manual = executor.manual_edit(replace(SOURCE, manual_text=GOOD))
        finally:
            release.set()
            worker.join(8)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(values[0][0], manual)
        self.assertEqual(ledger.read_checkpoint(SOURCE).status, 'MANUAL')
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'PENDING_UNKNOWN')
        self.assertEqual(ledger.counts(), (2, 0))

    def blocked_transition(self, method, control, *, primary_kind='local', other_kind='local'):
        executor, ledger, adapters = self.open(primary_kind=primary_kind, other_kind=other_kind)
        executor.set_allowed(frozenset(p for p, k in
                             (('primary', primary_kind), ('alternate', other_kind)) if k == 'online'))
        entered, go = Event(), Event()
        original = getattr(ledger, method)
        def hooked(*args, **kwargs):
            entered.set()
            self.assertTrue(go.wait(5))
            return original(*args, **kwargs)
        setattr(ledger, method, hooked)
        worker, _, values, errors = self.thread_run(lambda: executor.run((SOURCE,)))
        controller = None
        try:
            self.assertTrue(entered.wait(3), errors)
            with closing(sqlite3.connect(self.path, isolation_level=None)) as lock:
                lock.execute('BEGIN IMMEDIATE')
                go.set()
                Event().wait(.1)  # let the SQLite writer reach the held lock
                controller, done, _, control_errors = self.thread_run(lambda: control(executor))
                responsive = done.wait(1)
                self.assertTrue(worker.is_alive())
                lock.rollback()
            controller.join(6)
            self.assertTrue(responsive, 'control waited behind SQLite')
            self.assertEqual(control_errors, [])
        finally:
            go.set()
            worker.join(8)
            if controller is not None:
                controller.join(8)
            setattr(ledger, method, original)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        return executor, ledger, adapters, values

    def test_revoke_regrant_online_baseline_while_alternate_reservation_waits(self):
        def revoke(executor):
            executor.set_allowed(frozenset())
            executor.set_allowed(frozenset({'primary'}))
        _, ledger, adapters, values = self.blocked_transition(
            'reserve_comparison', revoke, primary_kind='online')
        self.assertEqual(adapters['alternate'].calls, 0)
        self.assertEqual(values[0][0].status, 'UNRESOLVED')
        self.assertEqual(ledger.counts(), (2, len(SOURCE.source)))
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'PENDING_UNKNOWN')

    def test_cancel_during_comparison_evidence_write_contention(self):
        _, ledger, adapters, _ = self.blocked_transition('save_comparison', lambda e: e.cancel())
        self.assertEqual(adapters['alternate'].calls, 1)
        self.assertEqual(ledger.read_checkpoint(SOURCE).text, BAD)
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'PENDING_UNKNOWN')
        self.assertEqual(ledger.counts(), (2, 0))

    def test_revoke_regrant_alternate_during_evidence_write(self):
        def revoke(executor):
            executor.set_allowed(frozenset())
            executor.set_allowed(frozenset({'alternate'}))
        _, ledger, _, _ = self.blocked_transition(
            'save_comparison', revoke, other_kind='online')
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'PENDING_UNKNOWN')
        self.assertEqual(ledger.counts(), (2, len(SOURCE.source)))

    def test_deadline_before_comparison_commit_vetoes_evidence(self):
        _, ledger, _, _ = self.blocked_transition(
            'save_comparison', lambda e: setattr(e, 'clock', lambda: 10))
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'PENDING_UNKNOWN')
        self.assertEqual(ledger.read_checkpoint(SOURCE).text, BAD)

    def test_manual_admission_vetoes_undecided_comparison_evidence(self):
        executor, ledger, _ = self.open()
        entered, go = Event(), Event()
        save = ledger.save_comparison
        def hooked(*args, **kwargs):
            entered.set()
            self.assertTrue(go.wait(5))
            return save(*args, **kwargs)
        ledger.save_comparison = hooked
        worker, _, _, errors = self.thread_run(lambda: executor.run((SOURCE,)))
        manual = None
        try:
            self.assertTrue(entered.wait(3), errors)
            with closing(sqlite3.connect(self.path, isolation_level=None)) as lock:
                lock.execute('BEGIN IMMEDIATE')
                go.set()
                manual, _, _, manual_errors = self.thread_run(
                    lambda: executor.manual_edit(replace(SOURCE, manual_text=GOOD)))
                limit = monotonic() + 2
                queued = False
                while monotonic() < limit:
                    with executor._guard._lock:
                        queued = SOURCE.id in executor._guard._manual_waiters
                    if queued:
                        break
                    Event().wait(.01)
                lock.rollback()
            self.assertTrue(queued)
            manual.join(8)
            self.assertEqual(manual_errors, [])
        finally:
            go.set()
            worker.join(8)
            if manual is not None:
                manual.join(8)
            ledger.save_comparison = save
        self.assertFalse(worker.is_alive() or manual.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(ledger.read_checkpoint(SOURCE).status, 'MANUAL')
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'PENDING_UNKNOWN')

    def test_commit_reader_contention_cancel_after_decision(self):
        executor, ledger, _ = self.open()
        entered, go, decided = Event(), Event(), Event()
        save = ledger.save_comparison
        def hooked(*args, **kwargs):
            entered.set()
            self.assertTrue(go.wait(5))
            authorize = kwargs['authorize']
            def decision():
                result = authorize()
                self.assertTrue(result)
                decided.set()
                return result
            kwargs['authorize'] = decision
            return save(*args, **kwargs)
        ledger.save_comparison = hooked
        worker, done, _, errors = self.thread_run(lambda: executor.run((SOURCE,)))
        try:
            self.assertTrue(entered.wait(3), errors)
            with closing(sqlite3.connect(self.path, isolation_level=None)) as reader:
                reader.execute('BEGIN')
                reader.execute('SELECT * FROM candidate_comparisons').fetchall()
                go.set()
                self.assertTrue(decided.wait(3), errors)
                self.assertFalse(done.wait(.15))
                executor.cancel()
                reader.rollback()
        finally:
            go.set()
            worker.join(8)
            ledger.save_comparison = save
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'UNRESOLVED')
        self.assertEqual(ledger.read_checkpoint(SOURCE).text, BAD)

    def test_failed_comparison_commit_preserves_charge_and_manual_edit(self):
        executor, ledger, _ = self.open()
        entered, go, decided, failed = Event(), Event(), Event(), Event()
        save = ledger.save_comparison
        def hooked(*args, **kwargs):
            entered.set()
            self.assertTrue(go.wait(5))
            authorize = kwargs['authorize']
            def decision():
                result = authorize()
                self.assertTrue(result)
                decided.set()
                return result
            kwargs['authorize'] = decision
            try:
                return save(*args, **kwargs)
            except sqlite3.OperationalError:
                failed.set()
                raise
        ledger.save_comparison = hooked
        worker, _, _, errors = self.thread_run(lambda: executor.run((SOURCE,)))
        try:
            self.assertTrue(entered.wait(3), errors)
            with closing(sqlite3.connect(self.path, isolation_level=None)) as reader:
                reader.execute('BEGIN')
                reader.execute('SELECT * FROM candidate_comparisons').fetchall()
                go.set()
                self.assertTrue(decided.wait(3), errors)
                self.assertTrue(failed.wait(7), 'commit did not time out')
                reader.rollback()
        finally:
            go.set()
            worker.join(8)
            ledger.save_comparison = save
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], sqlite3.OperationalError)
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'PENDING_UNKNOWN')
        self.assertEqual(ledger.counts(), (2, 0))
        executor.manual_edit(replace(SOURCE, manual_text=GOOD))
        self.assertEqual(ledger.read_checkpoint(SOURCE).status, 'MANUAL')

    def test_stale_stamp_and_exact_draft_admission(self):
        executor, ledger, _ = self.open(budget=1)
        executor.run((SOURCE,))
        baseline = ledger.read_checkpoint(SOURCE)
        for invalid in (replace(baseline, text=GOOD),
                        replace(baseline, receipt=replace(baseline.receipt, model_revision='wrong'))):
            with self.assertRaisesRegex(ReservationDenied, 'COMPARISON_BASELINE'):
                ledger.reserve_comparison(SOURCE, 'alternate', 'local', 0,
                                          executor._session, invalid)
        guard = executor._guard
        stamp, expected = guard.prepare(SOURCE.id), guard.read(SOURCE.id)
        executor.manual_edit(replace(SOURCE, manual_text=GOOD))
        self.assertIsNone(guard.start_comparison(stamp, expected, None, lambda t: self.fail('send'),
                          scope=(), reserve=lambda t: self.fail('reserve')))
        with self.assertRaisesRegex(ReservationDenied, 'COMPARISON_BASELINE'):
            ledger.reserve_comparison(SOURCE, 'alternate', 'local', 0, executor._session, baseline)
        self.assertEqual(ledger.counts(), (1, 0))

    def test_committed_evidence_is_immutable_and_manual_checkpoint_can_change(self):
        executor, ledger, _ = self.open()
        executor.run((SOURCE,))
        baseline = ledger.read_checkpoint(SOURCE)
        evidence = ledger.read_comparison(SOURCE)
        with self.assertRaisesRegex(ReservationDenied, 'COMPARISON_ALREADY_RESERVED'):
            ledger.reserve_comparison(SOURCE, 'alternate', 'local', 0, executor._session, baseline)
        executor.manual_edit(replace(SOURCE, manual_text=GOOD))
        self.assertEqual(ledger.read_comparison(SOURCE), evidence)
        self.assertEqual(ledger.read_checkpoint(SOURCE).status, 'MANUAL')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE candidate_comparisons SET evidence='{}'")
        with self.assertRaisesRegex(ValueError, 'Comparison integrity mismatch'):
            ledger.read_comparison(SOURCE)

    def test_technical_failure_is_not_replayed_or_retried(self):
        from tools.local_mt_auto_executor import ProviderFailure
        executor, ledger, adapters = self.open()
        def fail(row, deadline):
            raise ProviderFailure('TIMEOUT')
        adapters['alternate'].wait = fail
        self.assertEqual(executor.run((SOURCE,))[0].status, 'UNRESOLVED')
        self.assertEqual(executor.run((SOURCE,))[0].status, 'UNRESOLVED')
        self.assertEqual(adapters['alternate'].calls, 1)
        self.assertEqual(ledger.read_comparison(SOURCE)['decision'], 'PENDING_UNKNOWN')
        executor.close()
        resumed, ledger, fresh = self.open()
        self.assertEqual(resumed.run((SOURCE,))[0].status, 'UNRESOLVED')
        self.assertEqual(sum(a.calls for a in fresh.values()), 0)
        self.assertEqual(ledger.counts(), (2, 0))

    def crash_reopen(self, mode):
        script = (
            'import os,sys\n'
            'from pathlib import Path\n'
            'sys.path.insert(0,"tests")\n'
            'from test_local_mt_alternate_comparison import AlternateTests, SOURCE\n'
            't=AlternateTests(); t.path=Path(sys.argv[1]); e,l,a=t.open()\n'
            'save=l.save_comparison\n'
            'def crash(*args,**kwargs):\n'
            '    if sys.argv[2]=="before":\n'
            '        authorize=kwargs["authorize"]\n'
            '        def decision():\n'
            '            assert authorize()\n'
            '            os._exit(7)\n'
            '        kwargs["authorize"]=decision\n'
            '    assert save(*args,**kwargs)\n'
            '    os._exit(7)\n'
            'l.save_comparison=crash\n'
            'e.run((SOURCE,))\n'
        )
        result = subprocess.run([sys.executable, '-c', script, str(self.path), mode],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 7, result.stderr.decode(errors='replace'))
        executor, ledger, adapters = self.open()
        restored = executor.run((SOURCE,))[0]
        self.assertEqual((restored.status, restored.candidate.text), ('UNRESOLVED', BAD))
        self.assertEqual(sum(a.calls for a in adapters.values()), 0)
        self.assertEqual(ledger.counts(), (2, 0))
        evidence = ledger.read_comparison(SOURCE)
        self.assertEqual(evidence['decision'], 'PENDING_UNKNOWN' if mode == 'before' else 'UNRESOLVED')

    def test_abrupt_exit_before_comparison_commit(self):
        self.crash_reopen('before')

    def test_abrupt_exit_after_comparison_commit(self):
        self.crash_reopen('after')
