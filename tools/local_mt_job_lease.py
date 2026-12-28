"""Experimental exclusive job ownership on a trusted local filesystem.

The persistent sidecar contains no result, consent or model data. Never unlink
it to release ownership; only closing the OS handle releases the lock. This
is not protection against untrusted writers, path aliases via hard links,
network filesystems, or inherited handles after fork.
"""
from contextlib import contextmanager
import errno
from functools import wraps
import os
from pathlib import Path
from threading import Lock


class JobLeaseBusy(RuntimeError):
    pass


class JobLease:
    def __init__(self, ledger_path):
        path = Path(ledger_path).resolve()
        file = path.with_name(path.name + '.job-lock').open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            elif os.name == 'posix':
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                raise RuntimeError('JOB_LEASE_UNSUPPORTED_PLATFORM')
        except BaseException as exc:
            file.close()
            if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise JobLeaseBusy('JOB_ALREADY_OWNED') from exc
            raise
        self._file = file

    def close(self):
        self._file.close()


class JobLifecycle:
    def __init__(self, lease=None):
        self._lease = lease
        self._lock = Lock()
        self._active = 0
        self._closed = False

    @contextmanager
    def operation(self):
        with self._lock:
            if self._closed:
                raise RuntimeError('JOB_CLOSED')
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1

    def close(self):
        # Do not release while any public operation, including cancel or
        # manual edit, is in flight. The caller must join active operations.
        with self._lock:
            if self._closed:
                return
            if self._active:
                raise RuntimeError('JOB_BUSY')
            if self._lease is not None:
                self._lease.close()
            self._closed = True


def job_operation(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        with self._lifecycle.operation():
            return method(self, *args, **kwargs)
    return guarded
