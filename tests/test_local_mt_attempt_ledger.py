from dataclasses import dataclass, replace
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tools.local_mt_attempt_ledger import AttemptLedger, ReservationDenied


@dataclass(frozen=True)
class Source:
    id: str = 's'
    source: str = 'source X'
    start_ms: int = 0
    end_ms: int = 100
    protected: tuple = ('X',)


def open_ledger(path, **changes):
    config = dict(job='job', pair=('en', 'ru'), policy_version='test-v1', max_calls=2,
                  max_online_chars=8, expires_at=4102444800,
                  models={'local': ('local', 'rev', 'a' * 64), 'online': ('online', 'unknown', 'unknown')})
    return AttemptLedger(path, **(config | changes))


class AttemptLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.s = Source()
        self.ledger = open_ledger(self.path)
        self.ledger.bind(self.s)

    def test_pinned_job_and_limits_cannot_change(self):
        for changes in (dict(job='other'), dict(pair=('en', 'de')), dict(max_calls=9),
                        dict(policy_version='other'), dict(expires_at=4102444801)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                open_ledger(self.path, **changes)
        with self.assertRaises(ValueError):
            self.ledger.check_executor(('en', 'ru'), 9, 8)

    def test_restored_reservation_keeps_provenance_and_budget(self):
        a = self.ledger.reserve(self.s, 'online', 'online', 1, 'session-a')
        self.assertEqual((a.job, a.pair, a.policy_version, a.generation, a.model_revision),
                         ('job', ('en', 'ru'), 'test-v1', 1, 'unknown'))
        other = open_ledger(self.path)
        self.assertEqual(other.counts(), (1, 8))
        self.assertEqual(other.read_receipt(a.attempt_id), a)
        self.assertIsNone(other.read_receipt('unknown'))
        with self.assertRaisesRegex(ReservationDenied, 'DUPLICATE_ATTEMPT'):
            other.reserve(self.s, 'online', 'online', 2, 'session-b')
        b = other.reserve(self.s, 'local', 'local', 0, 'session-b')
        self.assertNotEqual(a.attempt_id, b.attempt_id)
        self.assertEqual((b.calls, b.online_chars, b.model_sha256), (2, 8, 'a' * 64))
        row = replace(self.s, id='other')
        other.bind(row)
        with self.assertRaisesRegex(ReservationDenied, 'CALL_BUDGET'):
            other.reserve(row, 'local', 'local', 0, 'session-b')

    def test_budget_and_binding_fail_before_reservation(self):
        with self.assertRaises(ValueError):
            self.ledger.reserve(replace(self.s, source='changed'), 'local', 'local', 0, 's')
        for changed in (replace(self.s, end_ms=101), replace(self.s, protected=()), replace(self.s, source='changed')):
            with self.assertRaises(ValueError):
                self.ledger.bind(changed)
        with self.assertRaisesRegex(ReservationDenied, 'UNPINNED_MODEL'):
            self.ledger.reserve(self.s, 'local', 'online', 0, 's')
        self.ledger.reserve(self.s, 'online', 'online', 1, 's')
        row = replace(self.s, id='other')
        self.ledger.bind(row)
        with self.assertRaisesRegex(ReservationDenied, 'ONLINE_CHAR_BUDGET'):
            self.ledger.reserve(row, 'online', 'online', 1, 's')
        self.assertEqual(self.ledger.counts(), (1, 8))

    def test_expired_persisted_deadline(self):
        other = open_ledger(Path(self.tmp.name) / 'expired.sqlite', expires_at=1)
        other.bind(self.s)
        self.assertTrue(other.expired())
        with self.assertRaisesRegex(ReservationDenied, 'DEADLINE'):
            other.reserve(self.s, 'local', 'local', 0, 's')
        self.assertEqual(other.counts(), (0, 0))

    def test_clock_rollback_reopen_is_sticky_and_cannot_charge(self):
        path = Path(self.tmp.name) / 'rollback.sqlite'
        with patch('tools.local_mt_durable_clock.time.time', return_value=100) as wall:
            first = open_ledger(path, expires_at=120)
            first.bind(self.s)
            wall.return_value = 110
            first.reserve(self.s, 'local', 'local', 0, 'old')
            row = replace(self.s, id='other')
            first.bind(row)
            wall.return_value = 109
            second = open_ledger(path, expires_at=120)
            self.assertTrue(second.expired())
            with self.assertRaisesRegex(ReservationDenied, 'CLOCK_ROLLBACK'):
                second.reserve(row, 'local', 'local', 0, 'new')
            wall.return_value = 111
            third = open_ledger(path, expires_at=120)
            self.assertTrue(third.expired())
            self.assertEqual(third.counts(), (1, 0))

    def test_poll_clock_expiry_commits_at_checkpoint_boundary(self):
        path = Path(self.tmp.name) / 'poll-expiry.sqlite'
        with patch('tools.local_mt_durable_clock.time.time', return_value=100) as wall:
            ledger = open_ledger(path, expires_at=120)
            ledger.bind(self.s)
            wall.return_value = 120
            self.assertTrue(ledger.expired())
            wall.return_value = 105
            self.assertEqual(ledger.checkpoint_clock(), 'DEADLINE')
            restored = open_ledger(path, expires_at=120)
            self.assertTrue(restored.expired())
            with self.assertRaisesRegex(ReservationDenied, 'DEADLINE'):
                restored.reserve(self.s, 'local', 'local', 0, 'new')
            self.assertEqual(restored.counts(), (0, 0))

    def test_abrupt_exit_after_reservation_does_not_refund(self):
        root = str(Path(__file__).resolve().parents[1])
        script = ('import os,sys,runpy; m=runpy.run_path("tests/test_local_mt_attempt_ledger.py"); '
                  'l=m["open_ledger"](sys.argv[1]); '
                  'l.reserve(m["Source"](),"online","online",1,"child"); os._exit(7)')
        run = subprocess.run([sys.executable, '-c', script, str(self.path)], cwd=root, capture_output=True)
        self.assertEqual(run.returncode, 7, run.stderr.decode(errors='replace'))
        restored = open_ledger(self.path)
        self.assertEqual(restored.counts(), (1, 8))
        with self.assertRaisesRegex(ReservationDenied, 'DUPLICATE_ATTEMPT'):
            restored.reserve(self.s, 'online', 'online', 1, 'new')

    def test_concurrent_reservations_cannot_overspend(self):
        path = Path(self.tmp.name) / 'concurrent.sqlite'
        a, b = [open_ledger(path, max_calls=1) for _ in range(2)]
        rows = (self.s, replace(self.s, id='other'))
        for row in rows:
            a.bind(row)
        barrier = threading.Barrier(2)
        results = []
        def work(ledger, row):
            try:
                barrier.wait(3)
                ledger.reserve(row, 'local', 'local', 0, row.id)
                results.append('RESERVED')
            except ReservationDenied as exc:
                results.append(str(exc))
        threads = [threading.Thread(target=work, args=(ledger, row)) for ledger, row in zip((a, b), rows)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
            self.assertFalse(t.is_alive())
        self.assertCountEqual(results, ['RESERVED', 'CALL_BUDGET'])
        self.assertEqual(a.counts(), (1, 0))
