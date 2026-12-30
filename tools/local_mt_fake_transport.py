"""Bounded in-memory fake transport. No network, subprocess or background worker.

The fixture feeds already allocated byte chunks. Only this fixture's buffer and
wait are bounded; this does not prove a real socket/HTTP transport bound.
"""
from math import isfinite
from threading import Event, Lock
from time import monotonic


class FakeTransportFailure(Exception):
    pass


class _Response:
    def __init__(self, limit, deadline):
        self._limit, self._deadline = limit, deadline
        self._lock, self._done = Lock(), Event()
        self._buffer = bytearray()
        self._error = None
        self._closed = False

    def _fail_locked(self, code):
        self._error = code
        self._buffer.clear()
        self._done.set()

    def feed(self, chunk):
        if type(chunk) is not bytes:
            raise TypeError('Expected immutable bytes')
        with self._lock:
            if self._closed or self._done.is_set():
                return False
            if monotonic() >= self._deadline:
                self._fail_locked('TIMEOUT')
                return False
            if len(chunk) > self._limit - len(self._buffer):
                self._fail_locked('OVERSIZED_OUTPUT')
                return False
            self._buffer.extend(chunk)
            return True

    def finish(self):
        with self._lock:
            if self._closed or self._done.is_set():
                return False
            if monotonic() >= self._deadline:
                self._fail_locked('TIMEOUT')
                return False
            self._done.set()
            return True

    def close(self):
        with self._lock:
            self._closed = True
            self._buffer.clear()
            self._done.set()

    def wait(self, current):
        while True:
            # Never acquire the guard lock while holding the response lock.
            if not current():
                raise FakeTransportFailure('DISPATCH_INVALIDATED')
            remaining = self._deadline - monotonic()
            if remaining <= 0:
                raise FakeTransportFailure('TIMEOUT')
            if not self._done.wait(min(remaining, 0.02)):
                continue
            with self._lock:
                if self._closed:
                    raise FakeTransportFailure('DISPATCH_INVALIDATED')
                if monotonic() >= self._deadline:
                    raise FakeTransportFailure('TIMEOUT')
                if self._error:
                    raise FakeTransportFailure(self._error)
                try:
                    text = self._buffer.decode('utf-8', errors='strict')
                except UnicodeDecodeError as exc:
                    raise FakeTransportFailure('INVALID_OUTPUT') from exc
            if not current():
                raise FakeTransportFailure('DISPATCH_INVALIDATED')
            return text


class BoundedFakeAdapter:
    def __init__(self, *, max_bytes=262144, timeout_s=2.0):
        if (type(max_bytes) is not int or not 1 <= max_bytes <= 262144
                or type(timeout_s) not in (int, float) or not isfinite(timeout_s)
                or not 0 < timeout_s <= 30):
            raise ValueError('Invalid fake transport limits')
        self._max_bytes, self._timeout_s = max_bytes, timeout_s
        self._lock = Lock()
        self._active = None
        self.started = Event()

    @property
    def active(self):
        with self._lock:
            return self._active

    def initiate(self, row, deadline):
        # Job deadline is in the caller's clock domain. The independent fake
        # attempt bound uses real monotonic time even with a frozen job clock.
        with self._lock:
            if self._active is not None:
                raise FakeTransportFailure('UNSUPPORTED')
            handle = _Response(self._max_bytes, monotonic() + self._timeout_s)
            self._active = handle
            self.started.set()
            return handle

    def close(self, handle):
        with self._lock:
            if self._active is handle:
                handle.close()
                self._active = None

    def wait(self, handle, deadline, *, current):
        if self.active is not handle:
            raise FakeTransportFailure('DISPATCH_INVALIDATED')
        try:
            return handle.wait(current)
        finally:
            self.close(handle)
