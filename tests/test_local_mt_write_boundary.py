"""Native write boundary: consent/cancel before authorization veto durable writes."""
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest

from tools.local_mt_auto_executor import AutoExecutor, Budget, Result, _candidate, _identity
from tools.local_mt_contracts import Segment
from test_local_mt_result_checkpoint import open_ledger


class WriteBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.s = Segment('s', 'source X', 0, 100, ('X',))
        self.ledger = open_ledger(self.path)
        self.ledger.bind(self.s)
        self.executor = AutoExecutor(('en', 'ru'), lambda: None, {}, Budget(5, 100, 10),
                                     lambda: 0, lambda: False, explicit_consent=True,
                                     attempt_ledger=self.ledger)
        self.addCleanup(self.executor.close)
        self.guard = self.executor._guard
        self.guard.bind('s', _identity(self.s))
        self.executor.set_allowed(frozenset({'online'}))
        self.ticket, _ = self.guard.start(self.guard.prepare('s'), 'online', lambda: None)
        epoch = self.ticket.stamp.generation
        receipt = self.ledger.reserve(self.s, 'online', 'online', epoch, self.executor._session)
        self.result = Result('STRUCTURAL_PASS', 'online', _candidate(self.s, 'draft X'),
                             (), 'online', epoch, receipt)

    def publish(self):
        return self.guard.publish(self.ticket, 'draft X', payload=self.result)

    def reopen(self):
        return open_ledger(self.path).read_checkpoint(self.s)

    def race(self, write, action, *, after_decision=False):
        entered, release, done = Event(), Event(), Event()
        values, errors = [], []
        save = self.ledger.save_checkpoint

        def hooked(*args, **kwargs):
            if after_decision:
                authorize = kwargs['authorize']
                def decide():
                    allowed = authorize()
                    entered.set()
                    if not release.wait(5):
                        raise AssertionError('decision not released')
                    return allowed
                kwargs['authorize'] = decide
            else:
                entered.set()
            return save(*args, **kwargs)

        def writer():
            try:
                values.append(write())
            except BaseException as exc:
                errors.append(exc)

        def control():
            try:
                action()
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()

        self.ledger.save_checkpoint = hooked
        db = sqlite3.connect(self.path, isolation_level=None)
        a, b = Thread(target=writer, daemon=True), Thread(target=control, daemon=True)
        started = False
        try:
            if not after_decision:
                db.execute('BEGIN IMMEDIATE')
            a.start()
            self.assertTrue(entered.wait(3), errors)
            b.start()
            started = True
            responsive = done.wait(1)
            self.assertTrue(a.is_alive(), 'write did not wait')
        finally:
            db.rollback()
            db.close()
            release.set()
            a.join(6)
            if started:
                b.join(6)
            self.ledger.save_checkpoint = save
        self.assertFalse(a.is_alive() or b.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(responsive, 'control waited behind SQLite write')
        return values[0]

    def test_cancel_before_write_authorization(self):
        self.assertFalse(self.race(self.publish, self.executor.cancel))
        self.assertIsNone(self.reopen())
        self.assertIsNone(self.guard.read('s'))
        self.assertEqual(self.ledger.counts(), (1, 8))

    def test_revoke_regrant_before_write_authorization(self):
        def revoke():
            self.executor.set_allowed(frozenset())
            self.executor.set_allowed(frozenset({'online'}))
            self.assertIsNone(self.guard.start(self.guard.prepare('s'), None, lambda: None))
        self.assertFalse(self.race(self.publish, revoke))
        self.assertIsNone(self.reopen())
        self.assertIsNone(self.guard.read('s'))

    def test_cancel_after_authorization_commits_consistently(self):
        self.assertTrue(self.race(self.publish, self.executor.cancel, after_decision=True))
        self.assertEqual(self.reopen().text, self.guard.read('s').text)

    def test_revoke_after_authorization_preserves_unresolved_draft(self):
        self.assertTrue(self.race(self.publish, lambda: self.executor.set_allowed(frozenset()),
                                  after_decision=True))
        self.assertEqual(self.guard.read('s').status, 'UNRESOLVED')
        self.assertEqual(self.reopen().status, 'DRAFT')

    def test_revoke_during_acceptance_keeps_saved_draft(self):
        self.assertTrue(self.publish())
        draft = self.guard.read('s')
        def accept():
            try:
                self.guard.protect('s', draft.text, 'ACCEPTED', expected=draft)
            except ValueError:
                return False
            return True
        self.assertFalse(self.race(accept, lambda: self.executor.set_allowed(frozenset())))
        self.assertEqual(self.reopen().status, 'DRAFT')
        self.assertEqual(self.guard.read('s').status, 'UNRESOLVED')

    def manual_race(self, after_decision):
        from time import monotonic
        entered, release = Event(), Event()
        values, errors = [], []
        save = self.ledger.save_checkpoint

        def hooked(*args, **kwargs):
            if args[1] == 'DRAFT':
                if after_decision:
                    authorize = kwargs['authorize']
                    def decide():
                        allowed = authorize()
                        entered.set()
                        if not release.wait(5):
                            raise AssertionError('decision not released')
                        return allowed
                    kwargs['authorize'] = decide
                else:
                    entered.set()
            return save(*args, **kwargs)

        def run(fn):
            try:
                values.append(fn())
            except BaseException as exc:
                errors.append(exc)

        self.ledger.save_checkpoint = hooked
        db = sqlite3.connect(self.path, isolation_level=None)
        a = Thread(target=run, args=(self.publish,), daemon=True)
        b = Thread(target=run, args=(lambda: self.executor.manual_edit(
            replace(self.s, manual_text='manual X')),), daemon=True)
        started = False
        try:
            if not after_decision:
                db.execute('BEGIN IMMEDIATE')
            a.start()
            self.assertTrue(entered.wait(3), errors)
            b.start()
            started = True
            limit = monotonic() + 2
            queued = False
            while monotonic() < limit:
                with self.guard._lock:
                    queued = 's' in self.guard._manual_waiters
                if queued:
                    break
                Event().wait(.01)
            self.assertTrue(queued, 'manual blocked before guard admission')
            self.assertIsNone(self.guard.start(self.guard.prepare('s'), None, lambda: None))
        finally:
            db.rollback()
            db.close()
            release.set()
            a.join(6)
            if started:
                b.join(6)
            self.ledger.save_checkpoint = save
        self.assertFalse(a.is_alive() or b.is_alive())
        self.assertEqual(errors, [])
        self.assertIn(after_decision, values)
        self.assertEqual(self.guard.read('s').status, 'MANUAL')
        self.assertEqual((self.reopen().status, self.reopen().text), ('MANUAL', 'manual X'))
        self.assertIsNone(self.reopen().receipt)
        self.assertEqual(self.ledger.counts(), (1, 8))
        self.assertIsNone(self.guard.start(self.guard.prepare('s'), None, lambda: None))

    def test_manual_vetoes_undecided_automatic_write(self):
        self.manual_race(False)

    def test_manual_overrides_authorized_automatic_write(self):
        self.manual_race(True)

    def test_deadline_observed_before_authorization(self):
        def expire():
            self.executor.clock = lambda: 10
        self.assertFalse(self.race(self.publish, expire))
        self.assertIsNone(self.reopen())
        self.assertIsNone(self.guard.read('s'))
        self.assertEqual(self.ledger.counts(), (1, 8))

    def test_failure_after_authorization_rolls_back_and_releases_write_slot(self):
        save = self.ledger.save_checkpoint
        def hooked(*args, **kwargs):
            authorize = kwargs['authorize']
            def fail():
                self.assertTrue(authorize())
                raise OSError('injected failure before commit')
            kwargs['authorize'] = fail
            return save(*args, **kwargs)
        self.ledger.save_checkpoint = hooked
        try:
            with self.assertRaisesRegex(OSError, 'injected failure'):
                self.publish()
        finally:
            self.ledger.save_checkpoint = save
        self.assertIsNone(self.reopen())
        self.assertIsNone(self.guard.read('s'))
        self.assertEqual(self.ledger.counts(), (1, 8))
        manual = self.executor.manual_edit(replace(self.s, manual_text='manual X'))
        self.assertEqual(self.executor.read('s'), manual)
        self.assertEqual(self.reopen().text, 'manual X')

    def test_cancel_during_real_commit_reader_contention(self):
        from contextlib import closing
        save = self.ledger.save_checkpoint
        decided, done = Event(), Event()
        values, errors = [], []
        def hooked(*args, **kwargs):
            authorize = kwargs['authorize']
            def decision():
                result = authorize()
                decided.set()
                return result
            kwargs['authorize'] = decision
            return save(*args, **kwargs)
        def run():
            try:
                values.append(self.publish())
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()
        self.ledger.save_checkpoint = hooked
        worker = Thread(target=run, daemon=True)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM result_checkpoints').fetchall()
            worker.start()
            try:
                self.assertTrue(decided.wait(3), errors)
                self.assertFalse(done.wait(.15), 'commit did not wait for reader')
                self.executor.cancel()
                self.assertTrue(self.guard.is_cancelled())
            finally:
                reader.rollback()
                worker.join(6)
                self.ledger.save_checkpoint = save
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(values, [True])
        self.assertEqual(self.reopen().text, self.guard.read('s').text)

    def test_abrupt_exit_before_commit_rolls_back_staged_result(self):
        import subprocess
        import sys
        self.executor.close()
        # The child uses the same dedicated synthetic ledger only, not a second
        # executor. It exits after authorization and before SQLite commit.
        script = (
            'import os,sys,runpy; from contextlib import contextmanager\n'
            'm=runpy.run_path("tests/test_local_mt_result_checkpoint.py")\n'
            'l=m["open_ledger"](sys.argv[1]); s=m["ResultCheckpointSource"]()\n'
            'receipt=l.read_receipt(sys.argv[2]); tx=l._transaction\n'
            '@contextmanager\n'
            'def crash():\n'
            '    with tx() as db:\n'
            '        yield db\n'
            '        os._exit(7)\n'
            'l._transaction=crash\n'
            'l.save_checkpoint(s,"DRAFT","draft X",receipt,(),authorize=lambda: True)\n'
        )
        result = subprocess.run([sys.executable, '-c', script, str(self.path),
                                 self.result.receipt.attempt_id],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 7, result.stderr.decode(errors='replace'))
        self.assertIsNone(self.reopen())
        self.assertEqual(self.ledger.counts(), (1, 8))

    def test_authorized_acceptance_is_protected_after_revoke(self):
        self.assertTrue(self.publish())
        draft = self.guard.read('s')
        self.race(lambda: self.guard.protect('s', draft.text, 'ACCEPTED', expected=draft),
                  lambda: self.executor.set_allowed(frozenset()), after_decision=True)
        self.assertEqual(self.guard.read('s').status, 'ACCEPTED')
        self.assertEqual(self.reopen().status, 'ACCEPTED')
        self.assertIsNone(self.guard.start(self.guard.prepare('s'), None, lambda: None))

    def test_explicit_manual_write_survives_cancel(self):
        result = self.race(lambda: self.executor.manual_edit(
            replace(self.s, manual_text='manual X')), self.executor.cancel)
        self.assertEqual(self.executor.read('s'), result)
        self.assertEqual((self.reopen().status, self.reopen().text), ('MANUAL', 'manual X'))

    def test_previous_session_receipt_cannot_publish_new_draft(self):
        self.executor.close()
        other = AutoExecutor(('en', 'ru'), lambda: None, {}, Budget(5, 100, 10),
                             lambda: 0, lambda: False, explicit_consent=True,
                             attempt_ledger=self.ledger)
        self.addCleanup(other.close)
        other.set_allowed(frozenset({'online'}))
        other._guard.bind('s', _identity(self.s))
        ticket, _ = other._guard.start(other._guard.prepare('s'), 'online', lambda: None)
        with self.assertRaisesRegex(ValueError, 'current-session receipt'):
            other._guard.publish(ticket, 'draft X', payload=self.result)
        self.assertIsNone(other.read('s'))
        self.assertIsNone(self.reopen())
        self.assertEqual(self.ledger.counts(), (1, 8))

    def test_external_cancel_hook_vetoes_pending_draft(self):
        self.assertFalse(self.race(self.publish, lambda: setattr(self.executor, 'cancelled', lambda: True)))
        self.assertIsNone(self.reopen())
        self.assertIsNone(self.guard.read('s'))

    def test_real_commit_timeout_preserves_budget_and_releases_slot(self):
        from contextlib import closing
        save = self.ledger.save_checkpoint
        decided, done = Event(), Event()
        errors = []
        def hooked(*args, **kwargs):
            authorize = kwargs['authorize']
            def decision():
                result = authorize()
                decided.set()
                return result
            kwargs['authorize'] = decision
            return save(*args, **kwargs)
        def run():
            try:
                self.publish()
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()
        self.ledger.save_checkpoint = hooked
        worker = Thread(target=run, daemon=True)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM result_checkpoints').fetchall()
            worker.start()
            try:
                self.assertTrue(decided.wait(3), errors)
                self.assertTrue(done.wait(7), 'SQLite commit timeout was not bounded')
            finally:
                reader.rollback()
                worker.join(6)
                self.ledger.save_checkpoint = save
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], sqlite3.OperationalError)
        self.assertIsNone(self.guard.read('s'))
        self.assertIsNone(self.reopen())
        self.assertEqual(self.ledger.counts(), (1, 8))
        self.executor.manual_edit(replace(self.s, manual_text='manual X'))
        self.assertEqual(self.reopen().text, 'manual X')

    def test_crash_after_durable_commit_before_guard_adoption(self):
        import subprocess
        import sys
        path = self.path.with_name('after-commit.sqlite')
        script = (
            'import os,sys,runpy\n'
            'from tools.local_mt_auto_executor import AutoExecutor,Budget,Result,_identity,_candidate\n'
            'from tools.local_mt_contracts import Segment\n'
            'm=runpy.run_path("tests/test_local_mt_result_checkpoint.py")\n'
            'l=m["open_ledger"](sys.argv[1]); s=Segment("s","source X",0,100,("X",))\n'
            'l.bind(s); e=AutoExecutor(("en","ru"),lambda:None,{},Budget(5,100,10),lambda:0,'
            'lambda:False,explicit_consent=True,attempt_ledger=l)\n'
            'g=e._guard; g.bind(s.id,_identity(s)); e.set_allowed(frozenset({"online"}))\n'
            't,_=g.start(g.prepare(s.id),"online",lambda:None); epoch=t.stamp.generation\n'
            'r=l.reserve(s,"online","online",epoch,e._session); save=l.save_checkpoint\n'
            'def crash(*args,**kwargs):\n'
            '    assert save(*args,**kwargs) is True\n'
            '    os._exit(7)\n'
            'l.save_checkpoint=crash\n'
            'g.publish(t,"draft X",payload=Result("STRUCTURAL_PASS","online",_candidate(s,"draft X"),'
            '(),"online",epoch,r))\n'
        )
        result = subprocess.run([sys.executable, '-c', script, str(path)],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 7, result.stderr.decode(errors='replace'))
        ledger = open_ledger(path)
        self.assertEqual(ledger.read_checkpoint(self.s).status, 'DRAFT')
        other = AutoExecutor(('en', 'ru'), lambda: None, {}, Budget(5, 100, 10),
                             lambda: 0, lambda: False, explicit_consent=True,
                             attempt_ledger=ledger)
        self.addCleanup(other.close)
        other.set_allowed(frozenset({'online'}))
        restored = other.run((self.s,))[0]
        self.assertEqual((restored.status, restored.candidate.text), ('UNRESOLVED', 'draft X'))
        self.assertEqual(ledger.counts(), (1, 8))
