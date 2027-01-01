"""Private staging primitive; no migration publication or root activation.

Caller must hold all relevant writer locks and supply a private staging parent.
This handles ordinary directories only; databases and queue locks fail closed.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile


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
            info.st_mtime_ns, info.st_ctime_ns)


def _inventory(root: Path):
    entries = {}
    pending = [root]
    while pending:
        path = pending.pop()
        info = _checked_stat(path)
        relative = path.relative_to(root)
        entries[relative] = _signature(info)
        if stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
        else:
            name = path.name.lower()
            if (name == ".application.lock" or
                    name.endswith(("-wal", "-shm", "-journal", ".db", ".sqlite", ".sqlite3"))):
                raise StagingError("Database or queue lock requires dedicated migration")
    return entries


def _copy_verified(source: Path, target: Path, signature) -> StagedFile:
    if _signature(_checked_stat(source)) != signature:
        raise StagingError("Source changed before copy")
    digest = hashlib.sha256()
    count = 0
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(source, flags), "rb") as reader:
        if _signature(os.fstat(reader.fileno())) != signature:
            raise StagingError("Source changed while opening")
        with target.open("xb") as writer:
            while chunk := reader.read(1024 * 1024):
                if count == 0 and chunk.startswith(b"SQLite format 3\x00"):
                    raise StagingError("SQLite backup API required")
                writer.write(chunk)
                digest.update(chunk)
                count += len(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        if _signature(os.fstat(reader.fileno())) != signature:
            raise StagingError("Source changed during copy")
    with target.open("rb") as reader:
        actual = hashlib.file_digest(reader, "sha256").hexdigest()
    if count != signature[3] or target.stat().st_size != count or actual != digest.hexdigest():
        raise StagingError("Staged data integrity mismatch")
    return StagedFile(target.name, count, actual)


def stage_directory(source: Path, staging_parent: Path, *, reserve_bytes: int = 1024 ** 3) -> StagedDirectory:
    """Copy an ordinary directory to a new private stage; never publish or replace.

    Locks, schema validation, persistent journal and crash recovery belong to the
    migration coordinator. Source signatures are an additional change detector,
    not a substitute for writer exclusion. On handled failure remove our stage.
    """
    source = Path(source).absolute()
    staging_parent = Path(staging_parent).absolute()
    if reserve_bytes < 0:
        raise ValueError("Negative space reserve")
    if not all(stat.S_ISDIR(_checked_stat(p).st_mode) for p in (source, staging_parent)):
        raise StagingError("Expected existing directories")
    if source.is_relative_to(staging_parent) or staging_parent.is_relative_to(source):
        raise StagingError("Overlapping source and staging paths")
    entries = _inventory(source)
    required = sum(s[3] for s in entries.values() if stat.S_ISREG(s[2]))
    if shutil.disk_usage(staging_parent).free < required + reserve_bytes:
        raise StagingError("Insufficient space for staging")
    stage = Path(tempfile.mkdtemp(prefix=".vt-migration-", dir=staging_parent))
    files = []
    try:
        for relative, signature in sorted(entries.items(), key=lambda item: (len(item[0].parts), item[0].as_posix())):
            if not relative.parts:
                continue
            target = stage / relative
            if stat.S_ISDIR(signature[2]):
                target.mkdir()
            else:
                result = _copy_verified(source / relative, target, signature)
                files.append(StagedFile(relative.as_posix(), result.size, result.sha256))
        if _inventory(source) != entries:
            raise StagingError("Source inventory changed during staging")
        return StagedDirectory(stage, tuple(files))
    except Exception:
        shutil.rmtree(stage)
        raise
