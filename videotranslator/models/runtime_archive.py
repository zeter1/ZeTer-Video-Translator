"""Install a privately staged, independently pinned runtime archive.

Internal API. The caller must own the store and hold its installation lock.
No runtime is approved for production distribution yet.
"""
from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import zipfile

from videotranslator.models.local_runtime import _guard, _cancel

_MAX_BYTES = 4 * 1024**3
_MAX_FILES = 100000
_RESERVED = re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])$', re.I)
_SHA = re.compile(r'[0-9a-f]{64}')


@dataclass(frozen=True)
class RuntimeArchivePin:
    archive_sha256: str
    tree_sha256: str


# Code-owned release approval only; never populate from a receipt or UI digest.
_APPROVED = {}


def _path(name):
    parts = PurePosixPath(name).parts
    if (not parts or '/'.join(parts) != name or any(
            p in ('.', '..', '/') or p.rstrip(' .') != p or
            _RESERVED.fullmatch(p.split('.')[0]) or
            any(ord(c) < 32 or c in '\\:<>"|?*' for c in p) for p in parts)):
        raise ValueError('Unsafe runtime archive path')
    return parts


def _digest(stream, cancelled):
    h = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        _cancel(cancelled)
        h.update(chunk)
    return h.hexdigest()


def runtime_tree_digest(root, cancelled=lambda: False):
    """Hash names and contents, rejecting links/reparse points and case aliases."""
    root = Path(root)
    _guard(root, stat.S_ISDIR)
    rows, seen = [], set()
    total = 0
    def walk_error(exc):
        raise exc

    for folder, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        for name in dirs + files:
            _cancel(cancelled)
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            _path(rel)
            if rel.casefold() in seen or len(seen) >= _MAX_FILES:
                raise ValueError('Conflicting runtime paths')
            seen.add(rel.casefold())
            if name in dirs:
                _guard(path, stat.S_ISDIR)
                continue
            size = _guard(path, stat.S_ISREG).st_size
            total += size
            if total > _MAX_BYTES:
                raise ValueError('Runtime exceeds size limit')
            with path.open('rb') as stream:
                rows.append((rel, size, _digest(stream, cancelled)))
    h = hashlib.sha256()
    for name, size, digest in sorted(rows):
        h.update(f'{name}\0{size}\0{digest}\n'.encode('utf-8'))
    return h.hexdigest()


def _install_verified_archive(archive, target, pin, self_test, *, cancelled=lambda: False, repair=False):
    """Actual install transaction; pin/self-test are trusted internal inputs only.

    Healthy installations are reused. Only an explicit repair can replace a
    corrupt, safely traversable tree, after staging and probing the pinned archive.
    The caller holds the store lock, including during both publication renames.
    """
    if not all(_SHA.fullmatch(x) for x in (pin.archive_sha256, pin.tree_sha256)):
        raise ValueError('Invalid runtime pin')
    archive, target = Path(archive), Path(target)
    _guard(target.parent, stat.S_ISDIR)
    _cancel(cancelled)
    replacing = target.exists() or target.is_symlink()
    if replacing:
        # Unsafe/unreadable paths still fail closed, even during explicit repair.
        if runtime_tree_digest(target, cancelled) == pin.tree_sha256:
            return target
        if repair is not True:
            raise ValueError('Existing runtime integrity mismatch')
    _guard(archive, stat.S_ISREG)
    with archive.open('rb') as stream:
        if _digest(stream, cancelled) != pin.archive_sha256:
            raise ValueError('Runtime archive digest mismatch')
        with zipfile.ZipFile(stream) as source:
            entries = source.infolist()
            total = sum(i.file_size for i in entries)
            if not entries or len(entries) > _MAX_FILES or total > _MAX_BYTES:
                raise ValueError('Runtime archive exceeds bounds')
            seen = set()
            for i in entries:
                _cancel(cancelled)
                _path(i.filename)
                if (i.is_dir() or stat.S_ISLNK(i.external_attr >> 16) or
                        i.filename.casefold() in seen):
                    raise ValueError('Unsafe runtime archive entry')
                seen.add(i.filename.casefold())
            if shutil.disk_usage(target.parent).free < total + 1024 * 1024:
                raise OSError('Insufficient space for runtime install')
            with tempfile.TemporaryDirectory(prefix='.runtime-install-', dir=target.parent) as tmp:
                stage = Path(tmp) / 'runtime'
                stage.mkdir()
                for i in entries:
                    _cancel(cancelled)
                    dest = stage.joinpath(*_path(i.filename))
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with source.open(i) as src, dest.open('xb') as dst:
                        while chunk := src.read(1024 * 1024):
                            _cancel(cancelled)
                            dst.write(chunk)
                if runtime_tree_digest(stage, cancelled) != pin.tree_sha256:
                    raise ValueError('Extracted runtime integrity mismatch')
                self_test(stage)
                if runtime_tree_digest(stage, cancelled) != pin.tree_sha256:
                    raise ValueError('Runtime self-test changed pinned tree')
                _cancel(cancelled)
                if replacing:
                    _guard(target, stat.S_ISDIR)
                    # Backup is outside the auto-cleaned staging directory. If
                    # rollback itself fails or the process crashes, it survives.
                    backup_dir = Path(tempfile.mkdtemp(prefix='.runtime-repair-', dir=target.parent))
                    backup = backup_dir / 'previous'
                    try:
                        target.rename(backup)
                        try:
                            stage.rename(target)
                        except BaseException:
                            if not target.exists() and not target.is_symlink():
                                backup.rename(target)
                            raise
                    finally:
                        if not backup.exists() and not backup.is_symlink():
                            backup_dir.rmdir()
                    # The verified tree has been published. Cleanup failure must
                    # not claim rollback; retain inaccessible-to-worker backup.
                    try:
                        shutil.rmtree(backup_dir)
                    except OSError:
                        logging.getLogger(__name__).warning('Runtime repaired; old backup could not be removed')
                else:
                    if target.exists() or target.is_symlink():
                        raise FileExistsError(target)
                    stage.rename(target)
    return target


def approved_runtime(engine, root, *, cancelled=lambda: False):
    """Revalidate independently against code-owned identity before worker use."""
    pin = _APPROVED.get(engine)
    if pin is None:
        raise ValueError('No approved runtime archive')
    target = Path(root) / ('runtime-' + pin.tree_sha256)
    if runtime_tree_digest(target, cancelled) != pin.tree_sha256:
        raise ValueError('Installed runtime integrity mismatch')
    return target / 'python.exe'
