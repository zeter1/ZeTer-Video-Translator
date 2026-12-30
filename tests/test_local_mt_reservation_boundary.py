import threading
import unittest

from tools.local_mt_dispatch_guard import DispatchGuard


class LocalMTReservationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.guard = DispatchGuard()
        self.guard.set_allowed(frozenset({'online'}))
        self.sent = []

    def send(self):
        self.sent.append('send')
        return 'handle'

    def start_blocked(self, provider='online'):
        entered, release = threading.Event(), threading.Event()
        pending, results, errors = [], [], []

        def reserve(ticket):
            pending.append(ticket)
            entered.set()
            if not release.wait(5):
                raise AssertionError('reservation not released')

        def run():
            try:
                results.append(self.guard.start(self.guard.prepare('s'), provider, self.send,
                                                reserve=reserve))
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 6)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(2), errors)

        def finish():
            release.set()
            worker.join(6)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            return results[0]

        return pending[0], finish

    def control_while_blocked(self, action):
        done, errors = threading.Event(), []

        def run():
            try:
                action()
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.assertTrue(done.wait(2), 'control operation blocked by reservation')
        worker.join(2)
        self.assertEqual(errors, [])

    def test_cancel_during_reservation_prevents_send(self):
        ticket, finish = self.start_blocked(None)
        self.control_while_blocked(self.guard.cancel)
        self.assertIsNone(finish())
        self.assertFalse(self.guard.publish(ticket, 'late'))
        self.assertEqual(self.sent, [])

    def test_revoke_regrant_during_reservation_never_revives_ticket(self):
        ticket, finish = self.start_blocked()
        def change():
            self.guard.set_allowed(frozenset())
            self.guard.set_allowed(frozenset({'online'}))
        self.control_while_blocked(change)
        self.assertIsNone(finish())
        self.assertFalse(self.guard.publish(ticket, 'late'))
        self.assertEqual(self.sent, [])
        self.assertIsNotNone(self.guard.start(self.guard.prepare('s'), 'online', self.send))
        self.assertEqual(self.sent, ['send'])

    def test_pending_ticket_cannot_publish_or_restore_over_it(self):
        self.guard.bind('s', 'identity')
        ticket, finish = self.start_blocked()
        self.assertFalse(self.guard.is_active(ticket))
        self.assertFalse(self.guard.publish(ticket, 'premature'))
        self.guard.restore('s', lambda: self.fail('loaded while reservation pending'))
        active, handle = finish()
        self.assertIs(active, ticket)
        self.assertEqual(handle, 'handle')
        self.assertTrue(self.guard.is_active(active))
        self.assertTrue(self.guard.publish(active, 'valid'))

    def test_superseding_start_or_manual_edit_invalidates_pending_ticket(self):
        ticket, finish = self.start_blocked()
        second, _ = self.guard.start(self.guard.prepare('s'), None, self.send)
        self.assertIsNone(finish())
        self.assertFalse(self.guard.publish(ticket, 'late'))
        self.assertTrue(self.guard.publish(second, 'new'))
        ticket, finish = self.start_blocked()
        self.control_while_blocked(lambda: self.guard.protect('s', 'manual', 'MANUAL'))
        self.assertIsNone(finish())
        self.assertFalse(self.guard.publish(ticket, 'late'))
        self.assertEqual(self.guard.read('s').text, 'manual')
        self.assertEqual(self.sent, ['send'])

    def test_reservation_exception_consumes_stamp_and_cleans_pending_state(self):
        self.guard.bind('s', 'identity')
        stamp = self.guard.prepare('s')
        def fail(ticket):
            raise OSError('reserve failure')
        with self.assertRaisesRegex(OSError, 'reserve failure'):
            self.guard.start(stamp, 'online', self.send, reserve=fail)
        loaded = []
        self.guard.restore('s', lambda: loaded.append(True))
        self.assertEqual(loaded, [True])
        self.assertIsNone(self.guard.start(stamp, 'online', self.send))
        self.assertEqual(self.sent, [])
        self.assertIsNotNone(self.guard.start(self.guard.prepare('s'), 'online', self.send))
