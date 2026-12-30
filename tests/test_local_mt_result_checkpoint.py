from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from tools.local_mt_attempt_ledger import AttemptLedger, ReservationDenied


@dataclass(frozen=True)
class ResultCheckpointSource:
    id: str = 's'
    source: str = 'source X'
    start_ms: int = 0
    end_ms: int = 100
    protected: tuple = ('X',)


def open_ledger(path):
    return AttemptLedger(path, job='job', pair=('en', 'ru'), policy_version='test-v1',
                         max_calls=5, max_online_chars=100, expires_at=4102444800,
                         models={'local': ('local', 'rev', 'a' * 64),
                                 'online': ('online', 'unknown', 'unknown')})


class ResultCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.s = ResultCheckpointSource()
        self.ledger = open_ledger(self.path)
        self.ledger.bind(self.s)

    def test_accepted_checkpoint_reopens_with_receipt_and_blocks_new_attempt(self):
        receipt = self.ledger.reserve(self.s, 'online', 'online', 3, 'session')
        self.ledger.save_checkpoint(self.s, 'DRAFT', 'translation X', receipt, ('TIMEOUT',))
        self.ledger.save_checkpoint(self.s, 'ACCEPTED', 'translation X', receipt, ('TIMEOUT',))
        reopened = open_ledger(self.path)
        result = reopened.read_checkpoint(self.s)
        self.assertEqual((result.status, result.text, result.receipt, result.failures),
                         ('ACCEPTED', 'translation X', receipt, ('TIMEOUT',)))
        self.assertEqual(reopened.counts(), (1, 8))
        with self.assertRaisesRegex(ReservationDenied, 'RESULT_CHECKPOINT'):
            reopened.reserve(self.s, 'local', 'local', 0, 'new')

    def test_manual_wins_and_cannot_be_overwritten_by_stale_acceptance(self):
        receipt = self.ledger.reserve(self.s, 'local', 'local', 0, 'session')
        self.ledger.save_checkpoint(self.s, 'DRAFT', 'translation X', receipt, ())
        self.ledger.save_checkpoint(self.s, 'ACCEPTED', 'translation X', receipt, ())
        reopened = open_ledger(self.path)
        reopened.save_checkpoint(self.s, 'MANUAL', 'manual X', None, ())
        with self.assertRaisesRegex(ValueError, 'Acceptance requires'):
            self.ledger.save_checkpoint(self.s, 'ACCEPTED', 'translation X', receipt, ())
        self.assertEqual(self.ledger.read_checkpoint(self.s).text, 'manual X')
        self.assertIsNone(self.ledger.read_checkpoint(self.s).receipt)

    def test_reject_foreign_receipt_and_changed_source(self):
        receipt = self.ledger.reserve(self.s, 'local', 'local', 0, 'session')
        other = replace(self.s, id='other')
        self.ledger.bind(other)
        for row, proof in ((other, receipt), (self.s, replace(receipt, model_revision='wrong')),
                           (self.s, None), (replace(self.s, source='changed X'), receipt)):
            with self.subTest(row=row, proof=proof), self.assertRaises(ValueError):
                self.ledger.save_checkpoint(row, 'ACCEPTED', 'translation X', proof, ())
        self.assertIsNone(self.ledger.read_checkpoint(self.s))
        self.assertIsNone(self.ledger.read_checkpoint(other))

    def test_corrupt_checkpoint_fails_closed(self):
        self.ledger.save_checkpoint(self.s, 'MANUAL', 'manual X', None, ())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE result_checkpoints SET text='corrupted'")
        with self.assertRaises(ValueError):
            open_ledger(self.path).read_checkpoint(self.s)

    def test_manual_commit_survives_abrupt_process_exit(self):
        root = str(Path(__file__).resolve().parents[1])
        script = ('import os,sys,runpy; m=runpy.run_path("tests/test_local_mt_result_checkpoint.py"); '
                  'l=m["open_ledger"](sys.argv[1]); '
                  'l.save_checkpoint(m["ResultCheckpointSource"](),"MANUAL","manual X",None,()); os._exit(7)')
        run = subprocess.run([sys.executable, '-c', script, str(self.path)], cwd=root, capture_output=True)
        self.assertEqual(run.returncode, 7, run.stderr.decode(errors='replace'))
        self.assertEqual(open_ledger(self.path).read_checkpoint(self.s).text, 'manual X')

    def test_empty_accepted_has_no_fabricated_receipt(self):
        row = replace(self.s, id='empty', source=' ', protected=())
        self.ledger.bind(row)
        self.ledger.save_checkpoint(row, 'DRAFT', '', None, ())
        self.ledger.save_checkpoint(row, 'ACCEPTED', '', None, ())
        result = open_ledger(self.path).read_checkpoint(row)
        self.assertEqual((result.text, result.receipt), ('', None))
        self.assertEqual(self.ledger.counts(), (0, 0))

    def test_draft_reopens_and_acceptance_requires_exact_payload(self):
        receipt = self.ledger.reserve(self.s, 'local', 'local', 0, 'old')
        self.ledger.save_checkpoint(self.s, 'DRAFT', 'draft X', receipt, ())
        reopened = open_ledger(self.path)
        self.assertEqual(reopened.read_checkpoint(self.s).status, 'DRAFT')
        with self.assertRaisesRegex(ValueError, 'Acceptance requires'):
            reopened.save_checkpoint(self.s, 'ACCEPTED', 'different X', receipt, ())
        reopened.save_checkpoint(self.s, 'ACCEPTED', 'draft X', receipt, ())
        self.assertEqual(reopened.read_checkpoint(self.s).status, 'ACCEPTED')

    def test_receipt_corruption_is_detected(self):
        receipt = self.ledger.reserve(self.s, 'local', 'local', 0, 'old')
        self.ledger.save_checkpoint(self.s, 'DRAFT', 'draft X', receipt, ())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE attempts SET generation=123')
        with self.assertRaisesRegex(ValueError, 'integrity mismatch'):
            open_ledger(self.path).read_checkpoint(self.s)

    def test_previous_attempt_is_bound_to_session(self):
        self.assertFalse(self.ledger.has_previous_attempt(self.s, 'new'))
        self.ledger.reserve(self.s, 'local', 'local', 0, 'old')
        reopened = open_ledger(self.path)
        self.assertTrue(reopened.has_previous_attempt(self.s, 'new'))
        self.assertFalse(reopened.has_previous_attempt(self.s, 'old'))
