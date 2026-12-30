"""Synthetic provenance contract, not live inference evidence."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from test_local_mt_candidate_comparison import BAD, GOOD, PAIR, SOURCE
from tools.local_mt_attempt_ledger import AttemptLedger, ReservationDenied
from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot
from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy
from tools.local_mt_contracts import Candidate
from tools.local_mt_provenance import RuntimeProvenance, ProvenancedCandidate


def proof(provider='primary', **changes):
    values = dict(model_id=provider, model_revision='r',
                  model_sha256=('a' if provider == 'primary' else 'b') * 64,
                  runtime_id='synthetic', runtime_version='1', adapter_version='fixture-1',
                  context_version='ctx-1', context_sha256='c'*64,
                  glossary_version='glossary-1', glossary_sha256='d'*64,
                  decoding_version='decode-1', decoding_sha256='e'*64)
    return RuntimeProvenance(**(values | changes))


class PinnedAdapter:
    def __init__(self, planned, text, observed=None):
        self.planned, self.text, self.observed = planned, text, observed
        self.calls = 0

    def prepare_provenance(self, row):
        return self.planned

    def initiate_pinned(self, row, deadline, pinned):
        if pinned != self.planned:
            raise AssertionError('not the planned request')
        self.calls += 1
        return row, pinned

    def wait_pinned(self, handle, deadline):
        row, pinned = handle
        return ProvenancedCandidate(Candidate(row.id, row.source, row.start_ms,
                                              row.end_ms, self.text),
                                    self.observed if self.observed is not None else pinned)


class RuntimeProvenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ledger.sqlite'
        self.models = {'primary': ('local', 'r', 'a'*64),
                       'alternate': ('local', 'r', 'b'*64)}

    def ledger(self, *, version=2):
        return AttemptLedger(self.path, job='provenance', pair=PAIR, policy_version='test',
                             max_calls=5, max_online_chars=1000, expires_at=4102444800,
                             models=self.models, provenance_version=version)

    def executor(self, ledger, adapters):
        inventory = tuple(InventoryEntry(p, m[0], frozenset({PAIR}), True, True, True, 1, 0)
                          for p, m in self.models.items())
        executor = AutoExecutor(PAIR, lambda: Snapshot(
            inventory, RoutePolicy(False, frozenset(), 10, 0),
            {'primary': 0, 'alternate': 1}, 0), adapters, Budget(5, 1000, 10),
            lambda: 0, lambda: False, explicit_consent=True, attempt_ledger=ledger)
        self.addCleanup(executor.close)
        return executor

    def test_exact_pinned_provenance_reopens_with_result(self):
        ledger = self.ledger()
        ledger.bind(SOURCE)
        p = proof()
        receipt = ledger.reserve(SOURCE, 'primary', 'local', 0, 'session', provenance=p)
        self.assertEqual(receipt.provenance, p)
        self.assertTrue(ledger.save_checkpoint(SOURCE, 'DRAFT', GOOD, receipt, ()))
        other = self.ledger()
        self.assertEqual(other.read_receipt(receipt.attempt_id), receipt)
        self.assertEqual(other.read_checkpoint(SOURCE).receipt.provenance, p)
        self.assertEqual(other.counts(), (1, 0))
        with self.assertRaises(ValueError):
            other.save_checkpoint(SOURCE, 'ACCEPTED', GOOD,
                                  replace(receipt, provenance=replace(p, adapter_version='changed')), ())

    def test_missing_or_unpinned_proof_denied_before_budget(self):
        ledger = self.ledger()
        ledger.bind(SOURCE)
        for p in (None, proof(model_sha256='b'*64), proof(model_revision='other')):
            with self.subTest(p=p), self.assertRaises(ReservationDenied):
                ledger.reserve(SOURCE, 'primary', 'local', 0, 'session', provenance=p)
        self.assertEqual(ledger.counts(), (0, 0))

    def test_explicit_unknown_is_not_invented_and_payload_is_bounded(self):
        p = proof(runtime_id=None, runtime_version=None, context_sha256=None)
        ledger = self.ledger()
        ledger.bind(SOURCE)
        receipt = ledger.reserve(SOURCE, 'primary', 'local', 0, 'session', provenance=p)
        self.assertEqual(self.ledger().read_receipt(receipt.attempt_id).provenance, p)
        for changes in (dict(version=True), dict(runtime_version='x'*257),
                        dict(context_sha256='bad'), dict(adapter_version='unknown'),
                        dict(model_id='bad\nname')):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                proof(**changes)

    def test_corrupted_payload_fails_closed_in_result_and_receipt(self):
        ledger = self.ledger()
        ledger.bind(SOURCE)
        receipt = ledger.reserve(SOURCE, 'primary', 'local', 0, 'session', provenance=proof())
        ledger.save_checkpoint(SOURCE, 'DRAFT', GOOD, receipt, ())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE attempt_provenance SET payload=replace(payload,'fixture-1','fixture-2')")
        with self.assertRaises(ValueError):
            self.ledger().read_receipt(receipt.attempt_id)
        with self.assertRaises(ValueError):
            self.ledger().read_checkpoint(SOURCE)

    def test_missing_proof_cannot_reopen_as_legacy(self):
        ledger = self.ledger()
        ledger.bind(SOURCE)
        ledger.reserve(SOURCE, 'primary', 'local', 0, 'session', provenance=proof())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DELETE FROM attempt_provenance')
        with self.assertRaises(ValueError):
            self.ledger()
        with self.assertRaises(ValueError):
            self.ledger(version=1)

    def test_legacy_digest_and_protected_manual_are_unchanged(self):
        ledger = self.ledger(version=1)
        ledger.bind(SOURCE)
        receipt = ledger.reserve(SOURCE, 'primary', 'local', 0, 'session')
        ledger.save_checkpoint(SOURCE, 'DRAFT', GOOD, receipt, ())
        from dataclasses import asdict
        prior_receipt = asdict(receipt)
        self.assertIsNone(prior_receipt.pop('provenance'))
        encode = lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        old_digest = sha256(encode([SOURCE.id, ledger._identity(SOURCE), 1, 'DRAFT',
                                    GOOD, prior_receipt, '[]']).encode('utf-8')).hexdigest()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT digest FROM result_checkpoints').fetchone()[0],
                             old_digest)
        with self.assertRaises(ValueError):
            self.ledger()
        reopened = self.ledger(version=1)
        self.assertIsNone(reopened.read_checkpoint(SOURCE).receipt.provenance)
        reopened.save_checkpoint(SOURCE, 'MANUAL', GOOD, None, ())
        self.assertEqual(self.ledger(version=1).read_checkpoint(SOURCE).status, 'MANUAL')

    def test_executor_checks_result_provenance_and_does_not_publish_mismatch(self):
        ledger = self.ledger()
        adapter = PinnedAdapter(proof(), GOOD, replace(proof(), decoding_sha256='f'*64))
        executor = self.executor(ledger, {'primary': adapter})
        result = executor.run((SOURCE,))[0]
        self.assertEqual(result.status, 'BLOCKED')
        self.assertIn('PROVENANCE_CHANGED', result.failures)
        self.assertEqual(adapter.calls, 1)
        self.assertEqual(ledger.counts(), (1, 0))
        self.assertIsNone(ledger.read_checkpoint(SOURCE))
        executor.close()
        fresh = PinnedAdapter(proof(), GOOD)
        resumed = self.executor(self.ledger(), {'primary': fresh})
        self.assertEqual(resumed.run((SOURCE,))[0].status, 'UNRESOLVED')
        self.assertEqual(fresh.calls, 0)

    def test_executor_comparison_pins_both_requests_and_reopens(self):
        ledger = self.ledger()
        primary, alternate = PinnedAdapter(proof(), BAD), PinnedAdapter(proof('alternate'), GOOD)
        executor = self.executor(ledger, {'primary': primary, 'alternate': alternate})
        result = executor.run((SOURCE,))[0]
        self.assertEqual(result.status, 'UNRESOLVED')
        self.assertEqual(result.receipt.provenance, proof())
        self.assertEqual([primary.calls, alternate.calls], [1, 1])
        evidence = ledger.read_comparison(SOURCE)
        self.assertFalse(evidence['semantic_verified'])
        self.assertEqual(ledger.read_receipt(evidence['alternate_attempt']).provenance,
                         proof('alternate'))
        executor.close()
        other = self.ledger()
        self.assertEqual(other.read_comparison(SOURCE), evidence)
        self.assertEqual(other.read_checkpoint(SOURCE).text, BAD)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE attempt_provenance SET digest='bad' WHERE attempt_id=?",
                       (evidence['alternate_attempt'],))
        with self.assertRaises(ValueError):
            other.read_comparison(SOURCE)

    def test_legacy_adapter_cannot_send_in_versioned_scope(self):
        from test_local_mt_candidate_comparison import Adapter
        ledger = self.ledger()
        adapter = Adapter(GOOD)
        executor = self.executor(ledger, {'primary': adapter})
        result = executor.run((SOURCE,))[0]
        self.assertEqual(result.status, 'BLOCKED')
        self.assertIn('PROVENANCE_UNAVAILABLE', result.failures)
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(ledger.counts(), (0, 0))

    def test_explicit_fake_online_unknown_identity_respects_consent(self):
        self.models['primary'] = ('online', 'unknown', 'unknown')
        ledger = self.ledger()
        p = proof(model_id=None, model_revision=None, model_sha256=None,
                  runtime_id=None, runtime_version=None)
        adapter = PinnedAdapter(p, GOOD)
        executor = self.executor(ledger, {'primary': adapter})
        self.assertEqual(executor.run((SOURCE,))[0].status, 'BLOCKED')
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(ledger.counts(), (0, 0))
        executor.set_allowed(frozenset({'primary'}))
        result = executor.run((SOURCE,))[0]
        self.assertEqual(result.status, 'STRUCTURAL_PASS')
        self.assertEqual(result.receipt.provenance, p)
        self.assertEqual(ledger.counts(), (1, len(SOURCE.source)))
        self.assertEqual(self.ledger().read_receipt(result.receipt.attempt_id).provenance, p)

    def test_alternate_mismatched_runtime_remains_pending_and_is_not_replayed(self):
        ledger = self.ledger()
        primary = PinnedAdapter(proof(), BAD)
        p = proof('alternate')
        other = PinnedAdapter(p, GOOD, replace(p, runtime_version='changed'))
        executor = self.executor(ledger, {'primary': primary, 'alternate': other})
        self.assertEqual(executor.run((SOURCE,))[0].status, 'UNRESOLVED')
        evidence = ledger.read_comparison(SOURCE)
        self.assertEqual(evidence['decision'], 'PENDING_UNKNOWN')
        self.assertEqual(ledger.counts(), (2, 0))
        executor.close()
        fresh = PinnedAdapter(p, GOOD)
        reopened = self.ledger()
        resumed = self.executor(reopened, {'alternate': fresh})
        self.assertEqual(resumed.run((SOURCE,))[0].status, 'UNRESOLVED')
        self.assertEqual(fresh.calls, 0)
        self.assertEqual(reopened.read_comparison(SOURCE), evidence)

    def test_process_exit_after_pinned_reservation_preserves_receipt_and_charge(self):
        import subprocess
        import sys
        script = (
            "import os,sys; sys.path.insert(0,'tests'); "
            "from test_local_mt_runtime_provenance import proof, PAIR, SOURCE; "
            "from tools.local_mt_attempt_ledger import AttemptLedger; "
            "l=AttemptLedger(sys.argv[1],job='provenance',pair=PAIR,policy_version='test',"
            "max_calls=5,max_online_chars=1000,expires_at=4102444800,"
            "models={'primary':('local','r','a'*64),'alternate':('local','r','b'*64)},"
            "provenance_version=2); l.bind(SOURCE); "
            "l.reserve(SOURCE,'primary','local',0,'child',provenance=proof()); os._exit(7)")
        run = subprocess.run([sys.executable, '-c', script, str(self.path)],
                             cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 7, run.stderr.decode(errors='replace'))
        ledger = self.ledger()
        with closing(sqlite3.connect(self.path)) as db:
            attempt = db.execute('SELECT attempt_id FROM attempts').fetchone()[0]
        self.assertEqual(ledger.read_receipt(attempt).provenance, proof())
        self.assertEqual(ledger.counts(), (1, 0))
        adapter = PinnedAdapter(proof(), GOOD)
        self.assertEqual(self.executor(ledger, {'primary': adapter}).run((SOURCE,))[0].status,
                         'UNRESOLVED')
        self.assertEqual(adapter.calls, 0)

    def test_legacy_comparison_digest_is_byte_compatible(self):
        from dataclasses import asdict
        from test_local_mt_candidate_comparison import Adapter
        ledger = self.ledger(version=1)
        executor = self.executor(ledger, {'primary': Adapter(BAD), 'alternate': Adapter(GOOD)})
        self.assertEqual(executor.run((SOURCE,))[0].status, 'UNRESOLVED')
        with closing(sqlite3.connect(self.path)) as db:
            base, alt, base_digest, payload, stored = db.execute(
                'SELECT baseline_attempt,alternate_attempt,baseline_digest,evidence,digest '
                'FROM candidate_comparisons').fetchone()
        receipts = [asdict(ledger.read_receipt(a)) for a in (base, alt)]
        for row in receipts:
            self.assertIsNone(row.pop('provenance'))
        encoded = json.dumps([1, SOURCE.id, ledger._identity(SOURCE), base_digest,
                              *receipts, payload], ensure_ascii=False, sort_keys=True,
                             separators=(',', ':')).encode('utf-8')
        self.assertEqual(sha256(encoded).hexdigest(), stored)
        self.assertEqual(self.ledger(version=1).read_comparison(SOURCE)['decision'], 'UNRESOLVED')
