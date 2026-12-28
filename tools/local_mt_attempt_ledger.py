"""Experimental durable attempt budget, not a result store or consent authority.

One trusted, dedicated local SQLite file per job. A committed reservation is
never refunded or replayed, even if a process dies before fake dispatch. The
caller still needs fresh guard authorization. This is not a production cache,
real transport gate, v1 checkpoint migration or distributed job lease.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4


class ReservationDenied(Exception):
    pass


@dataclass(frozen=True)
class Receipt:
    attempt_id: str
    job: str
    pair: tuple[str, str]
    policy_version: str
    session: str
    generation: int
    segment: str
    start_ms: int
    end_ms: int
    source_sha256: str
    provider: str
    kind: str
    model_revision: str
    model_sha256: str
    calls: int
    online_chars: int


def _string(value):
    return isinstance(value, str) and bool(value.strip())


def _count(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _hash(value):
    return sha256(value.encode('utf-8')).hexdigest()


class AttemptLedger:
    def __init__(self, path, *, job, pair, policy_version, max_calls,
                 max_online_chars, expires_at, models):
        if (not _string(job) or not _string(policy_version)
                or not isinstance(pair, tuple) or len(pair) != 2 or not all(map(_string, pair))
                or not all(map(_count, (max_calls, max_online_chars)))
                or type(expires_at) not in (int, float) or not isfinite(expires_at)
                or expires_at <= 0 or not isinstance(models, dict) or not models):
            raise ValueError('Invalid job configuration')
        for provider, model in models.items():
            if (not _string(provider) or not isinstance(model, tuple) or len(model) != 3
                    or model[0] not in ('local', 'online') or not _string(model[1])
                    or not isinstance(model[2], str)
                    or not (re.fullmatch(r'[0-9a-f]{64}', model[2])
                            or (model[0] == 'online' and model[2] == 'unknown'))):
                raise ValueError('Invalid pinned model identity')
        self._path = Path(path).resolve()
        self._config = _json(dict(schema=1, job=job, pair=pair, policy_version=policy_version,
                                  max_calls=max_calls, max_online_chars=max_online_chars,
                                  expires_at=expires_at, models=models))
        with self._transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS segments (id TEXT PRIMARY KEY, identity TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS attempts (segment TEXT NOT NULL, provider TEXT NOT NULL, '
                       'attempt_id TEXT UNIQUE NOT NULL, session TEXT NOT NULL, generation INTEGER NOT NULL, '
                       'online_chars INTEGER NOT NULL CHECK(online_chars>=0), ordinal INTEGER UNIQUE NOT NULL, '
                       'total_chars INTEGER NOT NULL, PRIMARY KEY(segment, provider), '
                       'FOREIGN KEY(segment) REFERENCES segments(id))')
            row = db.execute('SELECT value FROM config WHERE id=1').fetchone()
            if row is None:
                if any(db.execute('SELECT 1 FROM ' + table + ' LIMIT 1').fetchone()
                       for table in ('segments', 'attempts')):
                    raise ValueError('Unbound persisted data')
                db.execute('INSERT INTO config VALUES (1, ?)', (self._config,))
            self._verify(db)

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        finally:
            db.close()  # uncommitted transaction is rolled back on failure

    def _verify(self, db):
        if db.execute('SELECT value FROM config WHERE id=1').fetchone() != (self._config,):
            raise ValueError('Persisted job configuration mismatch')
        return json.loads(self._config)

    def check_executor(self, pair, max_calls, max_online_chars):
        with self._transaction() as db:
            c = self._verify(db)
            if (list(pair), max_calls, max_online_chars) != (c['pair'], c['max_calls'], c['max_online_chars']):
                raise ValueError('Executor scope or budget mismatch')

    def expired(self):
        return time.time() >= json.loads(self._config)['expires_at']

    @staticmethod
    def _identity(s):
        if (not _string(s.id) or not isinstance(s.source, str)
                or not all(map(_count, (s.start_ms, s.end_ms))) or s.end_ms < s.start_ms
                or not isinstance(s.protected, tuple) or not all(isinstance(p, str) for p in s.protected)):
            raise ValueError('Invalid segment identity')
        return _json([s.start_ms, s.end_ms, _hash(s.source), len(s.source), _hash(_json(s.protected))])

    def bind(self, s):
        self.bind_many((s,))

    def bind_many(self, rows):
        identities = tuple((s.id, self._identity(s)) for s in rows)
        with self._transaction() as db:
            self._verify(db)
            for segment, identity in identities:
                db.execute('INSERT OR IGNORE INTO segments VALUES (?, ?)', (segment, identity))
                self._check_bound(db, segment, identity)

    @staticmethod
    def _check_bound(db, segment, identity):
        if db.execute('SELECT identity FROM segments WHERE id=?', (segment,)).fetchone() != (identity,):
            raise ValueError('Persisted source identity mismatch')

    @staticmethod
    def _counts(db):
        return db.execute('SELECT COUNT(*), COALESCE(SUM(online_chars), 0) FROM attempts').fetchone()

    def counts(self):
        with self._transaction() as db:
            self._verify(db)
            return self._counts(db)

    def reserve(self, s, provider, kind, generation, session):
        if not _string(provider) or not _string(session) or not _count(generation):
            raise ValueError('Invalid attempt identity')
        identity = self._identity(s)
        with self._transaction() as db:
            c = self._verify(db)
            self._check_bound(db, s.id, identity)
            model = c['models'].get(provider)
            if model is None or model[0] != kind:
                raise ReservationDenied('UNPINNED_MODEL')
            if time.time() >= c['expires_at']:
                raise ReservationDenied('DEADLINE')
            if db.execute('SELECT 1 FROM attempts WHERE segment=? AND provider=?', (s.id, provider)).fetchone():
                raise ReservationDenied('DUPLICATE_ATTEMPT')
            calls, chars = self._counts(db)
            charge = len(s.source) if kind == 'online' else 0
            if calls >= c['max_calls']:
                raise ReservationDenied('CALL_BUDGET')
            if chars + charge > c['max_online_chars']:
                raise ReservationDenied('ONLINE_CHAR_BUDGET')
            attempt = uuid4().hex
            db.execute('INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (s.id, provider, attempt, session, generation, charge, calls + 1, chars + charge))
            receipt = Receipt(attempt, c['job'], tuple(c['pair']), c['policy_version'], session,
                              generation, s.id, s.start_ms, s.end_ms, _hash(s.source), provider,
                              kind, model[1], model[2], calls + 1, chars + charge)
        return receipt  # returned only after commit, before any adapter call

    def read_receipt(self, attempt_id):
        """Recover audit metadata, never a result or permission to send."""
        with self._transaction() as db:
            c = self._verify(db)
            row = db.execute('SELECT a.segment, a.provider, a.session, a.generation, a.ordinal, '
                             'a.total_chars, s.identity FROM attempts a JOIN segments s ON s.id=a.segment '
                             'WHERE a.attempt_id=?', (attempt_id,)).fetchone()
            if row is None:
                return None
            segment, provider, session, generation, calls, chars, identity = row
            start, end, source_hash, _, _ = json.loads(identity)
            kind, revision, model_hash = c['models'][provider]
            return Receipt(attempt_id, c['job'], tuple(c['pair']), c['policy_version'], session,
                           generation, segment, start, end, source_hash, provider, kind, revision,
                           model_hash, calls, chars)
