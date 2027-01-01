"""Queue-only migration locks compatible with legacy application instances.

Callers must enumerate every possible queue root before acquisition. This does
not establish exclusive ownership of shared models, settings or external DBs.
No startup activation, copying, deletion or crash cleanup is performed here.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from videotranslator.core.instance_lock import ApplicationInstanceLock


class StorageLockError(RuntimeError):
    pass


def queue_lock_path(root: Path) -> Path:
    return Path(root) / 'translated_texts' / 'Контрольные точки' / '.application.lock'


def _check_path(path: Path, *, file: bool = False):
    """Reject existing redirected/non-directory ancestors, even if leaf is absent."""
    if '..' in path.parts or path.resolve() != path:
        raise StorageLockError(f'Redirected queue path: {path}')
    result = None
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise StorageLockError(f'Redirected queue path: {part}')
        if file and part == path:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StorageLockError(f'Unsafe queue lock file: {part}')
            result = info
        elif not stat.S_ISDIR(info.st_mode):
            raise StorageLockError(f'Not a queue directory: {part}')
    return result


class QueueMigrationLocks:
    """Acquire legacy queue locks in deterministic order; release all on failure.

    Each scope is single-use, including failed acquisitions. A retry requires a
    fresh scope and a fresh inventory; stale references cannot regain ownership.
    May create the legacy lock-only scaffold in explicitly supplied roots.
    Never remove lock files: unlinking a held inode could permit a second owner.
    Requires a trusted local directory hierarchy, not hostile path-race safety.
    """

    def __init__(self, roots):
        canonical = set()
        for root in roots:
            path = Path(root).expanduser().absolute()
            try:
                _check_path(path)
            except (OSError, RuntimeError) as exc:
                raise StorageLockError(f'Cannot validate queue root: {path}') from exc
            canonical.add(path)
        self.roots = tuple(sorted(canonical, key=lambda p: os.path.normcase(str(p))))
        if not self.roots:
            raise StorageLockError('No queue roots supplied')
        for index, root in enumerate(self.roots):
            for other in self.roots[index + 1:]:
                if root.is_relative_to(other) or other.is_relative_to(root):
                    raise StorageLockError('Overlapping queue roots')
        self._locks = {}
        self._used = False

    def __enter__(self):
        if self._used:
            raise StorageLockError('Queue migration lock scope cannot be reused')
        self._used = True
        try:
            for root in self.roots:
                path = queue_lock_path(root)
                _check_path(path, file=True)
                lock = ApplicationInstanceLock(path)
                lock.acquire()
                self._locks[root] = lock
                self.owned_lock_path(root)
            return self
        except BaseException as exc:
            try:
                self._release_all()
            except Exception as cleanup:
                exc.add_note(f'Queue lock cleanup failed: {cleanup}')
            if isinstance(exc, Exception):
                raise StorageLockError('Cannot acquire all legacy queue locks') from exc
            raise

    def _release_all(self):
        failures = []
        while self._locks:
            _, lock = self._locks.popitem()
            try:
                lock.release()
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise ExceptionGroup('Queue lock release failed', failures)

    def __exit__(self, exc_type, exc, tb):
        try:
            self._release_all()
        except Exception as cleanup:
            if exc is None:
                raise
            exc.add_note(f'Queue lock cleanup failed: {cleanup}')

    def owned_lock_path(self, root: Path) -> Path:
        root = Path(root).expanduser().absolute()
        lock = self._locks.get(root)
        if lock is None or not lock.acquired:
            raise StorageLockError('Queue lock not held by this scope')
        path = queue_lock_path(root)
        try:
            info = _check_path(path, file=True)
            # The existing lock owns an open OS handle. Compare that exact
            # inode, not only the filename or existence of a stale lock file.
            held = os.fstat(lock._handle.fileno())
            if info is None or not info.st_ino or not os.path.samestat(info, held):
                raise StorageLockError('Queue lock identity changed or unavailable')
        except (OSError, RuntimeError) as exc:
            raise StorageLockError('Cannot verify queue lock identity') from exc
        return path

    def seal_private_import(self, root: Path):
        """End only the private scope once all staged writes/readback are complete.

        Windows refuses a directory rename with an open descendant. The private
        path is never a selectable live root. Source locks remain held.
        """
        root = Path(root).absolute()
        if not root.name.startswith(".vt-import-") or len(self._locks) < 2:
            raise StorageLockError("Not a private import destination")
        self.owned_lock_path(root)
        self._locks.pop(root).release()

    def is_empty_queue_scaffold(self, root: Path) -> bool:
        path = self.owned_lock_path(root)
        checkpoints = path.parent
        translated = checkpoints.parent
        try:
            empty = set(translated.iterdir()) == {checkpoints} and set(checkpoints.iterdir()) == {path}
            self.owned_lock_path(root)
            return empty
        except OSError as exc:
            raise StorageLockError('Cannot inspect owned queue scaffold') from exc
