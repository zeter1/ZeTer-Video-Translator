"""Experimental sequential executor for injected providers; no network I/O.

One instance belongs to one job/pair; one run at a time. Durable executors
hold exclusive local job ownership until explicit close or process exit.
Explicit consent
uses the dispatch guard as authority and requires trusted two-phase fake adapters.
Legacy synchronous fake adapters remain for regression only; they do not prove
atomic send. Deadline and adapter wait are cooperative, not native I/O bounds.
"""
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from math import isfinite
from hashlib import sha256
from threading import Lock
from types import MappingProxyType
from uuid import uuid4

from tools.local_mt_auto_policy import rank_routes
from tools.local_mt_attempt_ledger import AttemptLedger, CheckpointResult, Receipt, ReservationDenied
from tools.local_mt_dispatch_guard import DispatchGuard, Draft, OnlineDispatch
from tools.local_mt_job_lease import JobLifecycle, job_operation
from tools.local_mt_fake_transport import BoundedFakeAdapter, FakeTransportFailure
from tools.local_mt_contracts import Candidate, Segment, assess_batch
from tools.local_mt_candidate_comparison import blocking_codes, compare_candidates
from tools.local_mt_provenance import ProvenancedCandidate, decode_provenance, encode_provenance
from videotranslator.translation.consent import ConsentScope

# The only admitted scoped online initiation contract is in-memory.
# A real HTTP adapter must not be registered against this identifier.
_SCOPED_FAKE_ENDPOINT = 'memory://bounded-fake'
_TARGET_TEXT = frozenset({'target_text'})


@dataclass
class Budget:
    max_calls: int
    max_online_chars: int
    deadline: float


@dataclass(frozen=True)
class _FrozenBudget:
    max_calls: int
    max_online_chars: int
    deadline: float


@dataclass(frozen=True)
class Snapshot:
    inventory: tuple
    policy: object
    ranks: Mapping
    consent_epoch: int


@dataclass(frozen=True)
class Result:
    status: str
    provider: str | None = None
    candidate: Candidate | None = None
    failures: tuple[str, ...] = ()
    kind: str | None = None
    consent_epoch: int | None = None
    receipt: Receipt | None = None


class ProviderFailure(Exception):
    pass


# Experimental post-return character limit, not a transport byte/stream limit.
_MAX_OUTPUT_CHARS = 65536


_FAILURES = frozenset({'TIMEOUT', '429', '401', '403', '5XX', 'DNS', 'OOM',
                       'INVALID_OUTPUT', 'UNSUPPORTED', 'OVERSIZED_OUTPUT', 'DISPATCH_INVALIDATED'})


def _candidate(s, text):
    return Candidate(s.id, s.source, s.start_ms, s.end_ms, text)


def _identity(s):
    return (s.id, s.source, s.start_ms, s.end_ms, s.protected)


def _allowed(snapshot, provider):
    return snapshot.policy.allow_online and provider in snapshot.policy.allowed_online


class AutoExecutor:
    def __init__(self, pair, snapshot, providers, budget, clock, cancelled, *, explicit_consent=False,
                 attempt_ledger=None, scoped_consent=False, approved_providers=frozenset(),
                 trusted_local_providers=frozenset()):
        if (type(scoped_consent) is not bool or (scoped_consent and explicit_consent is not True)
                or type(approved_providers) is not frozenset
                or type(trusted_local_providers) is not frozenset
                or any(type(p) is not str or not p for p in trusted_local_providers)
                or bool(approved_providers & trusted_local_providers)
                or (not scoped_consent and (approved_providers or trusted_local_providers))):
            raise ValueError('Scoped runtime requires explicit authority')
        self._consent_scope = ConsentScope('translation_job', uuid4().hex) if scoped_consent else None
        self.pair, self.snapshot = pair, snapshot
        self.providers = dict(providers)
        # Registration is trusted by the job factory, not by changing inventory.
        # This is a routing boundary, not a sandbox for injected Python code.
        self._scoped_registry = MappingProxyType(dict(self.providers)) if scoped_consent else None
        self._trusted_local_providers = trusted_local_providers
        if not trusted_local_providers.issubset(self.providers):
            raise ValueError('Unregistered trusted local provider')
        self.budget, self.clock, self.cancelled = budget, clock, cancelled
        self.calls = self.online_chars = 0
        self._attempt_ledger = attempt_ledger
        self._session = uuid4().hex if attempt_ledger is not None else None
        if attempt_ledger is not None:
            if not isinstance(attempt_ledger, AttemptLedger) or not explicit_consent:
                raise ValueError('Durable reservations require explicit consent and a trusted ledger')
            self.budget = _FrozenBudget(budget.max_calls, budget.max_online_chars, budget.deadline)
        self._guard = DispatchGuard(persist_transaction=self._persist_checkpoint
                                    if attempt_ledger is not None else None,
                                    consent_scope=self._consent_scope,
                                    approved_providers=approved_providers,
                                    approved_dispatch_endpoints=frozenset(
                                        (p, _SCOPED_FAKE_ENDPOINT) for p in approved_providers
                                        if type(self._scoped_registry.get(p)) is BoundedFakeAdapter))
        self._explicit_consent = explicit_consent
        self._run_lock = Lock()
        self._consent_signature = None
        lease = attempt_ledger.acquire_job_lease() if attempt_ledger is not None else None
        try:
            if attempt_ledger is not None:
                attempt_ledger.check_executor(pair, self.budget.max_calls, self.budget.max_online_chars)
                self.calls, self.online_chars = attempt_ledger.counts()
            self._lifecycle = JobLifecycle(lease)
        except BaseException:
            if lease is not None:
                lease.close()
            raise

    def close(self):
        """End ownership explicitly after all operations finish.

        Closing a busy executor is rejected. Cancel and join first; a closed
        instance cannot publish, restore, read, edit or grant permission.
        """
        self._lifecycle.close()

    @property
    def consent_scope(self):
        return self._consent_scope

    @job_operation
    def set_scoped_consent(self, current):
        return self._guard.set_scoped_consent(current)

    def _admission(self, operation):
        if self._consent_scope is None:
            return None
        return OnlineDispatch(self._consent_scope, operation, _TARGET_TEXT, _SCOPED_FAKE_ENDPOINT)

    def _routes(self, operation='translate'):
        supplied = self.snapshot()
        if (not isinstance(supplied, Snapshot) or type(supplied.consent_epoch) is not int
                or supplied.consent_epoch < 0):
            raise ValueError('Invalid snapshot or consent epoch')
        if not isinstance(supplied.inventory, (tuple, list)) or not isinstance(supplied.ranks, Mapping):
            raise ValueError('Expected ordered inventory and rank mapping')
        snap = Snapshot(tuple(supplied.inventory), supplied.policy,
                        MappingProxyType(dict(supplied.ranks)), supplied.consent_epoch)
        # Validate supplied inventory/policy even when its consent fields are ignored.
        rank_routes(snap.inventory, self.pair, snap.policy, snap.ranks)
        if not self._explicit_consent:
            signature = (snap.consent_epoch, snap.policy.allow_online, snap.policy.allowed_online)
            previous = self._consent_signature
            if previous is not None and signature[0] < previous[0]:
                raise ValueError('Consent epoch rolled back')
            self._guard.set_allowed(snap.policy.allowed_online if snap.policy.allow_online else frozenset(),
                                    advance=previous is not None and signature != previous)
            self._consent_signature = signature
        epoch, allowed = self._guard.consent(self._admission(operation))
        snap = replace(snap, consent_epoch=epoch, policy=replace(snap.policy,
                       allow_online=bool(allowed), allowed_online=allowed))
        return snap, rank_routes(snap.inventory, self.pair, snap.policy, snap.ranks)

    @job_operation
    def set_allowed(self, providers):
        if not self._explicit_consent:
            raise RuntimeError('Explicit consent authority required')
        return self._guard.set_allowed(providers)

    @job_operation
    def cancel(self):
        self._guard.cancel()

    def _cancelled(self):
        return self.cancelled() or self._guard.is_cancelled()

    @job_operation
    def read(self, segment):
        return self._result(self._guard.read(segment))

    @staticmethod
    def _result(draft):
        if draft is None:
            return None
        result = draft.payload
        if draft.status == 'UNRESOLVED':
            return replace(result, status='UNRESOLVED',
                           failures=result.failures + ('CACHED_ONLINE_POLICY_CHANGED',))
        if draft.status == 'ACCEPTED':
            return replace(result, status='ACCEPTED')
        return result

    def _persist_checkpoint(self, segment, identity, draft, authorize):
        # Stage SQLite outside the guard; authorize immediately before commit.
        sid, source, start, end, protected = identity
        s = Segment(sid, source, start, end, protected)
        result = draft.payload
        if sid != segment or not isinstance(result, Result) or result.candidate != _candidate(s, draft.text):
            raise ValueError('Checkpoint source or result mismatch')
        receipt = result.receipt
        if draft.status == 'MANUAL':
            if result.provider != 'manual' or receipt is not None or draft.provider is not None:
                raise ValueError('Invalid manual checkpoint provenance')
        elif receipt is not None:
            if draft.status == 'DRAFT' and receipt.session != self._session:
                raise ValueError('Draft requires a current-session receipt')
            epoch = receipt.generation if receipt.kind == 'online' else None
            if (result.provider, result.kind, result.consent_epoch, draft.provider, draft.generation) != (
                    receipt.provider, receipt.kind, epoch,
                    receipt.provider if receipt.kind == 'online' else None, receipt.generation):
                raise ValueError('Checkpoint dispatch provenance mismatch')
        elif result.provider != 'empty' or draft.provider is not None:
            raise ValueError('Missing model checkpoint receipt')
        def decision():
            # Observe the cooperative deadline/cancel hook outside the guard;
            # explicit consent/cancel/revision are revalidated inside authorize.
            eligible = (draft.status != 'DRAFT' or (not self.cancelled()
                        and (receipt is None or not self._expired())))
            return authorize(eligible)

        return self._attempt_ledger.save_checkpoint(
            s, draft.status, draft.text, receipt, result.failures, authorize=decision)

    def _restore_checkpoint(self, s):
        stored = self._attempt_ledger.read_checkpoint(s)
        if stored is None:
            return None
        # Reconstruct the candidate from the bound original, not from an
        # independently serialized source or a stale consent snapshot.
        c = _candidate(s, stored.text)
        if stored.status == 'MANUAL':
            findings = assess_batch((replace(s, manual_text=stored.text),), (c,))
            if tuple(f.code for f in findings) != stored.failures:
                raise ValueError('Manual checkpoint validation mismatch')
            result = Result('UNRESOLVED' if findings else 'MANUAL', 'manual', c, stored.failures)
            return Draft(stored.text, None, 0, 'MANUAL', result)
        if len(stored.text) > _MAX_OUTPUT_CHARS or assess_batch((replace(s, manual_text=None),), (c,)):
            raise ValueError('Saved model checkpoint fails structural validation')
        receipt = stored.receipt
        kind = receipt.kind if receipt is not None else None
        provider = receipt.provider if receipt is not None else 'empty'
        epoch = receipt.generation if kind == 'online' else None
        # Older pilot drafts receive the same source-grounded veto on restore.
        # Never reinterpret a previously accepted or manual checkpoint.
        quality = blocking_codes(replace(s, manual_text=None), c, self.pair) if stored.status == 'DRAFT' else ()
        failures = tuple(dict.fromkeys(stored.failures + quality))
        blocked = stored.status == 'DRAFT' and any(code.startswith('QUALITY_') for code in failures)
        result = Result('UNRESOLVED' if blocked else 'STRUCTURAL_PASS', provider, c,
                        failures, kind, epoch, receipt)
        return Draft(stored.text, provider if kind == 'online' else None,
                     receipt.generation if receipt is not None else 0, stored.status, result)

    @job_operation
    def manual_edit(self, s):
        if not isinstance(s, Segment) or s.manual_text is None:
            raise ValueError('Expected manual segment')
        c = _candidate(s, s.manual_text)
        findings = assess_batch((s,), (c,))
        if any(f.code == 'INVALID_SOURCE' for f in findings):
            raise ValueError('Invalid source')
        identity = _identity(s)
        # A bound segment was already checked against the ledger. Do not block
        # manual admission behind an in-flight automatic SQLite write.
        if self._attempt_ledger is not None and not self._guard.is_bound(s.id, identity):
            self._attempt_ledger.bind(s)
        self._guard.bind(s.id, identity)
        result = Result('UNRESOLVED' if findings else 'MANUAL', 'manual', c,
                        tuple(f.code for f in findings))
        self._guard.protect(s.id, c.text, 'MANUAL', payload=result)
        return result

    @job_operation
    def accept(self, segment, expected):
        draft = self._guard.read(segment)
        if draft is None or draft.payload is not expected or expected.status != 'STRUCTURAL_PASS':
            raise ValueError('Draft changed or cannot be accepted')
        self._guard.protect(segment, draft.text, 'ACCEPTED', expected=draft)

    def _expired(self):
        return (self.clock() >= self.budget.deadline or
                (self._attempt_ledger is not None and self._attempt_ledger.expired()))

    @job_operation
    def run(self, rows):
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError('Executor is already running')
        try:
            return self._run(rows)
        finally:
            try:
                if self._attempt_ledger is not None:
                    self._attempt_ledger.checkpoint_clock()
            finally:
                self._run_lock.release()

    def _run(self, rows):
        if not isinstance(rows, (tuple, list)):
            raise ValueError('Expected ordered segment batch')
        rows = tuple(rows)
        if not all(isinstance(s, Segment) for s in rows):
            raise ValueError('Invalid source')
        if any(f.code == 'INVALID_SOURCE' for f in assess_batch(rows, tuple(_candidate(s, s.source) for s in rows))):
            raise ValueError('Invalid source or duplicate ID')
        if self._attempt_ledger is not None:
            self._attempt_ledger.check_executor(self.pair, self.budget.max_calls, self.budget.max_online_chars)
            self._attempt_ledger.bind_many(rows)
        for s in rows:
            self._guard.bind(s.id, _identity(s))
            if self._attempt_ledger is not None:
                self._guard.restore(s.id, lambda: self._restore_checkpoint(s))
        if (any(type(n) is not int or n < 0 for n in (self.budget.max_calls, self.budget.max_online_chars))
                or not isfinite(self.budget.deadline)):
            raise ValueError('Invalid budget')
        results = tuple(self._translate_and_compare(s) for s in rows)
        # Read current authoritative drafts rather than stale automatic returns.
        return tuple(r if r.status == 'CANCELLED' else (self._result(draft) or r)
                     for draft, r in zip(self._guard.read_many(tuple(s.id for s in rows)), results))

    def _translate_and_compare(self, s):
        previous = self._guard.read(s.id)
        result = self._one(s)
        # Compare only a newly published, current-session, fact-flagged draft.
        # No retry of restored or previously unresolved work. No clean-draft
        # voting, no semantic acceptance, and no new provider authority.
        if (previous is None and self._attempt_ledger is not None
                and result.status == 'UNRESOLVED' and result.receipt is not None
                and result.receipt.session == self._session
                and any(f.startswith('QUALITY_') for f in result.failures)
                and max(len(s.source), len(result.candidate.text)) <= 8192
                and not self._cancelled() and not self._expired()):
            expected = self._guard.read(s.id)
            if expected is not None and expected.status == 'DRAFT' and expected.payload is result:
                self._one(s, comparison=expected)
        return result

    def _one(self, s, *, comparison=None):
        if self._cancelled():
            return Result('CANCELLED')
        if s.manual_text is not None:
            return self.manual_edit(s)
        old = self.read(s.id)
        baseline = None
        if comparison is None:
            if old is not None:
                if old.kind == 'online' and (not self._explicit_consent or old.status == 'STRUCTURAL_PASS'):
                    self._routes()
                return self.read(s.id)
        else:
            original = comparison.payload
            baseline = CheckpointResult('DRAFT', comparison.text, original.receipt, original.failures)
        if (self._attempt_ledger is not None
                and self._attempt_ledger.has_previous_attempt(s, self._session)):
            # We cannot know whether an earlier external request was sent.
            # Do not silently repeat work with any other provider.
            return Result('UNRESOLVED', failures=('PREVIOUS_ATTEMPT_OUTCOME_UNKNOWN',))
        if not s.source.strip():
            result = Result('STRUCTURAL_PASS', 'empty', _candidate(s, ''))
            started = self._guard.start(self._guard.prepare(s.id), None, lambda: None)
            if started is not None:
                self._guard.publish(started[0], '', payload=result)
            return self.read(s.id) or Result('CANCELLED')
        failures, tried = [], set()
        pinned_mode = self._attempt_ledger is not None and self._attempt_ledger.requires_provenance
        if comparison is not None:
            tried.update(self._attempt_ledger.attempted_providers(s))
        # One distinct alternate, even if a technical error occurs. A retry
        # requires a separately justified policy; never replenish the budget.
        limit = len(tried) + 1 if comparison is not None else 3
        reason = 'ATTEMPT_LIMIT'
        while len(tried) < limit:
            if self._cancelled():
                return Result('CANCELLED', failures=tuple(failures))
            if self._expired():
                reason = 'DEADLINE'
                break
            if self.calls >= self.budget.max_calls:
                reason = 'CALL_BUDGET'
                break
            operation = 'repair' if comparison is not None else 'translate'
            snap, routes = self._routes(operation)
            by_id = {e.id: e for e in snap.inventory}
            registry = self._scoped_registry if self._scoped_registry is not None else self.providers
            available = [p for p in routes if p not in tried and p in registry]
            if self._scoped_registry is not None:
                available = [p for p in available
                             if (by_id[p].kind == 'local' and p in self._trusted_local_providers
                                 and not isinstance(registry[p], BoundedFakeAdapter))
                             or (by_id[p].kind == 'online' and type(registry[p]) is BoundedFakeAdapter)]
            choices = [p for p in available if by_id[p].kind == 'local'
                       or self.online_chars + len(s.source) <= self.budget.max_online_chars]
            if not choices:
                reason = 'ONLINE_CHAR_BUDGET' if available else 'NO_ELIGIBLE_ROUTE'
                break
            p = choices[0]
            kind = by_id[p].kind
            tried.add(p)
            # Recheck a fresh snapshot, not an atomic transport authorization.
            current, current_routes = self._routes(operation)
            if p not in current_routes or next(e.kind for e in current.inventory if e.id == p) != kind:
                failures.append('ROUTE_CHANGED')
                continue
            if kind == 'online' and (current.consent_epoch != snap.consent_epoch
                    or current.policy.allowed_online != snap.policy.allowed_online):
                failures.append('CONSENT_CHANGED')
                continue
            snap = current
            if self._cancelled():
                return Result('CANCELLED', failures=tuple(failures))
            if self._expired():
                reason = 'DEADLINE'
                break
            if self.calls >= self.budget.max_calls:
                reason = 'CALL_BUDGET'
                break
            if kind == 'online' and self.online_chars + len(s.source) > self.budget.max_online_chars:
                failures.append('ONLINE_CHAR_BUDGET')
                continue
            adapter = registry[p]
            if self._consent_scope is not None and (
                    (kind == 'online' and type(adapter) is not BoundedFakeAdapter)
                    or (kind == 'local' and (p not in self._trusted_local_providers
                                              or isinstance(adapter, BoundedFakeAdapter)))):
                failures.append('UNSUPPORTED')
                continue
            admission = self._admission(operation) if kind == 'online' else None
            two_phase = callable(getattr(adapter, 'initiate', None)) and callable(getattr(adapter, 'wait', None))
            proof = None
            if pinned_mode:
                # The new pilot scope never falls back to a legacy adapter.
                # prepare_provenance is a pure, trusted fixture declaration,
                # not a probe, consent grant or permission to load models.
                if not all(callable(getattr(adapter, method, None)) for method in
                           ('prepare_provenance', 'initiate_pinned', 'wait_pinned')):
                    failures.append('PROVENANCE_UNAVAILABLE')
                    continue
                try:
                    # Route-bound native adapters must reject mismatched registration
                    # before reservation. Existing synthetic adapters remain compatible.
                    validate_route = getattr(adapter, 'validate_pinned_route', None)
                    if validate_route is not None:
                        validate_route(self.pair, p, kind)
                    proof = decode_provenance(encode_provenance(adapter.prepare_provenance(s)))
                except (TypeError, ValueError):
                    failures.append('PROVENANCE_UNAVAILABLE')
                    continue
            elif self._explicit_consent and not two_phase:
                failures.append('UNSUPPORTED')
                continue
            stamp = self._guard.prepare(s.id)
            if kind == 'online' and stamp.generation != snap.consent_epoch:
                failures.append('CONSENT_CHANGED')
                continue
            identity = (self.pair, p, kind, s.id, s.start_ms, s.end_ms,
                        sha256(s.source.encode('utf-8')).hexdigest())
            scope = (identity + (self._session,) if self._attempt_ledger is not None else
                     identity + (self.calls + 1, self.online_chars + (len(s.source) if kind == 'online' else 0)))
            if pinned_mode:
                scope += (proof,)
            receipt = None
            def reserve(start_ticket):
                nonlocal receipt
                # A pending ticket is not send authorization. SQLite may block
                # here while cancellation and consent changes remain available.
                options = {'provenance': proof} if pinned_mode else {}
                if baseline is None:
                    receipt = self._attempt_ledger.reserve(
                        s, p, kind, start_ticket.stamp.generation, self._session, **options)
                else:
                    receipt = self._attempt_ledger.reserve_comparison(
                        s, p, kind, start_ticket.stamp.generation, self._session, baseline, **options)
                actual = (receipt.pair, receipt.provider, receipt.kind, receipt.segment,
                          receipt.start_ms, receipt.end_ms, receipt.source_sha256, receipt.session)
                if pinned_mode:
                    actual += (receipt.provenance,)
                if actual != start_ticket.scope or receipt.generation != start_ticket.stamp.generation:
                    raise ValueError('Receipt does not match pending dispatch scope')
                self.calls, self.online_chars = receipt.calls, receipt.online_chars
                if self.cancelled():
                    raise ProviderFailure('DISPATCH_INVALIDATED')

            def initiate(start_ticket):
                if self._attempt_ledger is not None:
                    # The guard has revalidated the same ticket under lock.
                    # No persistence or deferred send belongs in this callback.
                    if self._expired():
                        raise ProviderFailure('TIMEOUT')
                else:
                    self.calls += 1
                    if kind == 'online':
                        self.online_chars += len(s.source)
                if pinned_mode:
                    return adapter.initiate_pinned(s, self.budget.deadline, receipt.provenance)
                # Legacy callables are fake-only; no atomic send claim for them.
                return adapter.initiate(s, self.budget.deadline) if two_phase else None
            ticket = None
            try:
                if comparison is None:
                    started = self._guard.start(stamp, p if kind == 'online' else None, initiate,
                                                scope=scope, with_ticket=True,
                                                reserve=reserve if self._attempt_ledger is not None else None,
                                                admission=admission)
                else:
                    started = self._guard.start_comparison(
                        stamp, comparison, p if kind == 'online' else None, initiate,
                        scope=scope, reserve=reserve, admission=admission)
                if started is None:
                    old = self.read(s.id)
                    if old is not None:
                        return old
                    failures.append('CONSENT_CHANGED')
                    continue
                ticket, handle = started
                if pinned_mode:
                    observed = adapter.wait_pinned(handle, self.budget.deadline)
                    if type(observed) is not ProvenancedCandidate:
                        failures.append('PROVENANCE_UNAVAILABLE')
                        continue
                    try:
                        actual_proof = decode_provenance(encode_provenance(observed.provenance))
                    except (TypeError, ValueError):
                        failures.append('PROVENANCE_UNAVAILABLE')
                        continue
                    if actual_proof != receipt.provenance:
                        failures.append('PROVENANCE_CHANGED')
                        continue
                    c = observed.candidate
                elif isinstance(adapter, BoundedFakeAdapter):
                    # Only the trusted in-memory fixture implements this bounded
                    # wait contract. No claim is made for real HTTP adapters.
                    text = adapter.wait(handle, self.budget.deadline, current=lambda: (
                        not self._expired() and not self._cancelled() and self._guard.is_active(ticket)))
                    c = _candidate(s, text)
                else:
                    c = adapter.wait(handle, self.budget.deadline) if two_phase else adapter(s, self.budget.deadline)
                if self._cancelled():
                    return Result('CANCELLED', failures=tuple(failures))
                if self._expired():
                    reason = 'DEADLINE'
                    break
                if kind == 'online':
                    current, _ = self._routes(operation)
                    if (not _allowed(current, p) or current.consent_epoch != snap.consent_epoch
                            or current.policy.allowed_online != snap.policy.allowed_online):
                        failures.append('CONSENT_CHANGED')
                        continue
                if isinstance(c, Candidate) and isinstance(c.text, str) and len(c.text) > _MAX_OUTPUT_CHARS:
                    failures.append('OVERSIZED_OUTPUT')
                    continue
                if assess_batch((s,), (c,)):
                    failures.append('INVALID_OUTPUT')
                    continue
                if comparison is not None:
                    if len(c.text) > 8192:
                        break
                    outcome = compare_candidates(s, comparison.payload.candidate, c, self.pair)
                    payload = dict(decision=outcome.decision, semantic_verified=False,
                                   draft_text=baseline.text, draft_failures=list(baseline.failures),
                                   alternate_text=c.text, draft_assessment=asdict(outcome.draft),
                                   alternate_assessment=asdict(outcome.alternate))

                    def persist(segment, identity, draft, authorize):
                        if segment != s.id or identity != _identity(s) or draft is not comparison:
                            raise ValueError('Comparison source or draft changed')
                        def decision():
                            return authorize(not self.cancelled() and not self._expired())
                        return self._attempt_ledger.save_comparison(
                            s, baseline, receipt, payload, authorize=decision)

                    self._guard.publish_comparison(ticket, comparison, persist)
                    return self.read(s.id) or Result('CANCELLED')
                quality = blocking_codes(s, c, self.pair) if self._attempt_ledger is not None else ()
                result = Result('UNRESOLVED' if quality else 'STRUCTURAL_PASS', p, c,
                                tuple(failures) + quality, kind,
                                ticket.stamp.generation if kind == 'online' else None, receipt)
                if self._guard.publish(ticket, c.text, payload=result):
                    return self.read(s.id)
                old = self.read(s.id)
                if old is not None:
                    return old
                if self._cancelled():
                    return Result('CANCELLED', failures=tuple(failures))
                if self._expired():
                    reason = 'DEADLINE'
                    break
                failures.append('CONSENT_CHANGED')
            except ReservationDenied as exc:
                if self._attempt_ledger is None or receipt is not None:
                    raise
                self.calls, self.online_chars = self._attempt_ledger.counts()
                failures.append(str(exc))
            except (ProviderFailure, FakeTransportFailure) as exc:
                code = exc.args[0] if len(exc.args) == 1 else None
                failures.append(code if isinstance(code, str) and code in _FAILURES else 'PROVIDER_FAILURE')
                if self._cancelled():
                    return Result('CANCELLED', failures=tuple(failures))
                if self._expired():
                    reason = 'DEADLINE'
                    break
                if code == 'DISPATCH_INVALIDATED':
                    old = self.read(s.id)
                    if old is not None:
                        return old
            finally:
                if ticket is not None:
                    if isinstance(adapter, BoundedFakeAdapter):
                        adapter.close(handle)
                    self._guard.discard(ticket)
        if self._cancelled():
            return Result('CANCELLED', failures=tuple(failures))
        return Result('BLOCKED', failures=tuple(failures) + (reason,))
