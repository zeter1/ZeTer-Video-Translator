"""Experimental sequential executor for injected providers; no network or disk I/O.

One instance belongs to one job/pair. Callers must serialize access and supply
trusted snapshots. Deadline is cooperative, not a way to interrupt native I/O.
Production dispatch needs atomic consent, cancellation and durable recovery.
"""
from dataclasses import dataclass
from math import isfinite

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
    ranks: dict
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

    def _routes(self):
        snap = self.snapshot()
        if type(snap.consent_epoch) is not int or snap.consent_epoch < 0:
            raise ValueError('Invalid consent epoch')
        routes = rank_routes(snap.inventory, self.pair, snap.policy, snap.ranks)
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
            return tuple(self._one(s) for s in rows)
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
                if not _allowed(snap, old.provider) or snap.consent_epoch != old.consent_epoch:
                    return Result('UNRESOLVED', old.provider, old.candidate,
                                  ('CACHED_ONLINE_POLICY_CHANGED',), old.kind, old.consent_epoch)
            return old
        if not s.source.strip():
            return self._save(s, Result('STRUCTURAL_PASS', 'empty', _candidate(s, '')))
        failures, tried = [], set()
        while len(tried) < 3:
            if self.cancelled():
                return Result('CANCELLED', failures=tuple(failures))
            if self._expired() or self.calls >= self.budget.max_calls:
                break
            snap, routes = self._routes()
            by_id = {e.id: e for e in snap.inventory}
            choices = [p for p in routes if p not in tried and p in self.providers
                       and (by_id[p].kind == 'local' or self.online_chars + len(s.source) <= self.budget.max_online_chars)]
            if not choices:
                break
            p = choices[0]
            kind = by_id[p].kind
            if self.cancelled():
                return Result('CANCELLED', failures=tuple(failures))
            if self._expired():
                break
            tried.add(p)
            self.calls += 1
            if kind == 'online':
                self.online_chars += len(s.source)
            try:
                c = self.providers[p](s, self.budget.deadline)
            except ProviderFailure as exc:
                code = exc.args[0] if len(exc.args) == 1 else None
                failures.append(code if isinstance(code, str) and code in _FAILURES else 'PROVIDER_FAILURE')
                continue
            if self.cancelled():
                return Result('CANCELLED', failures=tuple(failures))
            if self._expired():
                break
            if kind == 'online':
                current, _ = self._routes()
                if not _allowed(current, p) or current.consent_epoch != snap.consent_epoch:
                    failures.append('CONSENT_CHANGED')
                    continue
            if assess_batch((s,), (c,)):
                failures.append('INVALID_OUTPUT')
                continue
            return self._save(s, Result('STRUCTURAL_PASS', p, c, tuple(failures), kind,
                                        snap.consent_epoch if kind == 'online' else None))
        return Result('BLOCKED', failures=tuple(failures))
