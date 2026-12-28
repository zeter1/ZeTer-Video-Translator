import threading
import unittest

from tools.local_mt_dispatch_guard import DispatchGuard


class DispatchGuardTests(unittest.TestCase):
    def setUp(self):
        self.guard = DispatchGuard()
        self.guard.set_allowed(frozenset({'google'}))
        self.sent = []

    def send(self):
        self.sent.append('synthetic send')
        return 'handle'

    def worker(self, fn):
        errors = []
        def run():
            try:
                fn()
            except BaseException as exc:
                errors.append(exc)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        def finish():
            thread.join(3)
            self.assertFalse(thread.is_alive(), 'worker hung')
            if errors:
                raise errors[0]
        return finish

    def test_strict_local_and_foreign_stamp(self):
        self.guard.set_allowed(frozenset())
        stamp = self.guard.prepare('s')
        self.assertIsNone(self.guard.start(stamp, 'google', self.send))
        self.assertEqual(self.sent, [])
        with self.assertRaises(ValueError):
            self.guard.start(DispatchGuard().prepare('s'), None, self.send)
        ticket, _ = self.guard.start(stamp, None, self.send)
        self.assertTrue(self.guard.publish(ticket, 'local'))

    def test_revoke_regrant_before_start(self):
        stamp = self.guard.prepare('s')
        before, after = threading.Barrier(2), threading.Barrier(2)
        def dispatch():
            before.wait(3)
            after.wait(3)
            self.assertIsNone(self.guard.start(stamp, 'google', self.send))
        finish = self.worker(dispatch)
        before.wait(3)
        self.guard.set_allowed(frozenset())
        self.guard.set_allowed(frozenset({'google'}))
        after.wait(3)
        finish()
        self.assertEqual(self.sent, [])
        self.assertIsNotNone(self.guard.start(self.guard.prepare('s'), 'google', self.send))

    def test_started_request_then_revoke_regrant_rejects_late_result(self):
        started, resume = threading.Barrier(2), threading.Barrier(2)
        def dispatch():
            ticket, handle = self.guard.start(self.guard.prepare('s'), 'google', self.send)
            self.assertEqual(handle, 'handle')
            started.wait(3)
            resume.wait(3)
            self.assertFalse(self.guard.publish(ticket, 'late'))
        finish = self.worker(dispatch)
        started.wait(3)
        self.guard.set_allowed(frozenset())
        self.guard.set_allowed(frozenset({'google'}))
        resume.wait(3)
        finish()
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.guard.read('s'))

    def test_manual_or_accepted_state_beats_late_result(self):
        for status in ('MANUAL', 'ACCEPTED'):
            with self.subTest(status=status):
                key = status
                if status == 'ACCEPTED':
                    initial, _ = self.guard.start(self.guard.prepare(key), 'google', self.send)
                    self.assertTrue(self.guard.publish(initial, 'confirmed'))
                started, resume = threading.Barrier(2), threading.Barrier(2)
                def dispatch():
                    ticket, _ = self.guard.start(self.guard.prepare(key), None, self.send)
                    started.wait(3)
                    resume.wait(3)
                    self.assertFalse(self.guard.publish(ticket, 'late'))
                finish = self.worker(dispatch)
                started.wait(3)
                self.guard.protect(key, 'confirmed', status, expected=self.guard.read(key))
                resume.wait(3)
                finish()
                self.assertEqual(self.guard.read(key).text, 'confirmed')
                self.assertEqual(self.guard.read(key).status, status)
                if status == 'ACCEPTED':
                    self.assertEqual(self.guard.read(key).provider, 'google')
                    self.assertEqual(self.guard.read(key).generation, initial.stamp.generation)
                self.assertIsNone(self.guard.start(self.guard.prepare(key), None, self.send))

    def test_send_start_serializes_with_revoke(self):
        entered, resume = threading.Barrier(2), threading.Barrier(2)
        revoke_entered, revoked = threading.Event(), threading.Event()
        def initiate():
            entered.wait(3)
            resume.wait(3)
            return self.send()
        def dispatch():
            self.assertIsNotNone(self.guard.start(self.guard.prepare('s'), 'google', initiate))
        def revoke():
            revoke_entered.set()
            self.guard.set_allowed(frozenset())
            revoked.set()
        finish_dispatch = self.worker(dispatch)
        entered.wait(3)
        finish_revoke = self.worker(revoke)
        self.assertTrue(revoke_entered.wait(3))
        self.assertFalse(revoked.wait(0.05))
        resume.wait(3)
        finish_dispatch()
        finish_revoke()
        self.assertTrue(revoked.is_set())
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.guard.start(self.guard.prepare('t'), 'google', self.send))

    def test_draft_never_revives_and_local_draft_survives(self):
        for key, provider in [('online', 'google'), ('local', None)]:
            ticket, _ = self.guard.start(self.guard.prepare(key), provider, self.send)
            self.assertTrue(self.guard.publish(ticket, key))
        self.guard.set_allowed(frozenset())
        self.guard.set_allowed(frozenset({'google'}))
        self.assertEqual(self.guard.read('online').status, 'UNRESOLVED')
        self.assertEqual(self.guard.read('online').provider, 'google')
        self.assertEqual(self.guard.read('local').status, 'DRAFT')

    def test_cannot_accept_stale_or_different_draft(self):
        ticket, _ = self.guard.start(self.guard.prepare('s'), 'google', self.send)
        self.assertTrue(self.guard.publish(ticket, 'original'))
        draft = self.guard.read('s')
        with self.assertRaises(ValueError):
            self.guard.protect('s', 'different', 'ACCEPTED', expected=draft)
        self.guard.set_allowed(frozenset())
        with self.assertRaises(ValueError):
            self.guard.protect('s', 'original', 'ACCEPTED', expected=draft)
        self.assertEqual(self.guard.read('s').status, 'UNRESOLVED')

    def test_acceptance_rejects_replaced_draft_with_same_text(self):
        first, _ = self.guard.start(self.guard.prepare('s'), 'google', self.send)
        self.assertTrue(self.guard.publish(first, 'same'))
        draft = self.guard.read('s')
        second, _ = self.guard.start(self.guard.prepare('s'), None, self.send)
        self.assertTrue(self.guard.publish(second, 'same'))
        with self.assertRaises(ValueError):
            self.guard.protect('s', 'same', 'ACCEPTED', expected=draft)
        self.guard.protect('s', 'same', 'ACCEPTED', expected=self.guard.read('s'))
        self.assertEqual(self.guard.read('s').status, 'ACCEPTED')
        self.assertIsNone(self.guard.read('s').provider)

    def test_stamps_and_results_are_single_use(self):
        stamp = self.guard.prepare('s')
        ticket, _ = self.guard.start(stamp, None, self.send)
        self.assertIsNone(self.guard.start(stamp, None, self.send))
        second, _ = self.guard.start(self.guard.prepare('s'), None, self.send)
        self.assertFalse(self.guard.publish(ticket, 'old'))
        self.assertTrue(self.guard.publish(second, 'new'))
        self.assertFalse(self.guard.publish(second, 'duplicate'))
        self.assertEqual(self.guard.read('s').text, 'new')

    def test_failed_start_consumes_stamp_and_old_ticket(self):
        old, _ = self.guard.start(self.guard.prepare('s'), None, self.send)
        stamp = self.guard.prepare('s')
        def fail():
            raise RuntimeError('synthetic failure')
        with self.assertRaises(RuntimeError):
            self.guard.start(stamp, 'google', fail)
        self.assertFalse(self.guard.publish(old, 'old'))
        self.assertIsNone(self.guard.start(stamp, 'google', self.send))


if __name__ == '__main__':
    unittest.main()
