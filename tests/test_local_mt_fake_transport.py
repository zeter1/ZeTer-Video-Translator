import threading
import unittest
from time import monotonic

from tools.local_mt_dispatch_guard import DispatchGuard
from tools.local_mt_fake_transport import BoundedFakeAdapter, FakeTransportFailure


class BoundedFakeTests(unittest.TestCase):
    def test_exact_byte_limit_and_split_utf8(self):
        adapter = BoundedFakeAdapter(max_bytes=4)
        handle = adapter.initiate(None, 0)
        self.assertTrue(handle.feed(b'\xd0'))
        self.assertTrue(handle.feed(b'\xaf X'))
        self.assertTrue(handle.finish())
        self.assertEqual(adapter.wait(handle, 0, current=lambda: True), 'Я X')
        self.assertIsNone(adapter.active)
        self.assertFalse(handle.feed(b'late'))

    def test_overflow_rejected_before_append_and_cleared(self):
        adapter = BoundedFakeAdapter(max_bytes=3)
        handle = adapter.initiate(None, 0)
        self.assertTrue(handle.feed(b'12'))
        self.assertFalse(handle.feed(b'34'))
        self.assertEqual(len(handle._buffer), 0)
        with self.assertRaisesRegex(FakeTransportFailure, 'OVERSIZED_OUTPUT'):
            adapter.wait(handle, 0, current=lambda: True)
        self.assertIsNone(adapter.active)
        self.assertFalse(handle.finish())

    def test_invalid_utf8_and_cleanup(self):
        adapter = BoundedFakeAdapter()
        handle = adapter.initiate(None, 0)
        handle.feed(b'\xff')
        handle.finish()
        with self.assertRaisesRegex(FakeTransportFailure, 'INVALID_OUTPUT'):
            adapter.wait(handle, 0, current=lambda: True)
        self.assertIsNone(adapter.active)

    def test_unresponsive_fixture_times_out_without_worker(self):
        adapter = BoundedFakeAdapter(timeout_s=0.03)
        handle = adapter.initiate(None, 0)
        begin = monotonic()
        with self.assertRaisesRegex(FakeTransportFailure, 'TIMEOUT'):
            adapter.wait(handle, 0, current=lambda: True)
        self.assertLess(monotonic() - begin, 1)
        self.assertIsNone(adapter.active)
        self.assertFalse(handle.finish())

    def test_revoke_regrant_interrupts_wait_and_late_chunks_rejected(self):
        guard = DispatchGuard()
        guard.set_allowed(frozenset({'online'}))
        adapter = BoundedFakeAdapter(timeout_s=2)
        ticket, handle = guard.start(guard.prepare('s'), 'online', lambda: adapter.initiate(None, 0))
        entered, failures = threading.Event(), []
        def current():
            entered.set()
            return guard.is_active(ticket)
        def work():
            try:
                adapter.wait(handle, 0, current=current)
            except FakeTransportFailure as exc:
                failures.append(str(exc))
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        self.addCleanup(adapter.close, handle)
        self.assertTrue(entered.wait(1))
        guard.set_allowed(frozenset())
        guard.set_allowed(frozenset({'online'}))
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, ['DISPATCH_INVALIDATED'])
        self.assertIsNone(adapter.active)
        self.assertFalse(handle.feed(b'late'))
        self.assertFalse(guard.publish(ticket, 'late'))

    def test_cancel_and_manual_invalidate_active_ticket(self):
        for action in ('cancel', 'manual'):
            with self.subTest(action=action):
                guard = DispatchGuard()
                ticket, _ = guard.start(guard.prepare('s'), None, lambda: None)
                self.assertTrue(guard.is_active(ticket))
                if action == 'cancel':
                    guard.cancel()
                else:
                    guard.protect('s', 'manual', 'MANUAL')
                self.assertFalse(guard.is_active(ticket))

    def test_old_handle_cannot_close_new_attempt(self):
        adapter = BoundedFakeAdapter()
        old = adapter.initiate(None, 0)
        adapter.close(old)
        new = adapter.initiate(None, 0)
        self.addCleanup(adapter.close, new)
        adapter.close(old)
        self.assertIs(adapter.active, new)
        self.assertFalse(old.feed(b'old'))
        self.assertTrue(new.feed(b'new'))
