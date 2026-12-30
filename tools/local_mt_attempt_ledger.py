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
from tools.local_mt_provenance import RuntimeProvenance, check_pinned, decode_provenance, encode_provenance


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
    provenance: RuntimeProvenance | None = None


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


def _receipt_payload(receipt):
    value = asdict(receipt)
    # Schema-1 jobs predate runtime provenance. Their exact historical
    # checkpoint/comparison digests must not acquire even a null field.
    if value['provenance'] is None:
        del value['provenance']
    return value


class AttemptLedger:
    def __init__(self, path, *, job, pair, policy_version, max_calls,
                 max_online_chars, expires_at, models, provenance_version=1):
        if type(provenance_version) is not int or provenance_version not in (1, 2):
            raise ValueError('Unsupported ledger provenance scope')
        self._provenance_version = provenance_version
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
        self._config = _json(dict(schema=provenance_version, job=job, pair=pair, policy_version=policy_version,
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
            db.execute('CREATE TABLE IF NOT EXISTS candidate_comparisons ('
                       'segment TEXT PRIMARY KEY REFERENCES segments(id), '
                       'version INTEGER NOT NULL CHECK(version=1), '
                       'baseline_attempt TEXT NOT NULL REFERENCES attempts(attempt_id), '
                       'alternate_attempt TEXT UNIQUE NOT NULL REFERENCES attempts(attempt_id), '
                       'baseline_digest TEXT NOT NULL, evidence TEXT, digest TEXT NOT NULL)')
            row = db.execute('SELECT value FROM config WHERE id=1').fetchone()
            proof_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                     "AND name='attempt_provenance'").fetchone()
            if row is None:
                if proof_table is not None:
                    raise ValueError('Unbound persisted provenance')
                if any(db.execute('SELECT 1 FROM ' + table + ' LIMIT 1').fetchone()
                       for table in ('segments', 'attempts', 'result_checkpoints', 'candidate_comparisons')):
                    raise ValueError('Unbound persisted data')
                db.execute('INSERT INTO config VALUES (1, ?)', (self._config,))
            self._verify(db)
            if self.requires_provenance:
                if row is None:
                    db.execute('CREATE TABLE attempt_provenance ('
                               'attempt_id TEXT PRIMARY KEY NOT NULL REFERENCES attempts(attempt_id), '
                               'version INTEGER NOT NULL CHECK(version=1), payload TEXT NOT NULL, digest TEXT NOT NULL)')
                elif proof_table is None:
                    raise ValueError('Persisted provenance table missing')
                if (db.execute('SELECT 1 FROM attempts a LEFT JOIN attempt_provenance p '
                               'ON a.attempt_id=p.attempt_id WHERE p.attempt_id IS NULL LIMIT 1').fetchone()
                        or db.execute('SELECT 1 FROM attempt_provenance p LEFT JOIN attempts a '
                                      'ON a.attempt_id=p.attempt_id WHERE a.attempt_id IS NULL LIMIT 1').fetchone()):
                    raise ValueError('Persisted provenance coverage mismatch')
            elif proof_table is not None:
                raise ValueError('Unexpected provenance in legacy scope')
            self._deadline.initialize(db, new=row is None)

    @property
    def requires_provenance(self):
        return self._provenance_version == 2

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

    def reserve(self, s, provider, kind, generation, session, *, provenance=None):
        return self._reserve(s, provider, kind, generation, session, provenance=provenance)

    def reserve_comparison(self, s, provider, kind, generation, session, baseline, *, provenance=None):
        # Distinct controlled transition. Ordinary reservation remains closed.
        if (not isinstance(baseline, CheckpointResult) or baseline.status != 'DRAFT'
                or not isinstance(baseline.receipt, Receipt) or baseline.receipt.session != session
                or baseline.receipt.segment != s.id or baseline.receipt.provider == provider
                or not isinstance(baseline.text, str) or max(len(s.source), len(baseline.text)) > 8192
                or not isinstance(baseline.failures, tuple)
                or not any(isinstance(code, str) and code.startswith('QUALITY_') for code in baseline.failures)
                or (baseline.receipt.kind == 'online' and baseline.receipt.generation != generation)):
            raise ReservationDenied('COMPARISON_BASELINE')
        return self._reserve(s, provider, kind, generation, session,
                             baseline=baseline, provenance=provenance)

    def _reserve(self, s, provider, kind, generation, session, *, baseline=None, provenance=None):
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
                    checkpoint = self._checkpoint_row(db, s.id)
                    if baseline is None:
                        if checkpoint is not None:
                            raise ReservationDenied('RESULT_CHECKPOINT')
                    else:
                        if self._decode_checkpoint(db, c, s, checkpoint) != baseline:
                            raise ReservationDenied('COMPARISON_BASELINE')
                        if self._comparison_row(db, s.id) is not None:
                            raise ReservationDenied('COMPARISON_ALREADY_RESERVED')
                        if db.execute('SELECT 1 FROM attempts WHERE segment=? AND session<>? LIMIT 1',
                                      (s.id, session)).fetchone():
                            raise ReservationDenied('PREVIOUS_ATTEMPT_OUTCOME_UNKNOWN')
                    model = c['models'].get(provider)
                    if model is None or model[0] != kind:
                        raise ReservationDenied('UNPINNED_MODEL')
                    proof_payload, proof = None, None
                    if c['schema'] == 2:
                        if provenance is None:
                            raise ReservationDenied('PROVENANCE_REQUIRED')
                        try:
                            proof_payload = encode_provenance(provenance)
                            proof = decode_provenance(proof_payload)
                            check_pinned(proof, model)
                        except ValueError as exc:
                            raise ReservationDenied('PROVENANCE_MISMATCH') from exc
                    elif provenance is not None:
                        raise ReservationDenied('UNEXPECTED_PROVENANCE')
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
                                      kind, model[1], model[2], calls + 1, chars + charge, proof)
                    if proof is not None:
                        db.execute('INSERT INTO attempt_provenance VALUES (?,1,?,?)',
                                   (attempt, proof_payload, _hash(_json(_receipt_payload(receipt)))))
                    if baseline is not None:
                        base_digest = checkpoint[-1]
                        digest = self._comparison_digest(s, base_digest, baseline.receipt, receipt, None)
                        db.execute('INSERT INTO candidate_comparisons VALUES (?,1,?,?,?,NULL,?)',
                                   (s.id, baseline.receipt.attempt_id, receipt.attempt_id,
                                    base_digest, digest))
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
        model = c['models'][provider]
        kind, revision, model_hash = model
        proof, digest = None, None
        if c['schema'] == 2:
            saved = db.execute('SELECT version,payload,digest FROM attempt_provenance WHERE attempt_id=?',
                               (attempt_id,)).fetchone()
            if saved is None or saved[0] != 1:
                raise ValueError('Missing or unsupported persisted provenance')
            proof = decode_provenance(saved[1])
            check_pinned(proof, model)
            digest = saved[2]
        receipt = Receipt(attempt_id, c['job'], tuple(c['pair']), c['policy_version'], session,
                          generation, segment, start, end, source_hash, provider, kind, revision,
                          model_hash, calls, chars, proof)
        if c['schema'] == 2 and digest != _hash(_json(_receipt_payload(receipt))):
            raise ValueError('Persisted runtime provenance integrity mismatch')
        return receipt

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
        receipt = _receipt_payload(result.receipt) if result.receipt is not None else None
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

    def attempted_providers(self, s):
        with self._transaction() as db:
            self._verify(db)
            self._check_bound(db, s.id, self._identity(s))
            return frozenset(row[0] for row in db.execute(
                'SELECT provider FROM attempts WHERE segment=?', (s.id,)))

    @staticmethod
    def _comparison_row(db, segment):
        return db.execute('SELECT version,baseline_attempt,alternate_attempt,baseline_digest,evidence,digest '
                          'FROM candidate_comparisons WHERE segment=?', (segment,)).fetchone()

    @classmethod
    def _comparison_digest(cls, s, baseline_digest, baseline, alternate, evidence):
        return _hash(_json([1, s.id, cls._identity(s), baseline_digest,
                            _receipt_payload(baseline), _receipt_payload(alternate), evidence]))

    @staticmethod
    def _validate_comparison_payload(payload):
        if (not isinstance(payload, dict) or set(payload) != {
                'decision', 'semantic_verified', 'draft_text', 'draft_failures', 'alternate_text',
                'draft_assessment', 'alternate_assessment'}
                or payload['decision'] not in ('KEEP_DRAFT', 'UNRESOLVED')
                or payload['semantic_verified'] is not False):
            raise ValueError('Invalid comparison decision')
        for key in ('draft_text', 'alternate_text'):
            if not isinstance(payload[key], str) or len(payload[key]) > 8192:
                raise ValueError('Invalid comparison text')
        def codes(items):
            return (isinstance(items, (list, tuple)) and len(items) <= 128
                    and all(_string(item) and len(item) <= 128 for item in items))
        if not codes(payload['draft_failures']):
            raise ValueError('Invalid comparison failures')
        for key in ('draft_assessment', 'alternate_assessment'):
            assessment = payload[key]
            if (not isinstance(assessment, dict) or set(assessment) != {'structural', 'factual', 'advisory'}
                    or not all(codes(items) for items in assessment.values())):
                raise ValueError('Invalid comparison assessment')
        blocked = bool(payload['draft_assessment']['structural'] or payload['draft_assessment']['factual'])
        if payload['decision'] != ('UNRESOLVED' if blocked else 'KEEP_DRAFT'):
            raise ValueError('Comparison decision contradicts findings')

    def _decode_comparison(self, db, c, s, row):
        if row is None:
            return None
        version, base_id, other_id, base_digest, payload_json, digest = row
        if version != 1 or not isinstance(base_digest, str) or not re.fullmatch(r'[0-9a-f]{64}', base_digest):
            raise ValueError('Invalid comparison version or baseline digest')
        if payload_json is not None and (not isinstance(payload_json, str) or len(payload_json) > 131072):
            raise ValueError('Comparison evidence limit')
        baseline, alternate = (self._read_receipt(db, c, attempt) for attempt in (base_id, other_id))
        if (baseline is None or alternate is None or baseline.segment != s.id or alternate.segment != s.id
                or baseline.session != alternate.session or baseline.provider == alternate.provider
                or baseline.calls >= alternate.calls
                or (baseline.kind == 'online' and baseline.generation != alternate.generation)
                or digest != self._comparison_digest(s, base_digest, baseline, alternate, payload_json)):
            raise ValueError('Comparison integrity mismatch')
        if payload_json is None:
            return {'decision': 'PENDING_UNKNOWN', 'semantic_verified': False,
                    'baseline_attempt': base_id, 'alternate_attempt': other_id}
        payload = json.loads(payload_json)
        self._validate_comparison_payload(payload)
        original = CheckpointResult('DRAFT', payload['draft_text'], baseline,
                                    tuple(payload['draft_failures']))
        if base_digest != self._result_digest(s, 1, original, _json(original.failures)):
            raise ValueError('Comparison baseline integrity mismatch')
        return dict(payload, baseline_attempt=base_id, alternate_attempt=other_id)

    def read_comparison(self, s):
        # Trusted local audit evidence, never authority or a new result.
        with self._transaction() as db:
            c = self._verify(db)
            self._check_bound(db, s.id, self._identity(s))
            return self._decode_comparison(db, c, s, self._comparison_row(db, s.id))

    def save_comparison(self, s, baseline, alternate, payload, *, authorize):
        # Commit only evidence; never replace the result checkpoint.
        if not callable(authorize):
            raise ValueError('Comparison requires transactional authorization')
        self._validate_comparison_payload(payload)
        payload_json = _json(payload)
        if len(payload_json) > 131072:
            raise ValueError('Comparison evidence limit')
        payload = json.loads(payload_json)
        self._validate_comparison_payload(payload)
        if (not isinstance(baseline, CheckpointResult) or baseline.status != 'DRAFT'
                or baseline.receipt is None or not isinstance(alternate, Receipt)
                or (payload['draft_text'], tuple(payload['draft_failures'])) != (baseline.text, baseline.failures)):
            raise ValueError('Comparison baseline mismatch')
        try:
            with self._transaction() as db:
                c = self._verify(db)
                self._check_bound(db, s.id, self._identity(s))
                checkpoint = self._checkpoint_row(db, s.id)
                row = self._comparison_row(db, s.id)
                existing = self._decode_comparison(db, c, s, row)
                if (self._decode_checkpoint(db, c, s, checkpoint) != baseline
                        or existing is None or existing['decision'] != 'PENDING_UNKNOWN'
                        or (existing['baseline_attempt'], existing['alternate_attempt']) !=
                           (baseline.receipt.attempt_id, alternate.attempt_id)
                        or alternate != self._read_receipt(db, c, alternate.attempt_id)
                        or row[3] != checkpoint[-1]):
                    raise ValueError('Comparison transition no longer eligible')
                digest = self._comparison_digest(s, row[3], baseline.receipt, alternate, payload_json)
                db.execute('UPDATE candidate_comparisons SET evidence=?, digest=? WHERE segment=?',
                           (payload_json, digest, s.id))
                if not authorize():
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
