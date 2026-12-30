import unittest
from tools.local_mt_dispatch_guard import DispatchGuard


class CancelAcceptanceTests(unittest.TestCase):
    def test_cancelled_draft_cannot_be_promoted(self):
        guard = DispatchGuard()
        ticket, _ = guard.start(guard.prepare('s'), None, lambda: None)
        self.assertTrue(guard.publish(ticket, 'draft'))
        draft = guard.read('s')
        guard.cancel()
        with self.assertRaises(ValueError):
            guard.protect('s', 'draft', 'ACCEPTED', expected=draft)
        self.assertIs(guard.read('s'), draft)

    def test_previously_accepted_result_retained_after_cancel(self):
        guard = DispatchGuard()
        ticket, _ = guard.start(guard.prepare('s'), None, lambda: None)
        guard.publish(ticket, 'draft')
        guard.protect('s', 'draft', 'ACCEPTED', expected=guard.read('s'))
        guard.cancel()
        self.assertEqual(guard.read('s').status, 'ACCEPTED')
