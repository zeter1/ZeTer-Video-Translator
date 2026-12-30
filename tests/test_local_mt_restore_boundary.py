"""Native SQLite restore boundary: no guard lock during checkpoint reads."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import sqlite3
import unittest

from tools.local_mt_dispatch_guard import DispatchGuard, Draft
from tools.local_mt_attempt_ledger import AttemptLedger


class RestoreBoundaryTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.s = SimpleNamespace(id='s', source='source X', start_ms=0,
                                 end_ms=100, protected=('X',))
        self.ledger = self.reopen()
        self.ledger.bind(self.s)
        self.receipt = self.ledger.reserve(self.s, 'local', 'local', 0, 'old')
        self.ledger.save_checkpoint(self.s, 'DRAFT', 'draft X', self.receipt, ())
        self.guard = DispatchGuard(persist=self.persist)
        self.guard.bind('s', 'identity')

    def reopen(self):
        return AttemptLedger(self.path, job='job', pair=('en', 'ru'),
                             policy_version='test-v1', max_calls=5,
                             max_online_chars=100, expires_at=4102444800,
                             models={'local': ('local', 'rev', 'a' * 64)})

    def persist(self, key, identity, draft):
        self.assertEqual((key, identity), ('s', 'identity'))
        self.ledger.save_checkpoint(self.s, draft.status, draft.text, None, ())

    def load(self):
        stored = self.ledger.read_checkpoint(self.s)
        return Draft(stored.text, None, 0, stored.status)

    def race(self, action):
        loaded, release, completed = Event(), Event(), Event()
        errors = []

        def loader():
            draft = self.load()
            loaded.set()
            if not release.wait(5):
                raise AssertionError('restore release timed out')
            return draft

        def run(fn):
            try:
                fn()
            except BaseException as exc:
                errors.append(exc)

        def mutate():
            try:
                action()
            finally:
                completed.set()

        reader = Thread(target=run, args=(lambda: self.guard.restore('s', loader),))
        writer = Thread(target=run, args=(mutate,))
        reader.start()
        writer_started = False
        try:
            self.assertTrue(loaded.wait(5))
            writer.start()
            writer_started = True
            responsive = completed.wait(1)
        finally:
            release.set()
            reader.join(6)
            if writer_started:
                writer.join(6)
        self.assertFalse(reader.is_alive() or writer.is_alive())
        if errors:
            raise errors[0]
        self.assertTrue(responsive, 'checkpoint read held dispatch guard lock')

    def test_cancel_during_restore_discards_stale_read_but_keeps_sqlite(self):
        self.race(self.guard.cancel)
        self.assertTrue(self.guard.is_cancelled())
        self.assertIsNone(self.guard.read('s'))
        self.assertEqual(self.reopen().read_checkpoint(self.s).text, 'draft X')

    def test_manual_edit_during_restore_wins_in_memory_and_after_restart(self):
        self.race(lambda: self.guard.protect('s', 'manual X', 'MANUAL'))
        self.assertEqual(self.guard.read('s').text, 'manual X')
        stored = self.reopen().read_checkpoint(self.s)
        self.assertEqual((stored.status, stored.text), ('MANUAL', 'manual X'))

    def test_no_dispatch_during_restore_and_policy_change_remains_responsive(self):
        calls = []
        def change():
            self.guard.set_allowed(frozenset({'google'}))
            self.guard.set_allowed(frozenset())
            result = self.guard.start(self.guard.prepare('s'), None,
                                      lambda: calls.append('send'))
            self.assertIsNone(result)
        self.race(change)
        self.assertEqual(calls, [])
        self.assertEqual(self.guard.read('s').text, 'draft X')

    def test_failed_restore_does_not_leave_pending_marker(self):
        def broken():
            raise ValueError('bad checkpoint')
        with self.assertRaisesRegex(ValueError, 'bad checkpoint'):
            self.guard.restore('s', broken)
        self.guard.restore('s', self.load)
        self.assertEqual(self.guard.read('s').text, 'draft X')

    def test_cancel_during_real_sqlite_writer_contention(self):
        entered, cancelled = Event(), Event()
        errors = []

        def load():
            entered.set()
            return self.load()

        def run():
            try:
                self.guard.restore('s', load)
            except BaseException as exc:
                errors.append(exc)

        def cancel():
            self.guard.cancel()
            cancelled.set()

        db = sqlite3.connect(self.path, isolation_level=None)
        reader, writer = Thread(target=run, daemon=True), Thread(target=cancel, daemon=True)
        started = False
        try:
            db.execute('BEGIN IMMEDIATE')
            reader.start()
            self.assertTrue(entered.wait(3))
            self.assertTrue(reader.is_alive())
            writer.start()
            started = True
            responsive = cancelled.wait(1)
            self.assertTrue(reader.is_alive(), 'SQLite read unexpectedly finished under writer lock')
        finally:
            db.rollback()
            db.close()
            reader.join(6)
            if started:
                writer.join(6)
        self.assertFalse(reader.is_alive() or writer.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(responsive, 'cancel blocked behind SQLite writer contention')
        self.assertIsNone(self.guard.read('s'))
        self.assertEqual(self.reopen().read_checkpoint(self.s).text, 'draft X')
