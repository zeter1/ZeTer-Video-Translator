"""Read-only, fail-closed review of discovered legacy storage.

No authorization to copy, publish or start the application is returned.
Even a structurally valid review requires application schema checks and
continuous writer exclusion. Unknown DBs are never guessed from extension.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import stat

from videotranslator.core.storage_locks import QueueMigrationLocks
from videotranslator.core.storage_migration import LegacyStorageEntry, _state
from videotranslator.core.storage_staging import (
    StagingError, _checked_stat, _inventory, _queue_lock_for_source,
    _require_open_signature, _require_signature, _signature, _sqlite_inventory,
)


_TARGETS = {
    "translated_texts": "translated_texts",
    "tts_cache": "tts_cache",
    "work": "work",
    "Логи проблем": "Логи проблем",
    "settings_directory": "settings",
    "settings": "settings/.video_translator_max_quality_sync.json",
    "glossary": "settings/translation_glossary.json",
    "models": "models",
}
_FILE_CATEGORIES = {"settings", "glossary"}
_SUFFIXES = ("", "-wal", "-shm", "-journal")


@dataclass(frozen=True)
class ReviewFile:
    relative_path: str
    kind: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ReviewedStorage:
    entry: LegacyStorageEntry
    files: tuple[ReviewFile, ...]
    directories: tuple[str, ...]
    databases: tuple[str, ...]
    required_bytes: int


@dataclass(frozen=True)
class MigrationReview:
    items: tuple[ReviewedStorage, ...]
    retained: tuple[LegacyStorageEntry, ...]
    issues: tuple[str, ...]
    required_bytes: int
    free_bytes: int | None
    # This review intentionally cannot authorize migration. The old application
    # may have writers outside the queue lock's contract.
    writer_exclusion_verified: bool = False


def _overlap(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def _check_path(path):
    if not path.is_absolute() or ".." in path.parts or path.resolve() != path:
        raise StagingError("Unsafe migration path")
    for parent in reversed(path.parents):
        try:
            if not stat.S_ISDIR(_checked_stat(parent).st_mode):
                raise StagingError("Non-directory migration ancestor")
        except FileNotFoundError:
            continue
    try:
        _checked_stat(path)
    except FileNotFoundError:
        pass


def _hash_source(path, signature):
    info = _checked_stat(path)
    if info.st_nlink != 1 or not stat.S_ISREG(info.st_mode):
        raise StagingError("Unsafe source file")
    _require_signature(_signature(info), signature, "Source changed before review")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as reader:
        opened = _signature(os.fstat(reader.fileno()))
        _require_open_signature(opened, signature, windows=os.name == "nt")
        magic = reader.read(16)
        reader.seek(0)
        digest = hashlib.file_digest(reader, "sha256").hexdigest()
        _require_signature(_signature(os.fstat(reader.fileno())), opened,
                           "Source changed during review")
    _require_signature(_signature(_checked_stat(path)), signature, "Source changed during review")
    return magic, digest


def _review_one(entry, db_values, queue_locks):
    source = entry.source
    directory = entry.category not in _FILE_CATEGORIES
    scope = queue_locks if entry.category == "translated_texts" else None
    databases, groups = set(), {}
    for value in db_values:
        relative = Path(value)
        if (not directory or relative.anchor or not relative.parts or ".." in relative.parts or
                any(":" in p for p in relative.parts) or relative in databases or
                relative.name.lower() == ".application.lock" or
                relative.name.lower().endswith(("-wal", "-shm", "-journal"))):
            raise StagingError("Invalid database inventory")
        databases.add(relative)
        for suffix in _SUFFIXES:
            member = relative.with_name(relative.name + suffix)
            if member in groups:
                raise StagingError("Overlapping SQLite groups")
            groups[member] = (relative, suffix)
    if directory:
        before = _inventory(source, queue_locks=scope, database_entries=frozenset(groups))
        if not stat.S_ISDIR(before[Path()][2]):
            raise StagingError("Expected directory")
    else:
        info = _checked_stat(source)
        before = {Path(source.name): _signature(info)}
    for relative in databases:
        actual = _sqlite_inventory(source / relative)
        expected = {suffix: before[relative.with_name(relative.name + suffix)]
                    for suffix in _SUFFIXES if relative.with_name(relative.name + suffix) in before}
        if "" not in expected or actual != expected:
            raise StagingError("SQLite group changed or missing")
    files, dirs = [], []
    required = 0
    for relative, signature in sorted(before.items(), key=lambda pair: pair[0].as_posix()):
        if stat.S_ISDIR(signature[2]):
            if relative in groups:
                raise StagingError("SQLite group contains directory")
            dirs.append(relative.as_posix())
            continue
        path = source / relative if directory else source
        magic, digest = _hash_source(path, signature)
        group = groups.get(relative)
        is_db = magic == b"SQLite format 3\x00"
        if group is None:
            if is_db or path.name.lower().endswith(("-wal", "-shm", "-journal", ".db", ".sqlite", ".sqlite3")):
                raise StagingError("Unreviewed database or sidecar")
            kind = "file"
            required += signature[3]
        else:
            _, suffix = group
            if (not suffix and not is_db) or suffix == "-journal":
                raise StagingError("Invalid SQLite group")
            kind = "sqlite" if not suffix else "sqlite" + suffix
            if suffix in ("", "-wal"):
                required += 2 * signature[3]
        files.append(ReviewFile(relative.as_posix(), kind, signature[3], digest))
    _queue_lock_for_source(source, scope)
    after = (_inventory(source, queue_locks=scope, database_entries=frozenset(groups))
             if directory else {Path(source.name): _signature(_checked_stat(source))})
    if before != after:
        raise StagingError("Source inventory changed during review")
    return ReviewedStorage(entry, tuple(files), tuple(dirs),
                           tuple(sorted(p.as_posix() for p in databases)), required)


def review_legacy_storage(entries, *, destination: Path, database_inventory=None,
                          queue_locks: QueueMigrationLocks | None = None,
                          reserve_bytes: int = 1024 ** 3) -> MigrationReview:
    """Inventory discovered categories without modifying any user data.

    Conflicting destinations (including parent/child), aliases, occupied state,
    unknown SQLite groups and insufficient space are reported, never merged.
    Database inventory is supplied by reviewed application owners, not guessed.
    Review is not an immutable snapshot, a schema validator or a commit token.
    """
    if reserve_bytes < 0:
        raise ValueError("Negative space reserve")
    destination = Path(destination).absolute()
    _check_path(destination)
    entries = tuple(entries)
    inventory = {Path(k): tuple(v) for k, v in (database_inventory or {}).items()}
    active = tuple(e for e in entries if not e.retained)
    retained = tuple(e for e in entries if e.retained)
    issues, blocked, reviewed = [], set(), []
    for key in inventory.keys() - {e.source for e in active}:
        issues.append("unmatched_database_inventory")
    for i, entry in enumerate(active):
        expected = _TARGETS.get(entry.category)
        try:
            if expected is None or entry.destination != destination / expected:
                raise StagingError("Unexpected destination")
            _check_path(entry.source)
            _check_path(entry.destination)
            if entry.source_state != "present" or _overlap(entry.source, destination):
                raise StagingError("Blocked or overlapping source")
            if entry.category == "translated_texts" and queue_locks is not None:
                empty = queue_locks.is_empty_queue_scaffold(destination)
                target_state = "empty" if empty else _state(entry.destination, directory=True, translated=True)
                # A nonempty owned scaffold must never be treated as missing/empty.
                if not empty:
                    target_state = "present"
            else:
                target_state = _state(entry.destination,
                                      directory=entry.category not in _FILE_CATEGORIES,
                                      translated=entry.category == "translated_texts")
            if target_state not in {"missing", "empty"}:
                issues.append(f"{entry.category}:destination_occupied")
                blocked.add(i)
        except (OSError, RuntimeError, ValueError):
            issues.append(f"{entry.category}:unsafe_path_or_source")
            blocked.add(i)
        for j in range(i):
            other = active[j]
            if (_overlap(entry.destination, other.destination) or
                    _overlap(entry.source, other.source)):
                issues.append(f"{entry.category}:conflicting_sources_or_targets")
                blocked.update((i, j))
        for other in retained:
            if _overlap(entry.destination, other.source) or _overlap(entry.source, other.source):
                issues.append(f"{entry.category}:retained_storage_overlap")
                blocked.add(i)
    for i, entry in enumerate(active):
        if i in blocked:
            continue
        try:
            reviewed.append(_review_one(entry, inventory.get(entry.source, ()), queue_locks))
        except (OSError, RuntimeError, ValueError):
            issues.append(f"{entry.category}:inventory_failed")
    required = sum(item.required_bytes for item in reviewed)
    free = None
    try:
        parent = destination
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        free = shutil.disk_usage(parent).free
        if free < required + reserve_bytes:
            issues.append("insufficient_space")
    except OSError:
        issues.append("space_unavailable")
    if active:
        issues.append("writer_exclusion_and_application_schema_unverified")
    return MigrationReview(tuple(reviewed), retained, tuple(issues), required, free)
