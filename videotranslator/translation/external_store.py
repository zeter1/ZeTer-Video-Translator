"""Local external translation snapshots. No network or pipeline dispatch."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from .external_contract import (
    Batch, ContractError, Manifest, Segment, MAX_ROWS, MAX_TEXT,
    _index, _require, _text, export_task, parse_result, validate_task_budgets,
)


MAX_HISTORY_BYTES = 256 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024


class ConflictError(ContractError):
    def __init__(self, message, changes=None):
        super().__init__(message)
        self.changes = dict(changes or {})


def _id(prefix):
    return prefix + uuid.uuid4().hex


def fingerprint(video, cancel=None):
    """Hash local bytes; refuse observable modification during hashing."""
    import os
    path = Path(video)
    digest = hashlib.sha256()
    key = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            if cancel and cancel():
                raise InterruptedError("Хеширование отменено")
            digest.update(chunk)
        after = os.fstat(stream.fileno())
        current = path.stat()
    # Windows path.stat and fstat may report different ctime semantics.
    # Compare ctime within the same handle, and file identity across both APIs.
    _require(key(before) == key(after) == key(current)
             and before.st_ctime_ns == after.st_ctime_ns,
             "source changed during hash")
    if os.name != "nt":
        _require(after.st_ctime_ns == current.st_ctime_ns, "source changed during hash")
    return "sha256:" + digest.hexdigest()


def build_manifest(video, source_language, target_language, rows, *,
                   max_rows=100, max_chars=12000, scene_gap_ms=3000,
                   context_rows=2, expected_fingerprint=None, cancel=None):
    """Partition ordered ASR rows by gaps and bounded source character count."""
    _require(type(max_rows) is int and 1 <= max_rows <= MAX_ROWS,
             "invalid batch row limit")
    _require(type(max_chars) is int and 1 <= max_chars <= 100000,
             "invalid batch character limit")
    _require(type(scene_gap_ms) is int and scene_gap_ms >= 0
             and type(context_rows) is int and 0 <= context_rows <= 10,
             "invalid context limits")
    segments = []
    groups = []
    group = []
    chars = 0
    for start, end, source in rows:
        _require(len(segments) < MAX_ROWS, "transcript row budget exceeded")
        _require(type(start) is int and type(end) is int
                 and 0 <= start < end and _text(source)
                 and len(source) <= max_chars, "invalid or oversized source segment")
        _require(not segments or start >= segments[-1].start_ms,
                 "unordered transcript")
        if group and (len(group) >= max_rows or chars + len(source) > max_chars
                      or start - segments[-1].end_ms >= scene_gap_ms):
            groups.append(tuple(group))
            group, chars = [], 0
        segment = Segment(_id("s"), start, end, source)
        segments.append(segment)
        group.append(segment.id)
        chars += len(source)
    if group:
        groups.append(tuple(group))
    batches = []
    pos = 0
    for group in groups:
        end = pos + len(group)
        neighbors = segments[max(0, pos-context_rows):pos] + segments[end:end+context_rows]
        batches.append(Batch(_id("b"), group, tuple(s.id for s in neighbors)))
        pos = end
    actual = fingerprint(video, cancel)
    _require(expected_fingerprint is None or actual == expected_fingerprint,
             "source changed since recognition began")
    manifest = Manifest(_id("j"), _id("r"), source_language, target_language,
                        actual, tuple(segments), tuple(batches))
    _validate_export_budget(manifest)
    return manifest


def _validate_export_budget(manifest):
    validate_task_budgets(manifest)


@dataclass(frozen=True)
class Snapshot:
    manifest: Manifest
    generation: int = 0
    translations: tuple[tuple[str, str], ...] = ()
    confirmed: bool = False
    plan: dict | None = None

    @property
    def missing_ids(self):
        present = dict(self.translations)
        return tuple(s.id for s in self.manifest.segments if s.id not in present)

    @property
    def status(self):
        if self.missing_ids:
            return "PARTIAL" if self.translations else "WAITING_EXTERNAL_TRANSLATION"
        return "CONFIRMED" if self.confirmed else "READY_FOR_REVIEW"


def _deserialize(payload):
    data = json.loads(payload)
    m = data["manifest"]
    manifest = Manifest(m["job_id"], m["transcript_revision"], m["source_language"],
                        m["target_language"], m["source_fingerprint"],
                        tuple(Segment(**s) for s in m["segments"]),
                        tuple(Batch(b["id"], tuple(b["segment_ids"]),
                                    tuple(b["context_ids"])) for b in m["batches"]))
    ids, _ = _index(manifest)
    translations = tuple(tuple(row) for row in data["translations"])
    values = dict(translations)
    _require(len(values) == len(translations) and
             all(i in ids and _text(t) for i,t in translations), "invalid stored translation")
    _require(type(data["generation"]) is int and data["generation"] >= 0
             and type(data["confirmed"]) is bool, "invalid stored generation")
    snapshot = Snapshot(manifest, data["generation"], translations, data["confirmed"], data.get("plan"))
    _require(not snapshot.confirmed or not snapshot.missing_ids, "invalid stored confirmation")
    return snapshot


class ExternalStore:
    """One trusted local database path per job. SQLite serializes writers.

    All mutations require the expected generation and matching source bytes.
    External envelope fields never select paths or execute code.
    """
    def __init__(self, path, cancel=None):
        self.cancel = cancel
        self.path = Path(path).absolute()

    @contextmanager
    def _transaction(self, *, create=False, write=False):
        uri = self.path.as_uri() + ("?mode=rwc" if create else "?mode=rw")
        conn = sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)
        try:
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _append(conn, snapshot):
        payload = json.dumps(asdict(snapshot), ensure_ascii=False)
        size = len(payload.encode("utf-8"))
        _require(size <= MAX_SNAPSHOT_BYTES, "snapshot byte budget exceeded")
        used = conn.execute("SELECT COALESCE(SUM(length(CAST(payload AS BLOB))),0) FROM snapshots").fetchone()[0]
        _require(used + size <= MAX_HISTORY_BYTES, "history byte budget exceeded; archive required")
        conn.execute("INSERT INTO snapshots(generation,payload) VALUES(?,?)",
                     (snapshot.generation, payload))

    @staticmethod
    def _load(conn, generation=None):
        if generation is None:
            row = conn.execute("SELECT generation,payload FROM snapshots ORDER BY generation DESC LIMIT 1").fetchone()
        else:
            row = conn.execute("SELECT generation,payload FROM snapshots WHERE generation=?",
                               (generation,)).fetchone()
        _require(row is not None, "unknown snapshot")
        snapshot = _deserialize(row[1])
        _require(snapshot.generation == row[0], "stored generation mismatch")
        return snapshot

    def _check_source(self, manifest, video):
        _require(manifest.source_fingerprint == fingerprint(video, self.cancel), "source fingerprint mismatch")

    def create(self, manifest, video, *, metadata=None, initial=None):
        _validate_export_budget(manifest)
        self._check_source(manifest, video)
        with self._transaction(create=True, write=True) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS snapshots(generation INTEGER PRIMARY KEY,payload TEXT NOT NULL)")
            _require(conn.execute("SELECT 1 FROM snapshots LIMIT 1").fetchone() is None,
                     "job already exists")
            if metadata is not None:
                conn.execute("CREATE TABLE job(id TEXT PRIMARY KEY, metadata TEXT NOT NULL)")
                conn.execute("INSERT INTO job VALUES(?,?)", (manifest.job_id, json.dumps(metadata)))
            values = initial or {}
            _require(all(_text(text) for text in values.values()), "invalid initial translation")
            snapshot = Snapshot(manifest, translations=tuple(
                (x.id, values[x.id]) for x in manifest.segments if x.id in values))
            self._append(conn, snapshot)
            return snapshot

    def read(self):
        with self._transaction() as conn:
            return self._load(conn)

    def _current(self, conn, video, expected_generation):
        s = self._load(conn)
        if type(expected_generation) is not int or expected_generation != s.generation:
            raise ConflictError("stale generation")
        self._check_source(s.manifest, video)
        return s

    def merge(self, raw, video, expected_generation, *, accepted_conflicts=None):
        with self._transaction(write=True) as conn:
            s = self._current(conn, video, expected_generation)
            if s.plan:
                from .exchange import batches
                from .external_contract import validate_result, decode_result
                parsed = validate_result(decode_result(raw), s.manifest, batches(s))
            else:
                parsed = parse_result(raw, s.manifest)
            values = dict(s.translations)
            conflicts = {i: (values[i], text) for i,text in parsed.translations
                         if i in values and values[i] != text}
            if conflicts != (accepted_conflicts or {}):
                raise ConflictError("translation conflict; review exact changes", conflicts)
            values.update(parsed.translations)
            ordered = tuple((x.id, values[x.id]) for x in s.manifest.segments if x.id in values)
            if ordered == s.translations:
                return s
            updated = replace(s, generation=s.generation+1, translations=ordered, confirmed=False)
            self._append(conn, updated)
            return updated

    def edit_translations(self, edits, video, expected_generation, *, manual=True):
        with self._transaction(write=True) as conn:
            s = self._current(conn, video, expected_generation)
            ids = {x.id for x in s.manifest.segments}
            _require(all(k in ids and _text(v) for k, v in edits.items()), "invalid edits")
            values = dict(s.translations)
            values.update(edits)
            rows = tuple((x.id, values[x.id]) for x in s.manifest.segments if x.id in values)
            if rows == s.translations:
                return s
            m = s.manifest
            if manual:
                m = replace(m, transcript_revision=_id("r"))
            updated = Snapshot(m, s.generation+1, rows, False, None if manual else s.plan)
            self._append(conn, updated)
            return updated

    def confirm(self, video, expected_generation):
        with self._transaction(write=True) as conn:
            s = self._current(conn, video, expected_generation)
            _require(not s.missing_ids, "translation incomplete")
            if s.confirmed:
                return s
            updated = replace(s, generation=s.generation+1, confirmed=True)
            self._append(conn, updated)
            return updated

    def confirmed_rows(self, video, expected_generation):
        """Return verified rows for downstream; caller must guard later source use."""
        with self._transaction() as conn:
            s = self._current(conn, video, expected_generation)
            _require(s.confirmed and not s.missing_ids, "translation not confirmed")
            values = dict(s.translations)
            return [dict(start=x.start_ms/1000, end=x.end_ms/1000,
                         source=x.source, translated=values[x.id])
                    for x in s.manifest.segments]

    def revise(self, edits, video, expected_generation):
        """Text-only correction; preserve IDs and timing, invalidate old exports."""
        with self._transaction(write=True) as conn:
            s = self._current(conn, video, expected_generation)
            ids, _ = _index(s.manifest)
            _require(isinstance(edits, dict) and bool(edits)
                     and all(i in ids and _text(t) for i, t in edits.items()),
                     "invalid transcript edits")
            changed = {i: t for i, t in edits.items() if ids[i].source != t}
            if not changed:
                return s
            segments = tuple(replace(x, source=changed[x.id]) if x.id in changed
                             else x for x in s.manifest.segments)
            manifest = replace(s.manifest, transcript_revision=_id("r"), segments=segments)
            _validate_export_budget(manifest)
            updated = Snapshot(manifest, s.generation+1,
                               tuple((i,t) for i,t in s.translations if i not in changed))
            self._append(conn, updated)
            return updated

    def rollback(self, generation, video, expected_generation):
        with self._transaction(write=True) as conn:
            s = self._current(conn, video, expected_generation)
            _require(type(generation) is int and 0 <= generation < s.generation,
                     "invalid rollback generation")
            old = self._load(conn, generation)
            _require(old.manifest.job_id == s.manifest.job_id
                     and old.manifest.source_fingerprint == s.manifest.source_fingerprint,
                     "rollback manifest mismatch")
            manifest = replace(old.manifest, transcript_revision=_id("r"))
            _validate_export_budget(manifest)
            updated = replace(old, manifest=manifest, generation=s.generation+1, confirmed=False, plan=None)
            self._append(conn, updated)
            return updated

    def export_missing(self, batch_id, video):
        s = self.read()
        from .exchange import prepare, render, batches
        batch = batches(s).get(batch_id)
        _require(batch is not None, "unknown batch id")
        pending = set(s.missing_ids).intersection(batch.segment_ids)
        _require(bool(pending), "batch already complete")
        planned = prepare(self, video, s.generation, mode="missing", selected=pending)
        _require(len(planned.plan["parts"]) == 1, "use multipart export")
        return next(render(planned)).decode("utf-8")
