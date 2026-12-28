"""Experimental sequential executor for injected providers; no network or disk I/O.

One instance belongs to one job/pair. Callers must serialize access and supply
trusted snapshots. Deadline is cooperative, not a way to interrupt native I/O.
Production dispatch needs atomic consent, cancellation and durable recovery.
"""
from collections.abc import Mapping
from dataclasses import dataclass, replace
from math import isfinite
from types import MappingProxyType

from tools.local_mt_auto_policy import rank_routes
from tools.local_mt_contracts import Candidate, Segment, assess_batch


@dataclass
class Budget:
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


class ProviderFailure(Exception):
    pass


# Experimental post-return character limit, not a transport byte/stream limit.
_MAX_OUTPUT_CHARS = 65536


_FAILURES = frozenset({'TIMEOUT', '429', '401', '403', '5XX', 'DNS', 'OOM',
                       'INVALID_OUTPUT', 'UNSUPPORTED'})


def _candidate(s, text):
    return Candidate(s.id, s.source, s.start_ms, s.end_ms, text)


def _identity(s):
    return (s.id, s.source, s.start_ms, s.end_ms, s.protected)


def _allowed(snapshot, provider):
    return snapshot.policy.allow_online and provider in snapshot.policy.allowed_online


class AutoExecutor:
    def __init__(self, pair, snapshot, providers, budget, clock, cancelled):
        self.pair, self.snapshot = pair, snapshot
        self.providers = dict(providers)
        self.budget, self.clock, self.cancelled = budget, clock, cancelled
        self.calls = self.online_chars = 0
        self._results = {}
        self._running = False
        self._consent_signature = None

    def _routes(self):
        supplied = self.snapshot()
        if (not isinstance(supplied, Snapshot) or type(supplied.consent_epoch) is not int
                or supplied.consent_epoch < 0):
            raise ValueError('Invalid snapshot or consent epoch')
        if not isinstance(supplied.inventory, (tuple, list)) or not isinstance(supplied.ranks, Mapping):
            raise ValueError('Expected ordered inventory and rank mapping')
        snap = Snapshot(tuple(supplied.inventory), supplied.policy,
                        MappingProxyType(dict(supplied.ranks)), supplied.consent_epoch)
        routes = rank_routes(snap.inventory, self.pair, snap.policy, snap.ranks)
        signature = (snap.consent_epoch, snap.policy.allow_online, snap.policy.allowed_online)
        previous = self._consent_signature
        if previous is not None and signature[0] < previous[0]:
            raise ValueError('Consent epoch rolled back')
        if previous is not None and signature != previous:
            # Never revive automatic online results after an observed consent change.
            for key, (identity, old) in self._results.items():
                if old.kind == 'online' and old.status != 'UNRESOLVED':
                    self._results[key] = (identity, replace(old, status='UNRESOLVED',
                        failures=old.failures + ('CACHED_ONLINE_POLICY_CHANGED',)))
        self._consent_signature = signature
        return snap, routes

    def _expired(self):
        return self.clock() >= self.budget.deadline

    def run(self, rows):
        if self._running:
            raise RuntimeError('Executor is already running')
        if not isinstance(rows, (tuple, list)):
            raise ValueError('Expected ordered segment batch')
        rows = tuple(rows)
        if not all(isinstance(s, Segment) for s in rows):
            raise ValueError('Invalid source')
        if any(f.code == 'INVALID_SOURCE' for f in assess_batch(rows, tuple(_candidate(s, s.source) for s in rows))):
            raise ValueError('Invalid source or duplicate ID')
        for s in rows:
            if s.id in self._results and self._results[s.id][0] != _identity(s):
                raise ValueError('Source identity changed')
        if (any(type(n) is not int or n < 0 for n in (self.budget.max_calls, self.budget.max_online_chars))
                or not isfinite(self.budget.deadline)):
            raise ValueError('Invalid budget')
        self._running = True
        try:
            results = tuple(self._one(s) for s in rows)
            # Later segments may observe revocation affecting earlier results.
            return tuple(self._results[s.id][1] if r.kind == 'online' else r
                         for s, r in zip(rows, results))
        finally:
            self._running = False

    def _save(self, s, result):
        self._results[s.id] = (_identity(s), result)
        return result

    def _one(self, s):
        if self.cancelled():
            return Result('CANCELLED')
        if s.manual_text is not None:
            c = _candidate(s, s.manual_text)
            findings = assess_batch((s,), (c,))
            return self._save(s, Result('UNRESOLVED' if findings else 'MANUAL', 'manual', c,
                                        tuple(f.code for f in findings)))
        if s.id in self._results:
            old = self._results[s.id][1]
            if old.kind == 'online':
                snap, _ = self._routes()
                old = self._results[s.id][1]
                if old.status != 'UNRESOLVED' and (not _allowed(snap, old.provider)
                        or snap.consent_epoch != old.consent_epoch):
                    return self._save(s, replace(old, status='UNRESOLVED',
                        failures=old.failures + ('CACHED_ONLINE_POLICY_CHANGED',)))
            return old
        if not s.source.strip():
            return self._save(s, Result('STRUCTURAL_PASS', 'empty', _candidate(s, '')))
        failures, tried = [], set()
        reason = 'ATTEMPT_LIMIT'
        while len(tried) < 3:
            if self.cancelled():
                return Result('CANCELLED', failures=tuple(failures))
            if self._expired():
                reason = 'DEADLINE'
                break
            if self.calls >= self.budget.max_calls:
                reason = 'CALL_BUDGET'
                break
            snap, routes = self._routes()
            by_id = {e.id: e for e in snap.inventory}
            available = [p for p in routes if p not in tried and p in self.providers]
            choices = [p for p in available if by_id[p].kind == 'local'
                       or self.online_chars + len(s.source) <= self.budget.max_online_chars]
            if not choices:
                reason = 'ONLINE_CHAR_BUDGET' if available else 'NO_ELIGIBLE_ROUTE'
                break
            p = choices[0]
            kind = by_id[p].kind
            tried.add(p)
            # Recheck a fresh snapshot, not an atomic transport authorization.
            current, current_routes = self._routes()
            if p not in current_routes or next(e.kind for e in current.inventory if e.id == p) != kind:
                failures.append('ROUTE_CHANGED')
                continue
            if kind == 'online' and (current.consent_epoch != snap.consent_epoch
                    or current.policy.allowed_online != snap.policy.allowed_online):
                failures.append('CONSENT_CHANGED')
                continue
            snap = current
            if self.cancelled():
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
            self.calls += 1
            if kind == 'online':
                self.online_chars += len(s.source)
            try:
                c = self.providers[p](s, self.budget.deadline)
            except ProviderFailure as exc:
                code = exc.args[0] if len(exc.args) == 1 else None
                failures.append(code if isinstance(code, str) and code in _FAILURES else 'PROVIDER_FAILURE')
                if self.cancelled():
                    return Result('CANCELLED', failures=tuple(failures))
                if self._expired():
                    reason = 'DEADLINE'
                    break
                continue
            if self.cancelled():
                return Result('CANCELLED', failures=tuple(failures))
            if self._expired():
                reason = 'DEADLINE'
                break
            if kind == 'online':
                current, _ = self._routes()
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
            return self._save(s, Result('STRUCTURAL_PASS', p, c, tuple(failures), kind,
                                        snap.consent_epoch if kind == 'online' else None))
        if self.cancelled():
            return Result('CANCELLED', failures=tuple(failures))
        return Result('BLOCKED', failures=tuple(failures) + (reason,))
