"""Experimental durable attempt budget and result checkpoint persistence backend.

One trusted, dedicated local SQLite file per job. A committed reservation is
never refunded or replayed, even if a process dies before fake dispatch. The
caller still needs fresh guard authorization. Results are persisted by
the existing guard; this is not a consent authority or a production cache,
real transport gate, v1 checkpoint migration or distributed job lease.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from tools.local_mt_job_lease import JobLease
from tools.local_mt_durable_clock import DurableDeadline


class ReservationDenied(Exception):
    pass


class _CheckpointVeto(Exception):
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


@dataclass(frozen=True)
class CheckpointResult:
    status: str
    text: str
    receipt: Receipt | None
    failures: tuple[str, ...]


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
        self._deadline = DurableDeadline(expires_at, self._config)
        with self._transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS segments (id TEXT PRIMARY KEY, identity TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS attempts (segment TEXT NOT NULL, provider TEXT NOT NULL, '
                       'attempt_id TEXT UNIQUE NOT NULL, session TEXT NOT NULL, generation INTEGER NOT NULL, '
                       'online_chars INTEGER NOT NULL CHECK(online_chars>=0), ordinal INTEGER UNIQUE NOT NULL, '
                       'total_chars INTEGER NOT NULL, PRIMARY KEY(segment, provider), '
                       'FOREIGN KEY(segment) REFERENCES segments(id))')
            db.execute('CREATE TABLE IF NOT EXISTS result_checkpoints ('
                       'segment TEXT PRIMARY KEY REFERENCES segments(id), '
                       'version INTEGER NOT NULL CHECK(version=1), '
                       "status TEXT NOT NULL CHECK(status IN ('DRAFT', 'MANUAL', 'ACCEPTED')), "
                       'text TEXT NOT NULL, attempt_id TEXT REFERENCES attempts(attempt_id), '
                       'failures TEXT NOT NULL, digest TEXT NOT NULL)')
            row = db.execute('SELECT value FROM config WHERE id=1').fetchone()
            if row is None:
                if any(db.execute('SELECT 1 FROM ' + table + ' LIMIT 1').fetchone()
                       for table in ('segments', 'attempts', 'result_checkpoints')):
                    raise ValueError('Unbound persisted data')
                db.execute('INSERT INTO config VALUES (1, ?)', (self._config,))
            self._verify(db)
            self._deadline.initialize(db, new=row is None)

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

    def acquire_job_lease(self):
        """Exclusive lifetime ownership for cooperating executors, not a consent grant."""
        return JobLease(self._path)

    def check_executor(self, pair, max_calls, max_online_chars):
        with self._transaction() as db:
            c = self._verify(db)
            if (list(pair), max_calls, max_online_chars) != (c['pair'], c['max_calls'], c['max_online_chars']):
                raise ValueError('Executor scope or budget mismatch')
            self._deadline.observe(db)

    def checkpoint_clock(self):
        """Persist clock observations at a job boundary, never under the guard lock."""
        with self._transaction() as db:
            self._verify(db)
            return self._deadline.observe(db)

    def expired(self):
        return self._deadline.expired()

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
        denial = None
        with self._transaction() as db:
            c = self._verify(db)
            clock_status = self._deadline.observe(db)
            if clock_status:
                denial = ReservationDenied(clock_status)
            else:
                try:
                    self._check_bound(db, s.id, identity)
                    if db.execute('SELECT 1 FROM result_checkpoints WHERE segment=?', (s.id,)).fetchone():
                        raise ReservationDenied('RESULT_CHECKPOINT')
                    model = c['models'].get(provider)
                    if model is None or model[0] != kind:
                        raise ReservationDenied('UNPINNED_MODEL')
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
                except ReservationDenied as exc:
                    # All reservation denials precede INSERT. Preserve the clock
                    # observation even when a reservation is not granted.
                    denial = exc
        if denial is not None:
            raise denial
        return receipt  # returned only after commit, before any adapter call

    def read_receipt(self, attempt_id):
        """Recover audit metadata, never a result or permission to send."""
        with self._transaction() as db:
            c = self._verify(db)
            return self._read_receipt(db, c, attempt_id)

    @staticmethod
    def _read_receipt(db, c, attempt_id):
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

    def _validated_result(self, db, c, s, status, text, receipt, failures):
        if (status not in ('DRAFT', 'MANUAL', 'ACCEPTED') or not isinstance(text, str)
                or not isinstance(failures, tuple) or len(failures) > 128
                or not all(_string(f) and len(f) <= 128 for f in failures)):
            raise ValueError('Invalid checkpoint result')
        if status == 'MANUAL':
            if receipt is not None:
                raise ValueError('Manual result cannot claim a model receipt')
        elif receipt is None:
            if s.source.strip() or text or failures:
                raise ValueError('Model result requires a matching receipt')
        elif (not isinstance(receipt, Receipt) or receipt.segment != s.id
              or receipt != self._read_receipt(db, c, receipt.attempt_id)):
            raise ValueError('Model result receipt mismatch')
        return CheckpointResult(status, text, receipt, failures)

    def _decode_checkpoint(self, db, c, s, row):
        if row is None:
            return None
        version, status, text, attempt_id, failures_json, digest = row
        if version != 1:
            raise ValueError('Unsupported result checkpoint version')
        failures = json.loads(failures_json)
        if not isinstance(failures, list):
            raise ValueError('Invalid result checkpoint failures')
        receipt = self._read_receipt(db, c, attempt_id) if attempt_id is not None else None
        if attempt_id is not None and receipt is None:
            raise ValueError('Result checkpoint receipt missing')
        result = self._validated_result(db, c, s, status, text, receipt, tuple(failures))
        if digest != self._result_digest(s, version, result, failures_json):
            raise ValueError('Result checkpoint integrity mismatch')
        return result

    @classmethod
    def _result_digest(cls, s, version, result, failures_json):
        receipt = asdict(result.receipt) if result.receipt is not None else None
        return _hash(_json([s.id, cls._identity(s), version, result.status,
                            result.text, receipt, failures_json]))

    @staticmethod
    def _checkpoint_row(db, segment):
        return db.execute('SELECT version,status,text,attempt_id,failures,digest '
                          'FROM result_checkpoints WHERE segment=?', (segment,)).fetchone()

    def read_checkpoint(self, s):
        """Return a validated saved result; never restore permission to send."""
        with self._transaction() as db:
            c = self._verify(db)
            self._check_bound(db, s.id, self._identity(s))
            return self._decode_checkpoint(db, c, s, self._checkpoint_row(db, s.id))

    def save_checkpoint(self, s, status, text, receipt, failures, *, authorize=None):
        """Stage a result transition and authorize before the SQLite commit.

        The trusted callback is invoked once, after SQL staging/validation and
        before commit. False rolls back without refunding an attempt. A later
        policy change cannot veto a previously authorized commit. SQLite errors
        propagate; a successful return means committed, not semantic acceptance.
        Direct trusted fixture calls may omit the callback.
        """
        if authorize is not None and not callable(authorize):
            raise ValueError('Invalid checkpoint authorizer')
        identity = self._identity(s)
        try:
            with self._transaction() as db:
                c = self._verify(db)
                self._check_bound(db, s.id, identity)
                result = self._validated_result(db, c, s, status, text, receipt, failures)
                old = self._decode_checkpoint(db, c, s, self._checkpoint_row(db, s.id))
                if old != result:
                    if status == 'DRAFT' and old is not None:
                        raise ValueError('Saved result cannot be replaced by draft')
                    if status == 'ACCEPTED' and (old is None or old.status != 'DRAFT'
                            or (old.text, old.receipt, old.failures) != (text, receipt, failures)):
                        raise ValueError('Acceptance requires the same saved draft')
                    attempt_id = receipt.attempt_id if receipt is not None else None
                    failures_json = _json(failures)
                    digest = self._result_digest(s, 1, result, failures_json)
                    db.execute('INSERT INTO result_checkpoints VALUES (?,1,?,?,?,?,?) '
                               'ON CONFLICT(segment) DO UPDATE SET version=excluded.version, '
                               'status=excluded.status, text=excluded.text, attempt_id=excluded.attempt_id, '
                               'failures=excluded.failures, digest=excluded.digest',
                               (s.id, status, text, attempt_id, failures_json, digest))
                if authorize is not None and not authorize():
                    raise _CheckpointVeto()
        except _CheckpointVeto:
            return False
        return True

    def has_previous_attempt(self, s, session):
        """An earlier session's uncompleted reservation has unknown outcome."""
        if not _string(session):
            raise ValueError('Invalid session')
        with self._transaction() as db:
            self._verify(db)
            self._check_bound(db, s.id, self._identity(s))
            return db.execute('SELECT 1 FROM attempts WHERE segment=? AND session<>? LIMIT 1',
                              (s.id, session)).fetchone() is not None
