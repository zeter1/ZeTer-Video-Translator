"""Pilot deadline with durable observations and no database I/O in polling.

This guards a trusted local SQLite file, not a tamper-proof clock. Observations
not committed before a crash cannot be recovered. An older pilot database
without clock state is rejected rather than silently granting a new deadline.
"""
from hashlib import sha256
import json
from math import isfinite
from threading import Lock
import time


class DurableDeadline:
    def __init__(self, deadline, config, *, wall=None, monotonic=None):
        self._deadline = deadline
        self._config = config
        self._wall = wall if wall is not None else time.time
        self._monotonic = monotonic if monotonic is not None else time.monotonic
        self._lock = Lock()
        self._high = 0.0
        self._last_mono = None
        self._cutoff = None
        self._status = ''

    def _sample(self, persisted_high=0.0, persisted_status=''):
        with self._lock:
            wall, mono = self._wall(), self._monotonic()
            self._status = persisted_status or self._status
            self._high = max(self._high, persisted_high)
            if not (isfinite(wall) and wall >= 0 and isfinite(mono)):
                self._status = self._status or 'CLOCK_ROLLBACK'
            else:
                if wall < self._high or (self._last_mono is not None and mono < self._last_mono):
                    self._status = self._status or 'CLOCK_ROLLBACK'
                self._high = max(self._high, wall)
                self._last_mono = mono
                cutoff = mono + max(0, self._deadline - wall)
                self._cutoff = cutoff if self._cutoff is None else min(self._cutoff, cutoff)
                if wall >= self._deadline or mono >= self._cutoff:
                    self._status = self._status or 'DEADLINE'
            return self._high, self._status

    def expired(self):
        """Only in-memory clock sampling; safe for initiate/wait polling."""
        return bool(self._sample()[1])

    def _digest(self, high, status):
        encoded = json.dumps([1, self._config, float(high), status], separators=(',', ':'))
        return sha256(encoded.encode('utf-8')).hexdigest()

    def initialize(self, db, *, new):
        if new:
            db.execute('CREATE TABLE clock_state (id INTEGER PRIMARY KEY CHECK(id=1), '
                       'high REAL NOT NULL, status TEXT NOT NULL, digest TEXT NOT NULL)')
            high, status = self._sample()
            db.execute('INSERT INTO clock_state VALUES (1,?,?,?)', (high, status, self._digest(high, status)))
            return status
        return self.observe(db)

    def observe(self, db):
        """Caller holds the ledger write transaction; commit even terminal observations."""
        # Never hold the memory lock during SQLite operations.
        row = db.execute('SELECT high,status,digest FROM clock_state WHERE id=1').fetchone()
        if row is None:
            raise ValueError('Persisted clock state missing')
        high, status, digest = row
        if (type(high) not in (int, float) or not isfinite(high) or high < 0
                or status not in ('', 'CLOCK_ROLLBACK', 'DEADLINE')
                or digest != self._digest(high, status)):
            raise ValueError('Persisted clock state corrupt')
        high, status = self._sample(high, status)
        db.execute('UPDATE clock_state SET high=?,status=?,digest=? WHERE id=1',
                   (high, status, self._digest(high, status)))
        return status
