"""Scoped runtime authority exercised through the existing executor and guard."""
import threading
import tempfile
from pathlib import Path
import unittest
from dataclasses import replace
from unittest.mock import Mock

from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot
from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy
from tools.local_mt_contracts import Candidate, Segment
from tools.local_mt_fake_transport import BoundedFakeAdapter
from tools.local_mt_dispatch_guard import DispatchGuard, OnlineDispatch
from tools.local_mt_attempt_ledger import AttemptLedger
from videotranslator.translation.consent import ConsentScope, ConsentSnapshot, OnlineGrant

PAIR = ('en', 'ru')
PROVIDER = 'google-json-gtx'
TEXT = frozenset({'target_text'})
APPROVED = frozenset({PROVIDER})


class ScopedExecutorTests(unittest.TestCase):
    def setUp(self):
        self.row = Segment('s', 'source', 0, 100, ())
        self.online = InventoryEntry(PROVIDER, 'online', frozenset({PAIR}), False, False, True, 0, 0)
        self.local = replace(self.online, id='local', kind='local', installed=True, verified=True)
        self.fake = BoundedFakeAdapter(timeout_s=2)
        self.local_adapter = Mock()
        self.local_adapter.initiate.side_effect = lambda row, deadline: row
        self.local_adapter.wait.side_effect = lambda row, deadline: Candidate(
            row.id, row.source, row.start_ms, row.end_ms, 'local')
        self.executor = self.make()
        self.addCleanup(self.executor.close)

    def snapshot(self):
        return Snapshot((self.online, self.local), RoutePolicy(True, APPROVED, 10, 0),
                        {PROVIDER: 0, 'local': 1}, 900)

    def make(self, approved=APPROVED, online=None, ledger=None):
        return AutoExecutor(PAIR, self.snapshot,
                            {PROVIDER: self.fake if online is None else online,
                             'local': self.local_adapter},
                            Budget(5, 100, 10), lambda: 0, lambda: False,
                            explicit_consent=True, scoped_consent=True,
                            approved_providers=approved, trusted_local_providers=frozenset({'local'}),
                            attempt_ledger=ledger)

    def grant(self, *ops, executor=None, scope=None):
        executor = executor or self.executor
        scope = scope or executor.consent_scope
        return executor.set_scoped_consent(ConsentSnapshot(scope, frozenset(
            OnlineGrant(PROVIDER, op, TEXT if op in ('translate', 'repair') else frozenset())
            for op in ops)))

    def run_online(self, action=None):
        results, errors = [], []
        def run():
            try:
                results.extend(self.executor.run((self.row,)))
            except BaseException as exc:
                errors.append(exc)
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.assertTrue(self.fake.started.wait(1))
        handle = self.fake.active
        self.assertIsNotNone(handle)
        if action is not None:
            action()
        handle.feed(b'candidate')
        handle.finish()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(errors, errors)
        return results[0]

    def test_default_deny_stale_settings_and_legacy_grant(self):
        with self.assertRaises(PermissionError):
            self.executor.set_allowed(APPROVED)
        self.assertEqual(self.executor.run((self.row,))[0].provider, 'local')
        self.assertFalse(self.fake.started.is_set())

    def test_construct_probe_repair_do_not_grant_translate(self):
        self.grant('construct', 'probe', 'repair')
        self.assertEqual(self.executor.run((self.row,))[0].provider, 'local')
        self.assertFalse(self.fake.started.is_set())

    def test_positive_typed_fake_dispatch_and_accept(self):
        self.grant('translate')
        result = self.run_online()
        self.assertEqual((result.provider, result.candidate.text), (PROVIDER, 'candidate'))
        self.executor.accept(self.row.id, result)
        self.grant()
        self.assertEqual(self.executor.read('s').status, 'ACCEPTED')

    def test_revocation_regrant_invalidates_wait(self):
        self.grant('translate')
        def revoke():
            self.grant()
            self.grant('translate')
        result = self.run_online(revoke)
        self.assertEqual(result.provider, 'local')
        self.assertIsNone(self.fake.active)

    def test_stale_draft_cannot_be_accepted(self):
        self.grant('translate')
        result = self.run_online()
        self.grant()
        self.grant('translate')
        self.assertEqual(self.executor.read('s').status, 'UNRESOLVED')
        with self.assertRaises(ValueError):
            self.executor.accept('s', result)

    def test_other_job_and_unapproved_provider_are_denied(self):
        other = self.make()
        self.addCleanup(other.close)
        self.grant('translate', executor=other, scope=self.executor.consent_scope)
        self.assertEqual(other.run((self.row,))[0].provider, 'local')
        denied = self.make(approved=frozenset())
        self.addCleanup(denied.close)
        self.grant('translate', executor=denied)
        self.assertEqual(denied.run((self.row,))[0].provider, 'local')
        self.assertFalse(self.fake.started.is_set())

    def test_live_or_legacy_adapter_not_admitted(self):
        untrusted = Mock()
        other = self.make(online=untrusted)
        self.addCleanup(other.close)
        self.grant('translate', executor=other)
        self.assertEqual(other.run((self.row,))[0].provider, 'local')
        untrusted.initiate.assert_not_called()
        untrusted.wait.assert_not_called()

    def test_online_id_reclassified_local_does_not_invoke_adapter(self):
        untrusted = Mock()
        untrusted.initiate.side_effect = lambda row, deadline: row
        untrusted.wait.side_effect = lambda row, deadline: Candidate(
            row.id, row.source, row.start_ms, row.end_ms, 'unexpected')
        other = self.make(online=untrusted)
        self.addCleanup(other.close)
        self.online = replace(self.online, kind='local', installed=True, verified=True)
        self.assertEqual(other.run((self.row,))[0].provider, 'local')
        untrusted.initiate.assert_not_called()

    def test_scoped_registry_does_not_follow_replaced_mapping(self):
        replacement = Mock()
        replacement.initiate.side_effect = lambda row, deadline: row
        replacement.wait.side_effect = lambda row, deadline: Candidate(
            row.id, row.source, row.start_ms, row.end_ms, 'unexpected')
        self.executor.providers = {'local': replacement}
        self.assertEqual(self.executor.run((self.row,))[0].candidate.text, 'local')
        replacement.initiate.assert_not_called()

    def test_exact_dispatch_and_revoke_at_reservation(self):
        scope = self.executor.consent_scope
        guard = DispatchGuard(consent_scope=scope, approved_providers=APPROVED,
                              approved_dispatch_endpoints=frozenset({(PROVIDER, 'memory://bounded-fake')}))
        grant = ConsentSnapshot(scope, frozenset({OnlineGrant(PROVIDER, 'translate', TEXT)}))
        guard.set_scoped_consent(grant)
        admission = OnlineDispatch(scope, 'translate', TEXT, 'memory://bounded-fake')
        send = Mock()
        for bad in (None, replace(admission, endpoint='memory://other'),
                    replace(admission, operation='repair'),
                    replace(admission, data=frozenset({'target_text', 'neighbor_context'})),
                    replace(admission, scope=ConsentScope('translation_job', 'foreign'))):
            self.assertIsNone(guard.start(guard.prepare('s'), PROVIDER, send, admission=bad))
        def reserve(ticket):
            guard.set_scoped_consent(None)
            guard.set_scoped_consent(grant)
        self.assertIsNone(guard.start(guard.prepare('s'), PROVIDER, send,
                                     reserve=reserve, admission=admission))
        send.assert_not_called()
        ticket, _ = guard.start(guard.prepare('s'), PROVIDER, send, admission=admission)
        send.assert_called_once()
        self.assertTrue(guard.publish(ticket, 'candidate'))

    def durable(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'ledger.sqlite'
        def open_ledger():
            return AttemptLedger(path, job='scoped', pair=PAIR, policy_version='test',
                                 max_calls=5, max_online_chars=100, expires_at=4102444800,
                                 models={'local': ('local', 'r', 'a'*64),
                                         PROVIDER: ('online', 'unknown', 'unknown')})
        self.executor.close()
        ledger = open_ledger()
        self.executor = self.make(ledger=ledger)
        self.addCleanup(self.executor.close)
        return ledger, open_ledger

    def test_durable_online_draft_resume_does_not_inherit_grant_or_repeat(self):
        ledger, open_ledger = self.durable()
        self.grant('translate')
        result = self.run_online()
        self.assertEqual(result.provider, PROVIDER)
        self.assertEqual(ledger.counts(), (1, len(self.row.source)))
        self.assertEqual(ledger.read_checkpoint(self.row).text, 'candidate')
        old_scope = self.executor.consent_scope
        self.executor.close()
        self.fake = BoundedFakeAdapter(timeout_s=2)
        resumed = self.make(ledger=open_ledger())
        self.addCleanup(resumed.close)
        self.assertIsNot(old_scope, resumed.consent_scope)
        self.grant('translate', executor=resumed)
        restored = resumed.run((self.row,))[0]
        self.assertEqual(restored.status, 'UNRESOLVED')
        self.assertIn('CACHED_ONLINE_POLICY_CHANGED', restored.failures)
        self.assertEqual(ledger.counts(), (1, len(self.row.source)))
        self.assertFalse(self.fake.started.is_set())
        self.local_adapter.initiate.assert_not_called()

    def test_durable_online_precommit_revocation(self):
        ledger, _ = self.durable()
        self.grant('translate')
        save = ledger.save_checkpoint
        decisions = []
        def intercepted(row, status, text, receipt, failures, *, authorize):
            if receipt is not None and receipt.kind == 'online':
                def revoke():
                    self.grant()
                    self.grant('translate')
                    decisions.append(authorize())
                    return decisions[-1]
                return save(row, status, text, receipt, failures, authorize=revoke)
            return save(row, status, text, receipt, failures, authorize=authorize)
        ledger.save_checkpoint = intercepted
        result = self.run_online()
        self.assertEqual(decisions, [False])
        self.assertNotEqual(result.provider, PROVIDER)
        saved = ledger.read_checkpoint(self.row)
        self.assertTrue(saved is None or saved.receipt.kind == 'local')
        self.assertGreaterEqual(ledger.counts()[0], 1)

    def test_manual_edit_wins_during_wait(self):
        self.grant('translate')
        result = self.run_online(lambda: self.executor.manual_edit(
            replace(self.row, manual_text='manual')))
        self.assertEqual((result.status, result.candidate.text), ('MANUAL', 'manual'))

    def test_cancel_wins_during_wait(self):
        self.grant('translate')
        result = self.run_online(self.executor.cancel)
        self.assertEqual(result.status, 'CANCELLED')
        self.assertIsNone(self.executor.read('s'))
