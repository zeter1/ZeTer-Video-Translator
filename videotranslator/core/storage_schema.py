"""Application-owned formats for migration review and private-stage validation.

These checks are a subset of schema proof, not a writer lock or activation
decision. Unknown checkpoint/model formats still require separate validation.
Never invoke mutating recovery loaders or open a live SQLite database.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3

from videotranslator.config import TASK_QUEUE_SCHEMA_VERSION, BATCH_RECOVERY_SCHEMA_VERSION
from videotranslator.core.storage_staging import StagingError, verify_staged_directory
from videotranslator.recovery.tasks import KNOWN_TASK_STATUSES
from videotranslator.translation.external_store import (
    MAX_HISTORY_BYTES, MAX_SNAPSHOT_BYTES, _deserialize,
)

_CHECKPOINTS = "Контрольные точки"
_EXTERNAL = re.compile(r"[0-9a-f]{64}\.sqlite")


def database_owner(relative: str) -> str | None:
    """Map only the exact paths created by workflow.Job and Visibility."""
    parts = PurePosixPath(relative).parts
    if "\\" in relative or PurePosixPath(relative).as_posix() != relative:
        return None
    if parts == (_CHECKPOINTS, "exchange_visibility.sqlite"):
        return "visibility"
    if (len(parts) == 3 and parts[:2] == (_CHECKPOINTS, "external-v1")
            and _EXTERNAL.fullmatch(parts[2])):
        return "external"
    return None


def known_database_inventory(entry, *, queue_locks) -> tuple[str, ...]:
    """Enumerate known queue DB names, not guessed SQLite extensions.

    Unknown databases are still rejected by storage_review; this function never
    opens source databases, and does not prove all their writers are excluded.
    """
    if entry.category != "translated_texts" or entry.retained:
        return ()
    from videotranslator.core.storage_review import _check_path
    queue_locks.owned_lock_path(entry.source.parent)
    base = entry.source / _CHECKPOINTS
    external = base / "external-v1"
    result = []
    for path in (base, external):
        _check_path(path)
    visibility = base / "exchange_visibility.sqlite"
    _check_path(visibility)
    if visibility.exists():
        result.append(visibility.relative_to(entry.source).as_posix())
    if external.exists():
        if not external.is_dir():
            raise StagingError("External job directory is not a directory")
        for path in external.iterdir():
            relative = path.relative_to(entry.source).as_posix()
            if database_owner(relative) == "external":
                _check_path(path)
                result.append(relative)
    queue_locks.owned_lock_path(entry.source.parent)
    return tuple(sorted(result))


def _require(ok, message):
    if not ok:
        raise StagingError(message)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise StagingError("Non-finite JSON constant")


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant)


def _object(path):
    data = _json(path.read_text(encoding="utf-8-sig"))
    _require(isinstance(data, dict), "Expected JSON object")
    return data


def _identity(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _batch(data):
    _require(isinstance(data, dict) and _identity(data.get("batch_id"))
             and isinstance(data.get("files"), list), "Invalid batch identity or files")
    for row in data["files"]:
        _require(isinstance(row, dict) and isinstance(row.get("input"), dict)
                 and isinstance(row["input"].get("path"), str),
                 "Invalid batch file record")


def _queue(data):
    _require(type(data.get("schema_version")) is int
             and data["schema_version"] == TASK_QUEUE_SCHEMA_VERSION
             and isinstance(data.get("tasks"), list), "Unsupported queue schema")
    seen = set()
    for task in data["tasks"]:
        _require(isinstance(task, dict) and _identity(task.get("task_id"))
                 and task.get("task_id") not in seen
                 and task.get("status") in KNOWN_TASK_STATUSES,
                 "Invalid or duplicate queue task")
        batch = task.get("batch_state")
        _batch(batch)
        _require(batch["batch_id"] == task["task_id"], "Queue/batch identity mismatch")
        seen.add(task["task_id"])
    if "known_task_batch_ids" in data:
        _require(isinstance(data["known_task_batch_ids"], list)
                 and all(_identity(x) for x in data["known_task_batch_ids"]),
                 "Invalid historical task identities")


def _table(db, table, expected):
    # Table names here are constants, never journal or database inputs.
    rows = db.execute("PRAGMA table_info(" + table + ")").fetchall()
    actual = [(r[1], r[2].upper(), r[3], r[5]) for r in rows]
    _require(actual == expected, "Unexpected application database schema")


def _visibility(db):
    _table(db, "visibility", [
        ("job_id", "TEXT", 0, 1), ("archived", "INTEGER", 1, 0),
        ("completed", "INTEGER", 1, 0)])
    for key, archived, completed in db.execute("SELECT job_id,archived,completed FROM visibility"):
        _require(_identity(key) and type(archived) is int and archived in (0, 1)
                 and type(completed) is int and completed in (0, 1),
                 "Invalid visibility record")


def _external(db, name):
    _table(db, "job", [("id", "TEXT", 0, 1), ("metadata", "TEXT", 1, 0)])
    _table(db, "snapshots", [("generation", "INTEGER", 0, 1), ("payload", "TEXT", 1, 0)])
    jobs = db.execute("SELECT id,metadata FROM job LIMIT 2").fetchall()
    _require(len(jobs) == 1 and _identity(jobs[0][0]), "Invalid external job identity")
    job_id, raw = jobs[0]
    info = _json(raw)
    _require(isinstance(info, dict) and _identity(info.get("video"))
             and "stream" in info and isinstance(info.get("flags"), dict)
             and isinstance(info.get("notice"), str) and "duration" in info,
             "Invalid external job metadata")
    size = 0
    count = 0
    first = None
    for generation, raw in db.execute("SELECT generation,payload FROM snapshots ORDER BY generation"):
        _require(type(generation) is int and generation == count and isinstance(raw, str),
                 "Invalid external snapshot sequence")
        length = len(raw.encode("utf-8"))
        size += length
        _require(length <= MAX_SNAPSHOT_BYTES and size <= MAX_HISTORY_BYTES,
                 "External history exceeds supported budget")
        _json(raw)  # Reject ambiguous JSON before the application parser.
        snap = _deserialize(raw)
        manifest = snap.manifest
        identity = (manifest.job_id, manifest.source_fingerprint, manifest.target_language)
        _require(snap.generation == generation and manifest.job_id == job_id,
                 "External snapshot identity mismatch")
        if first is None:
            first = identity
            key = json.dumps([os.path.normcase(info["video"]), manifest.target_language, info["stream"]])
            _require(hashlib.sha256(key.encode()).hexdigest() + ".sqlite" == name,
                     "External database filename identity mismatch")
        _require(first == identity, "External snapshot changed job or source identity")
        count += 1
    _require(count > 0, "Empty external snapshot history")


def _database(path, owner):
    # Staging materializes a standalone SQLite backup in DELETE mode. immutable
    # is appropriate ONLY here, after the complete stage has been verified.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        _require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                 "Private database integrity check failed")
        objects = set(db.execute("SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
        expected = ({("table", "visibility")} if owner == "visibility"
                    else {("table", "job"), ("table", "snapshots")})
        _require(objects == expected, "Unexpected application database objects")
        if owner == "visibility":
            _visibility(db)
        else:
            _external(db, path.name)


def validate_known_stage_formats(item, stage) -> tuple[str, ...]:
    """Validate recognized application formats in a verified private stage.

    Return paths actually checked; unrecognized files are intentionally NOT
    certified. Caller must separately prove all remaining format contracts.
    """
    verify_staged_directory(stage.directory, stage.files,
                            tuple(p for p in item.directories if p != "."))
    checked = []
    try:
        for record in stage.files:
            relative = record.relative_path
            path = stage.directory / relative
            category = item.entry.category
            if relative in item.databases:
                owner = database_owner(relative) if category == "translated_texts" else None
                _require(owner is not None, "Database owner is unknown")
                _database(path, owner)
            elif category == "translated_texts" and relative == _CHECKPOINTS + "/translation_tasks.json":
                _queue(_object(path))
            elif category == "translated_texts" and relative == _CHECKPOINTS + "/latest_batch_recovery.json":
                data = _object(path)
                _require(type(data.get("schema_version")) is int
                         and data["schema_version"] == BATCH_RECOVERY_SCHEMA_VERSION,
                         "Unsupported batch recovery schema")
                _batch(data)
            elif (category == "glossary" or
                  category == "settings_directory" and relative == "translation_glossary.json"):
                _require(all(_identity(k) and isinstance(v, str) and bool(v.strip())
                             for k, v in _object(path).items()), "Invalid glossary")
            elif (category == "settings" or category == "settings_directory"
                  and relative == ".video_translator_max_quality_sync.json"):
                # Root shape only: do not certify every setting/override.
                _object(path)
                continue
            else:
                continue
            checked.append(relative)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, RecursionError) as exc:
        raise StagingError("Invalid application-owned staged format") from exc
    verify_staged_directory(stage.directory, stage.files,
                            tuple(p for p in item.directories if p != "."))
    return tuple(checked)


def validate_import_formats(item, stage):
    """Accept only recognized queue formats, validated media pairs and text exports."""
    from videotranslator.recovery.stages import _digest, _valid_asr, _valid_pauses, _check_audio
    from videotranslator.recovery.fragments import SCHEMA
    from videotranslator.recovery.translation import translation_segment_key
    from videotranslator.config import voice_artifact_version

    checked = set(validate_known_stage_formats(item, stage))
    if item.entry.category == "settings":
        return len(stage.files) == 1 and stage.files[0].relative_path == ".video_translator_max_quality_sync.json"
    files = {f.relative_path: f for f in stage.files}
    if item.entry.category == "models":
        _require(".manager.lock" in files, "Missing model store lock")
        for name in (*item.directories, *files):
            rel = PurePosixPath(name)
            _require(not any(p.endswith((".staging", ".previous", ".part", ".tmp"))
                             or p == ".staging_manifest.json" for p in rel.parts),
                     "Model transaction in progress")
            if rel.name == "install_manifest.json":
                manifest = _object(stage.directory / name)
                _require(manifest.get("schema") == 1 and _identity(manifest.get("model_id"))
                         and re.fullmatch(r"[a-f0-9]{64}", manifest.get("catalog_fingerprint", "")),
                         "Invalid model manifest")
            elif name == "manager_state.json":
                _object(stage.directory / name)
        return True
    if item.entry.category == "tts_cache":
        from videotranslator.config import TTS_CACHE_SCHEMA_VERSION
        for name, file in files.items():
            _require(file.size and re.fullmatch(r"[a-f0-9]{64}\.(json|mp3|wav)", name),
                     "Unknown or unfinished cache entry")
            stem = PurePosixPath(name).stem
            if name.endswith(".json"):
                _require(_object(stage.directory / name).get("schema_version") == TTS_CACHE_SCHEMA_VERSION
                         and any(stem+ext in files for ext in (".mp3", ".wav")), "Invalid cache metadata")
            else:
                _require(stem+".json" in files, "Incomplete cache entry")
        return True
    for name in files:
        if name in checked:
            continue
        rel = PurePosixPath(name)
        if len(rel.parts) == 1 and rel.suffix.lower() in {".txt", ".srt"}:
            checked.add(name)
            continue
        if rel.parts[0] != _CHECKPOINTS or rel.suffix != ".json":
            continue
        data = _object(stage.directory / name)
        if len(rel.parts) == 2:
            segments = data.get("segments")
            _require(data.get("schema_version") == 1 and isinstance(segments, list)
                     and isinstance(data.get("input"), dict)
                     and all(isinstance(s, dict) and isinstance(s.get("translated"), str)
                             and s.get("key") == translation_segment_key(s["start"], s["end"], s["source"])
                             for s in segments), "Invalid translation checkpoint")
        elif rel.parts[1] in {"stage-recovery-v1", "external-stages"}:
            payload = data.get("payload")
            _require(isinstance(payload, dict) and data.get("hash") == _digest(payload),
                     "Invalid recovery checksum")
            if rel.name == "asr.json":
                _require(_valid_asr(payload["result"]) and isinstance(payload["features"], dict),
                         "Invalid recognition")
            else:
                fragment = re.fullmatch(r"fragment-[0-9]{8}", rel.stem)
                media = rel.with_suffix(".mp4" if fragment else ".wav").as_posix()
                file = files.get(media)
                _require(file and file.size > 0 and file.size == payload.get("size")
                         and file.sha256 == payload.get("sha256"), "Invalid media checksum")
                if fragment:
                    _require(payload.get("schema") == SCHEMA and payload.get("index") == int(rel.stem[9:])
                             and isinstance(payload.get("stream"), dict), "Invalid fragment")
                else:
                    duration = float(payload["duration"])
                    _require(re.fullmatch(r"[a-f0-9]{64}", rel.stem)
                             and _valid_pauses(payload["pauses"], duration), "Invalid voice checkpoint")
                    _check_audio(stage.directory / media, duration, neutral_version=voice_artifact_version(payload))
                checked.add(media)
        else:
            continue
        checked.add(name)
    _require(checked == set(files), "Unknown or incomplete checkpoint")
    return True
