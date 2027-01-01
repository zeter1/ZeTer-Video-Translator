"""Private, restart-inspectable migration preparation.

This module never publishes to live destinations or selects a runtime root.
The caller must hold all real application writer locks and supply owner and
schema verification. No default proof or automatic cleanup is provided.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile

from videotranslator.core.storage_locks import QueueMigrationLocks
from videotranslator.core.storage_review import (
    MigrationReview, _check_path, review_legacy_storage,
)
from videotranslator.core.storage_staging import (
    StagedFile, StagedDirectory, StagingError, stage_directory, stage_file,
    stage_mixed_directory, verify_staged_directory,
)


_PREFIX = ".vt-transaction-"
_MANIFEST = "manifest.json"
_UNVERIFIED = "writer_exclusion_and_application_schema_unverified"
_SPACE_ISSUES = {"insufficient_space", "space_unavailable"}


@dataclass(frozen=True)
class PreparedMigration:
    directory: Path
    review: MigrationReview


@dataclass(frozen=True)
class TransactionInspection:
    state: str
    staged_categories: int
    # Even "prepared" is only verified private data, not a live commit.
    may_activate: bool = False


def _sync_directory(path: Path):
    # Directory fsync is available on POSIX. On Windows the journal move uses
    # MOVEFILE_WRITE_THROUGH; power-loss persistence is not assumed, and every
    # restart validates the actual directory and all bytes before reuse.
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _replace_journal(source, target):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
        move.restype = wintypes.BOOL
        if not move(str(source), str(target), 0x1 | 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.replace(source, target)


def _write_journal(root: Path, manifest):
    fd, name = tempfile.mkstemp(prefix=".journal-", suffix=".tmp", dir=root)
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as writer:
            json.dump(manifest, writer, ensure_ascii=False, sort_keys=True, allow_nan=False)
            writer.flush()
            os.fsync(writer.fileno())
        _replace_journal(path, root / _MANIFEST)
        _sync_directory(root)
    finally:
        path.unlink(missing_ok=True)


def _plan_record(item, destination):
    return {
        "category": item.entry.category,
        "source": str(item.entry.source),
        "destination": item.entry.destination.relative_to(destination).as_posix(),
        "files": [asdict(f) for f in item.files],
        "directories": list(item.directories),
        "databases": list(item.databases),
    }


def _require_review(review, *, ignore_space=False):
    ignored = {_UNVERIFIED} | (_SPACE_ISSUES if ignore_space else set())
    if not review.items or set(review.issues) - ignored:
        raise StagingError("Migration review has unresolved structural conflicts")


def _owners(review, destination, queue_locks, owner_guard):
    for item in review.items:
        entry = item.entry
        if entry.category == "translated_texts":
            if not isinstance(queue_locks, QueueMigrationLocks):
                raise StagingError("Queue migration requires live compatible locks")
            queue_locks.owned_lock_path(entry.source.parent)
            queue_locks.owned_lock_path(destination)
        if owner_guard(entry) is not True:
            raise StagingError("Application writer exclusion not verified")


def _directory_paths(item):
    return tuple(p for p in item.directories if p != ".")


def _validate_copy(item, stage, schema_validator):
    # Ordinary files must agree with the reviewed source hash. SQLite backup
    # bytes may differ from the raw DB/WAL group; schema validation is required.
    source = {f.relative_path: f for f in item.files if f.kind == "file"}
    expected = set(source) | set(item.databases)
    actual = {f.relative_path: f for f in stage.files}
    if set(actual) != expected or len(actual) != len(stage.files):
        raise StagingError("Stage differs from reviewed inventory")
    for relative, old in source.items():
        new = actual[relative]
        if (new.size, new.sha256) != (old.size, old.sha256):
            raise StagingError("Ordinary source changed since review")
    verify_staged_directory(stage.directory, stage.files, _directory_paths(item))
    if schema_validator(item, stage) is not True:
        raise StagingError("Application schema validation not verified")
    # Validators are read-only; a buggy validator must not alter staged bytes.
    verify_staged_directory(stage.directory, stage.files, _directory_paths(item))


def _sync_stage(stage, directories):
    for relative in sorted(directories, key=lambda x: len(Path(x).parts), reverse=True):
        _sync_directory(stage.directory / relative)
    _sync_directory(stage.directory)


def prepare_migration(entries, *, destination: Path, staging_parent: Path,
                      owner_guard, schema_validator, database_inventory=None,
                      queue_locks: QueueMigrationLocks | None = None,
                      reserve_bytes: int = 1024 ** 3) -> PreparedMigration:
    """Prepare a reviewed, verified private transaction under external guards.

    owner_guard and schema_validator are trusted application callbacks, not
    values read from the manifest/UI. They must prove ownership and schema for
    every category. This API has no production caller until those contracts
    exist. The original source and live destinations are never modified.
    """
    if not callable(owner_guard) or not callable(schema_validator):
        raise StagingError("Missing application migration proof")
    destination = Path(destination).absolute()
    staging_parent = Path(staging_parent).absolute()
    _check_path(destination)
    _check_path(staging_parent)
    if staging_parent != destination / "backups" or not staging_parent.is_dir():
        raise StagingError("Expected private backups parent in destination")
    entries = tuple(entries)
    inventory = {Path(k): tuple(v) for k, v in (database_inventory or {}).items()}

    review = review_legacy_storage(entries, destination=destination,
                                   database_inventory=inventory, queue_locks=queue_locks,
                                   reserve_bytes=reserve_bytes)
    _require_review(review)
    _owners(review, destination, queue_locks, owner_guard)
    root = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=staging_parent))
    _sync_directory(staging_parent)
    planned = [_plan_record(item, destination) for item in review.items]
    journal = {"version": 1, "id": root.name, "state": "preparing",
               "planned": planned, "stages": []}
    try:
        _write_journal(root, journal)
        for index, item in enumerate(review.items):
            _owners(review, destination, queue_locks, owner_guard)
            entry = item.entry
            scope = queue_locks if entry.category == "translated_texts" else None
            if entry.category in {"settings", "glossary"}:
                stage = stage_file(entry.source, root, reserve_bytes=reserve_bytes)
            elif item.databases:
                stage = stage_mixed_directory(entry.source, root, databases=item.databases,
                                              queue_locks=scope, reserve_bytes=reserve_bytes)
            else:
                stage = stage_directory(entry.source, root, queue_locks=scope,
                                        reserve_bytes=reserve_bytes)
            _owners(review, destination, queue_locks, owner_guard)
            _validate_copy(item, stage, schema_validator)
            _sync_stage(stage, _directory_paths(item))
            journal["stages"].append({
                "index": index, "directory": stage.directory.name,
                "files": [asdict(f) for f in stage.files],
                "directories": list(_directory_paths(item)),
            })
            _write_journal(root, journal)
        # Re-read source/destination state before recording preparedness.
        # Space is already allocated; do not require another full model copy.
        fresh = review_legacy_storage(entries, destination=destination,
                                      database_inventory=inventory, queue_locks=queue_locks,
                                      reserve_bytes=0)
        _require_review(fresh, ignore_space=True)
        if fresh.items != review.items or fresh.retained != review.retained:
            raise StagingError("Migration inventory changed before preparation")
        _owners(review, destination, queue_locks, owner_guard)
        journal["state"] = "prepared"
        _write_journal(root, journal)
        inspection = inspect_transaction(root, staging_parent=staging_parent)
        if inspection.state != "prepared":
            raise StagingError("Prepared transaction failed readback")
        _owners(review, destination, queue_locks, owner_guard)
        return PreparedMigration(root, review)
    except BaseException as exc:
        # Keep a visible, non-activatable record. A sudden process exit may leave
        # "preparing"; neither state authorizes cleanup or publication.
        try:
            journal["state"] = "blocked"
            _write_journal(root, journal)
        except Exception as journal_error:
            exc.add_note(f"Migration journal write failed: {type(journal_error).__name__}")
        raise


def _read_manifest(root, staging_parent):
    root, parent = Path(root).absolute(), Path(staging_parent).absolute()
    _check_path(parent)
    _check_path(root)
    if root.parent != parent or not root.name.startswith(_PREFIX) or not root.is_dir():
        raise StagingError("Invalid transaction directory")
    path = root / _MANIFEST
    _check_path(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise StagingError("Missing transaction journal")
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or type(data.get("version")) is not int or
            data["version"] != 1 or data.get("id") != root.name or
            data.get("state") not in {"preparing", "blocked", "prepared"} or
            not isinstance(data.get("planned"), list) or not isinstance(data.get("stages"), list)):
        raise StagingError("Unsupported transaction journal")
    return root, data


def _read_stages(root, data):
    if not data["planned"] or len(data["planned"]) != len(data["stages"]):
        raise StagingError("Incomplete transaction")
    names = {_MANIFEST}
    stages = []
    for index, stage in enumerate(data["stages"]):
        if not isinstance(stage, dict) or stage.get("index") != index:
            raise StagingError("Invalid transaction stage order")
        name = stage.get("directory")
        if (not isinstance(name, str) or not name.startswith(".vt-migration-") or
                name != Path(name).name or any(c in name for c in "/\\:") or name in names):
            raise StagingError("Unsafe transaction stage path")
        names.add(name)
        if not isinstance(stage.get("files"), list) or not isinstance(stage.get("directories"), list):
            raise StagingError("Invalid stage inventory")
        files = []
        for f in stage["files"]:
            if (not isinstance(f, dict) or not isinstance(f.get("relative_path"), str) or
                    "\\" in f["relative_path"] or type(f.get("size")) is not int or f["size"] < 0 or
                    not isinstance(f.get("sha256"), str) or len(f["sha256"]) != 64 or
                    any(c not in "0123456789abcdef" for c in f["sha256"])):
                raise StagingError("Invalid staged file metadata")
            files.append(StagedFile(f["relative_path"], f["size"], f["sha256"]))
        dirs = stage["directories"]
        if any(not isinstance(p, str) or "\\" in p for p in dirs):
            raise StagingError("Invalid staged directories")
        result = StagedDirectory(root / name, tuple(files))
        verify_staged_directory(result.directory, result.files, dirs)
        stages.append(result)
    if {p.name for p in root.iterdir()} != names:
        raise StagingError("Unexpected transaction contents")
    return tuple(stages)


def inspect_transaction(root: Path, *, staging_parent: Path) -> TransactionInspection:
    """Read-only crash/restart classification; never interprets journal source paths."""
    try:
        root, data = _read_manifest(root, staging_parent)
        if data["state"] != "prepared":
            return TransactionInspection(data["state"], len(data["stages"]))
        stages = _read_stages(root, data)
        return TransactionInspection("prepared", len(stages))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, RecursionError):
        return TransactionInspection("invalid", 0)


def revalidate_prepared_migration(root: Path, entries, *, destination: Path,
                                  staging_parent: Path, owner_guard, schema_validator,
                                  database_inventory=None, queue_locks=None) -> PreparedMigration:
    """Reuse a valid private stage after restart, with entirely fresh owner proof.

    The stored absolute source strings are compared with trusted discovery;
    they are never used as instructions to open or move arbitrary paths.
    """
    if not callable(owner_guard) or not callable(schema_validator):
        raise StagingError("Missing application migration proof")
    destination = Path(destination).absolute()
    staging_parent = Path(staging_parent).absolute()
    if staging_parent != destination / "backups":
        raise StagingError("Unexpected transaction parent")
    root, data = _read_manifest(root, staging_parent)
    if data["state"] != "prepared":
        raise StagingError("Transaction not prepared")
    stages = _read_stages(root, data)
    review = review_legacy_storage(tuple(entries), destination=destination,
                                   database_inventory=database_inventory, queue_locks=queue_locks,
                                   reserve_bytes=0)
    _require_review(review, ignore_space=True)
    if [_plan_record(item, destination) for item in review.items] != data["planned"]:
        raise StagingError("Source or migration plan changed since preparation")
    _owners(review, destination, queue_locks, owner_guard)
    for item, stage in zip(review.items, stages, strict=True):
        _validate_copy(item, stage, schema_validator)
        _owners(review, destination, queue_locks, owner_guard)
    return PreparedMigration(root, review)
