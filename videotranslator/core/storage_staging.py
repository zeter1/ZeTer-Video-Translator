"""Private staging primitive; no migration publication or root activation.

Caller must hold all relevant writer locks and supply a private staging parent.
Ordinary directory staging rejects databases and foreign queue locks. SQLite has a separate path.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import time

from videotranslator.core.storage_locks import QueueMigrationLocks, StorageLockError


class StagingError(RuntimeError):
    pass


@dataclass(frozen=True)
class StagedFile:
    relative_path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class StagedDirectory:
    directory: Path
    files: tuple[StagedFile, ...]


def _checked_stat(path: Path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & 0x400 or
            path.resolve() != path):
        raise StagingError("Redirected storage path")
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise StagingError("Unsupported storage entry")
    return info


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, getattr(info, "st_birthtime_ns", None))


def _require_signature(actual, expected, message):
    # Report the mismatching fields without exposing filenames or metadata values.
    fields = ("device", "inode", "mode", "size", "mtime_ns", "ctime_ns", "birthtime_ns")
    changed = [name for name, a, b in zip(fields, actual, expected) if a != b]
    if len(actual) != len(expected):
        raise StagingError("Incompatible storage signatures")
    if changed:
        raise StagingError(f"{message}: {', '.join(changed)}")


def _require_open_signature(actual, expected, *, windows: bool):
    # On Windows path stat may expose creation time as ctime, whereas
    # fstat exposes metadata change time (CPython issue #157671).
    # Compare creation time separately and retain strict same-API ctime
    # checks before/after copying. Do not tolerate inode/size/mtime changes.
    if not expected[1] or not actual[1]:
        raise StagingError("Source file identity unavailable")
    if windows:
        actual = (*actual[:5], expected[5], actual[6])
    _require_signature(actual, expected, "Source changed while opening")


def _queue_lock_for_source(source: Path, queue_locks: QueueMigrationLocks | None):
    if queue_locks is None:
        return None
    if not isinstance(queue_locks, QueueMigrationLocks):
        raise StagingError("Expected a held queue migration scope")
    try:
        lock_path = queue_locks.owned_lock_path(source.parent)
        if lock_path.parent.parent != source:
            raise StagingError("Queue lock exclusion requires the exact queue directory")
        return lock_path
    except StorageLockError as exc:
        raise StagingError("Cannot verify owned queue lock") from exc


def _cleanup_failed_stage(stage: Path, error: BaseException):
    try:
        shutil.rmtree(stage)
    except OSError as cleanup:
        error.add_note(f"Private stage cleanup failed: {type(cleanup).__name__} (errno={cleanup.errno})")


def _inventory(root: Path, *, queue_locks: QueueMigrationLocks | None = None,
               database_entries: frozenset[Path] = frozenset()):
    owned = _queue_lock_for_source(root, queue_locks)
    entries = {}
    pending = [root]
    while pending:
        path = pending.pop()
        info = _checked_stat(path)
        if path == owned:
            _queue_lock_for_source(root, queue_locks)
            continue
        relative = path.relative_to(root)
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise StagingError("Hardlinked storage file requires review")
        entries[relative] = _signature(info)
        if stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
        else:
            if relative in database_entries:
                continue
            name = path.name.lower()
            if (name == ".application.lock" or
                    name.endswith(("-wal", "-shm", "-journal", ".db", ".sqlite", ".sqlite3"))):
                raise StagingError("Database or queue lock requires dedicated migration")
    _queue_lock_for_source(root, queue_locks)
    return entries


def _copy_verified(source: Path, target: Path, signature, *, allow_sqlite: bool = False) -> StagedFile:
    _require_signature(_signature(_checked_stat(source)), signature, "Source changed before copy")
    digest = hashlib.sha256()
    count = 0
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(source, flags), "rb") as reader:
        opened = _signature(os.fstat(reader.fileno()))
        _require_open_signature(opened, signature, windows=os.name == "nt")
        _require_signature(_signature(_checked_stat(source)), signature, "Source path changed while opening")
        with target.open("xb") as writer:
            while chunk := reader.read(1024 * 1024):
                if not allow_sqlite and count == 0 and chunk.startswith(b"SQLite format 3\x00"):
                    raise StagingError("SQLite backup API required")
                writer.write(chunk)
                digest.update(chunk)
                count += len(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        _require_signature(_signature(os.fstat(reader.fileno())), opened, "Source changed during copy")
        _require_signature(_signature(_checked_stat(source)), signature, "Source path changed during copy")
    with target.open("rb") as reader:
        actual = hashlib.file_digest(reader, "sha256").hexdigest()
    if count != signature[3] or target.stat().st_size != count or actual != digest.hexdigest():
        raise StagingError("Staged data integrity mismatch")
    return StagedFile(target.name, count, actual)



def verify_staged_directory(stage: Path, files: tuple[StagedFile, ...], directories=()):
    """Verify the complete private output, including empty directories.

    A manifest is not permission to publish; caller must still exclude writers,
    validate application schemas and commit the transaction safely.
    """
    stage = Path(stage).absolute()
    expected_dirs = {Path(p) for p in directories} | {Path()}
    expected_files = {}
    for entry in files:
        relative = Path(entry.relative_path)
        if (relative.anchor or not relative.parts or ".." in relative.parts or
                any(":" in part for part in relative.parts) or relative in expected_files):
            raise StagingError("Invalid staged manifest path")
        expected_files[relative] = entry
        expected_dirs.update(relative.parents)
    if any(p.anchor or ".." in p.parts or any(":" in part for part in p.parts)
           for p in expected_dirs) or expected_dirs.intersection(expected_files):
        raise StagingError("Invalid staged directory manifest")
    found_files, found_dirs = set(), set()
    pending = [stage]
    while pending:
        path = pending.pop()
        relative = path.relative_to(stage)
        info = _checked_stat(path)
        if stat.S_ISDIR(info.st_mode):
            if relative not in expected_dirs:
                raise StagingError("Unexpected staged directory")
            found_dirs.add(relative)
            pending.extend(path.iterdir())
        else:
            entry = expected_files.get(relative)
            if entry is None or info.st_nlink != 1 or info.st_size != entry.size:
                raise StagingError("Unexpected staged file or size")
            before = _signature(info)
            with path.open("rb") as reader:
                opened = _signature(os.fstat(reader.fileno()))
                _require_open_signature(opened, before, windows=os.name == "nt")
                actual = hashlib.file_digest(reader, "sha256").hexdigest()
                _require_signature(_signature(os.fstat(reader.fileno())), opened,
                                   "Staged file changed while hashing")
            _require_signature(_signature(_checked_stat(path)), before,
                               "Staged path changed while hashing")
            if actual != entry.sha256:
                raise StagingError("Staged data integrity mismatch")
            found_files.add(relative)
    if found_files != set(expected_files) or found_dirs != expected_dirs:
        raise StagingError("Incomplete staged output")


def stage_directory(source: Path, staging_parent: Path, *, reserve_bytes: int = 1024 ** 3,
                    queue_locks: QueueMigrationLocks | None = None) -> StagedDirectory:
    """Copy an ordinary directory to a new private stage; never publish or replace.

    Locks, schema validation, persistent journal and crash recovery belong to the
    migration coordinator. Source signatures are an additional change detector,
    not a substitute for writer exclusion. A held queue scope permits exclusion
    of only its exact legacy lock; it is not proof of other writer exclusion.
    On handled failure remove our stage.
    """
    source = Path(source).absolute()
    staging_parent = Path(staging_parent).absolute()
    if reserve_bytes < 0:
        raise ValueError("Negative space reserve")
    if not all(stat.S_ISDIR(_checked_stat(p).st_mode) for p in (source, staging_parent)):
        raise StagingError("Expected existing directories")
    if source.is_relative_to(staging_parent) or staging_parent.is_relative_to(source):
        raise StagingError("Overlapping source and staging paths")
    entries = _inventory(source, queue_locks=queue_locks)
    required = sum(s[3] for s in entries.values() if stat.S_ISREG(s[2]))
    if shutil.disk_usage(staging_parent).free < required + reserve_bytes:
        raise StagingError("Insufficient space for staging")
    stage = Path(tempfile.mkdtemp(prefix=".vt-migration-", dir=staging_parent))
    files = []
    try:
        _queue_lock_for_source(source, queue_locks)
        for relative, signature in sorted(entries.items(), key=lambda item: (len(item[0].parts), item[0].as_posix())):
            if not relative.parts:
                continue
            target = stage / relative
            if stat.S_ISDIR(signature[2]):
                target.mkdir()
            else:
                result = _copy_verified(source / relative, target, signature)
                files.append(StagedFile(relative.as_posix(), result.size, result.sha256))
        verify_staged_directory(stage, tuple(files),
                                (p for p, s in entries.items() if stat.S_ISDIR(s[2])))
        if _inventory(source, queue_locks=queue_locks) != entries:
            raise StagingError("Source inventory changed during staging")
        return StagedDirectory(stage, tuple(files))
    except Exception as exc:
        _cleanup_failed_stage(stage, exc)
        raise



def stage_file(source: Path, staging_parent: Path, *,
               reserve_bytes: int = 1024 ** 3) -> StagedDirectory:
    """Stage a standalone ordinary file (e.g. settings/glossary), not a DB.

    Caller must exclude all writers and validate the application schema.
    Never replace the source or publish the staged file.
    """
    source = Path(source).absolute()
    staging_parent = Path(staging_parent).absolute()
    if reserve_bytes < 0:
        raise ValueError("Negative space reserve")
    info = _checked_stat(source)
    if not stat.S_ISREG(info.st_mode) or not stat.S_ISDIR(_checked_stat(staging_parent).st_mode):
        raise StagingError("Expected ordinary file and existing staging directory")
    if source.is_relative_to(staging_parent) or staging_parent.is_relative_to(source.parent):
        raise StagingError("Overlapping source and staging paths")
    name = source.name.lower()
    if (name == ".application.lock" or
            name.endswith(("-wal", "-shm", "-journal", ".db", ".sqlite", ".sqlite3"))):
        raise StagingError("Database or queue lock requires dedicated migration")
    if info.st_nlink != 1:
        raise StagingError("Hardlinked storage file requires review")
    signature = _signature(info)
    if shutil.disk_usage(staging_parent).free < signature[3] + reserve_bytes:
        raise StagingError("Insufficient space for staging")
    stage = Path(tempfile.mkdtemp(prefix=".vt-migration-", dir=staging_parent))
    try:
        result = _copy_verified(source, stage / source.name, signature)
        _require_signature(_signature(_checked_stat(source)), signature,
                           "Source changed after staging")
        verify_staged_directory(stage, (result,))
        return StagedDirectory(stage, (result,))
    except Exception as exc:
        _cleanup_failed_stage(stage, exc)
        raise


def _sqlite_inventory(source: Path):
    entries = {}
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = source.with_name(source.name + suffix)
        try:
            info = _checked_stat(path)
        except FileNotFoundError:
            if not suffix:
                raise
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or suffix == "-journal":
            raise StagingError("SQLite sidecar requires dedicated review")
        entries[suffix] = _signature(info)
    if "-shm" in entries and "-wal" not in entries:
        raise StagingError("SQLite shared memory without WAL requires review")
    return entries


def stage_sqlite_database(source: Path, staging_parent: Path, *,
                          reserve_bytes: int = 1024 ** 3,
                          timeout_seconds: float = 300) -> StagedDirectory:
    """Backup a quiescent SQLite DB, preserving committed WAL data.

    Never open SQLite on the source: copy DB/WAL to private scratch first and
    let SQLite reconstruct its own SHM there. All writer locks are required
    from the caller; a rollback journal is not automatically recovered.
    Publication, schema-specific validation and crash cleanup are separate.
    """
    source = Path(source).absolute()
    staging_parent = Path(staging_parent).absolute()
    if reserve_bytes < 0 or timeout_seconds <= 0:
        raise ValueError("Invalid SQLite staging limit")
    if not stat.S_ISDIR(_checked_stat(staging_parent).st_mode):
        raise StagingError("Expected existing staging directory")
    if source.parent.is_relative_to(staging_parent) or staging_parent.is_relative_to(source.parent):
        raise StagingError("Overlapping SQLite source and staging paths")
    entries = _sqlite_inventory(source)
    required = 2 * sum(s[3] for suffix, s in entries.items() if suffix in ("", "-wal"))
    if shutil.disk_usage(staging_parent).free < required + reserve_bytes:
        raise StagingError("Insufficient space for SQLite backup")
    stage = Path(tempfile.mkdtemp(prefix=".vt-migration-", dir=staging_parent))
    try:
        raw = Path(tempfile.mkdtemp(prefix=".raw-", dir=stage))
        for suffix in ("", "-wal"):
            if suffix in entries:
                name = source.name + suffix
                _copy_verified(source.with_name(name), raw / name, entries[suffix], allow_sqlite=True)
        if _sqlite_inventory(source) != entries:
            raise StagingError("SQLite source changed during staging")
        raw_db = raw / source.name
        with raw_db.open("rb") as reader:
            if reader.read(16) != b"SQLite format 3\x00":
                raise StagingError("Invalid SQLite header")
        target = stage / source.name
        deadline = time.monotonic() + timeout_seconds

        def progress(status, remaining, total):
            if time.monotonic() > deadline:
                raise StagingError("SQLite backup timed out")

        with closing(sqlite3.connect(raw_db, timeout=1)) as original:
            with closing(sqlite3.connect(target, timeout=1)) as backup:
                backup.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
                original.backup(backup, pages=128, progress=progress, sleep=0.1)
                if backup.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                    raise StagingError("Unable to finalize standalone SQLite backup")
                if backup.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise StagingError("SQLite backup integrity check failed")
        shutil.rmtree(raw)
        if list(stage.iterdir()) != [target]:
            raise StagingError("Unexpected SQLite backup sidecars")
        if _sqlite_inventory(source) != entries:
            raise StagingError("SQLite source changed during backup")
        with target.open("r+b") as reader:
            actual = hashlib.file_digest(reader, "sha256").hexdigest()
            os.fsync(reader.fileno())
        files = (StagedFile(target.name, target.stat().st_size, actual),)
        verify_staged_directory(stage, files)
        return StagedDirectory(stage, files)
    except Exception as exc:
        _cleanup_failed_stage(stage, exc)
        raise


def stage_mixed_directory(source: Path, staging_parent: Path, *, databases,
                          reserve_bytes: int = 1024 ** 3,
                          queue_locks: QueueMigrationLocks | None = None) -> StagedDirectory:
    """Stage ordinary files and explicitly identified SQLite groups together.

    Relative database paths must come from reviewed application inventory.
    Unknown databases/sidecars, rollback journals and hardlinks fail closed.
    Caller must exclude all writers for the entire operation; queue scope
    only proves ownership of the legacy queue locks. This is not publication,
    application schema validation, a durable transaction or crash recovery.
    """
    source = Path(source).absolute()
    staging_parent = Path(staging_parent).absolute()
    if reserve_bytes < 0:
        raise ValueError("Negative space reserve")
    if not all(stat.S_ISDIR(_checked_stat(p).st_mode) for p in (source, staging_parent)):
        raise StagingError("Expected existing directories")
    if source.is_relative_to(staging_parent) or staging_parent.is_relative_to(source):
        raise StagingError("Overlapping source and staging paths")

    db_paths = set()
    groups = {}
    suffixes = ("", "-wal", "-shm", "-journal")
    for value in databases:
        relative = Path(value)
        if (relative.anchor or not relative.parts or ".." in relative.parts or
                any(":" in part for part in relative.parts) or relative in db_paths or
                relative.name.lower() == ".application.lock" or
                relative.name.lower().endswith(("-wal", "-shm", "-journal"))):
            raise StagingError("Invalid or duplicate relative database path")
        db_paths.add(relative)
        for suffix in suffixes:
            member = relative.with_name(relative.name + suffix)
            if member in groups:
                raise StagingError("Overlapping SQLite groups")
            groups[member] = relative
    if not db_paths:
        raise StagingError("Mixed staging requires explicit database inventory")

    allowed = frozenset(groups)
    entries = _inventory(source, queue_locks=queue_locks, database_entries=allowed)

    def verify_database(relative):
        expected = {}
        for suffix in suffixes:
            member = relative.with_name(relative.name + suffix)
            if member in entries:
                signature = entries[member]
                if not stat.S_ISREG(signature[2]):
                    raise StagingError("SQLite group contains a non-file")
                expected[suffix] = signature
        if "" not in expected:
            raise StagingError("Declared SQLite database missing")
        if _sqlite_inventory(source / relative) != expected:
            raise StagingError("SQLite group changed since mixed inventory")
        return expected

    required = sum(signature[3] for relative, signature in entries.items()
                   if relative not in allowed and stat.S_ISREG(signature[2]))
    for relative in db_paths:
        group = verify_database(relative)
        required += 2 * sum(group[suffix][3] for suffix in ("", "-wal") if suffix in group)
    if shutil.disk_usage(staging_parent).free < required + reserve_bytes:
        raise StagingError("Insufficient space for mixed staging")

    stage = Path(tempfile.mkdtemp(prefix=".vt-migration-", dir=staging_parent))
    files = []
    try:
        for relative, signature in sorted(entries.items(), key=lambda item: (len(item[0].parts), item[0].as_posix())):
            _queue_lock_for_source(source, queue_locks)
            if not relative.parts:
                continue
            target = stage / relative
            if relative in db_paths:
                verify_database(relative)
                snapshot = stage_sqlite_database(source / relative, stage, reserve_bytes=reserve_bytes)
                _queue_lock_for_source(source, queue_locks)
                verify_database(relative)
                entry, = snapshot.files
                if entry.relative_path != relative.name or target.exists():
                    raise StagingError("Unexpected SQLite staging destination")
                # Only private, same-volume paths. No source or live target rename.
                (snapshot.directory / relative.name).rename(target)
                snapshot.directory.rmdir()
                files.append(StagedFile(relative.as_posix(), entry.size, entry.sha256))
            elif relative in allowed:
                # A known sidecar is accounted for in the SQLite backup only.
                continue
            elif stat.S_ISDIR(signature[2]):
                target.mkdir()
            else:
                result = _copy_verified(source / relative, target, signature)
                files.append(StagedFile(relative.as_posix(), result.size, result.sha256))
        try:
            verify_staged_directory(stage, tuple(files),
                                    (p for p, s in entries.items() if stat.S_ISDIR(s[2])))
        except StagingError as exc:
            raise StagingError(f"Mixed stage integrity mismatch: {exc}") from exc
        if _inventory(source, queue_locks=queue_locks, database_entries=allowed) != entries:
            raise StagingError("Source inventory changed during mixed staging")
        return StagedDirectory(stage, tuple(files))
    except Exception as exc:
        _cleanup_failed_stage(stage, exc)
        raise
