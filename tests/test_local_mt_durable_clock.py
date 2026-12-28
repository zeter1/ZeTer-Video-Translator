import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tools.local_mt_durable_clock import DurableDeadline


class LocalMTDurableClockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'clock.sqlite'
        self.wall, self.mono = 100.0, 10.0

    def clock(self):
        return DurableDeadline(120, 'job-config', wall=lambda: self.wall, monotonic=lambda: self.mono)

    def initialize(self, clock, new=False):
        with closing(sqlite3.connect(self.path)) as db, db:
            return clock.initialize(db, new=new)

    def observe(self, clock):
        with closing(sqlite3.connect(self.path)) as db, db:
            return clock.observe(db)

    def test_persisted_rollback_survives_reopen_and_clock_recovery(self):
        clock = self.clock()
        self.assertEqual(self.initialize(clock, new=True), '')
        self.wall = 110
        self.assertEqual(self.observe(clock), '')
        self.wall = 109
        self.assertEqual(self.initialize(self.clock()), 'CLOCK_ROLLBACK')
        self.wall = 111
        self.assertEqual(self.initialize(self.clock()), 'CLOCK_ROLLBACK')

    def test_expiry_is_sticky_across_restart(self):
        clock = self.clock()
        self.initialize(clock, new=True)
        self.wall = 120
        self.assertEqual(self.observe(clock), 'DEADLINE')
        self.wall = 101
        self.assertEqual(self.initialize(self.clock()), 'DEADLINE')

    def test_monotonic_cutoff_does_not_extend_when_wall_stalls(self):
        clock = self.clock()
        self.initialize(clock, new=True)
        self.mono = 29.99
        self.assertFalse(clock.expired())
        self.mono = 30
        self.assertTrue(clock.expired())
        self.assertEqual(self.observe(clock), 'DEADLINE')
        self.assertEqual(self.initialize(self.clock()), 'DEADLINE')

    def test_poll_observation_is_sticky_until_next_commit(self):
        clock = self.clock()
        self.initialize(clock, new=True)
        self.wall = 99
        self.assertTrue(clock.expired())
        self.wall = 105
        self.assertTrue(clock.expired())
        self.assertEqual(self.observe(clock), 'CLOCK_ROLLBACK')
        self.assertEqual(self.initialize(self.clock()), 'CLOCK_ROLLBACK')

    def test_corruption_and_missing_state_fail_closed(self):
        self.initialize(self.clock(), new=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE clock_state SET high=1')
        with self.assertRaisesRegex(ValueError, 'corrupt'):
            self.initialize(self.clock())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DELETE FROM clock_state')
        with self.assertRaisesRegex(ValueError, 'missing'):
            self.initialize(self.clock())
