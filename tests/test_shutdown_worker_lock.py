"""Queue lock must outlive a worker even after Tk exits."""
from types import SimpleNamespace
import unittest
from unittest import mock
import threading

from videotranslator.bootstrap import _release_after_worker_exit
from videotranslator.ui.settings import UISettingsMixin


class ShutdownWorkerLockTests(unittest.TestCase):
    def test_bootstrap_holds_lock_until_join(self):
        lock = mock.Mock()
        event = threading.Event()
        worker = mock.Mock()
        worker.is_alive.return_value = True

        def join():
            lock.release.assert_not_called()
            self.assertTrue(event.is_set())

        worker.join.side_effect = join
        _release_after_worker_exit(SimpleNamespace(_worker_thread=worker, _cancel_event=event), lock)
        worker.join.assert_called_once_with()
        lock.release.assert_called_once_with()

    def test_join_failure_does_not_release_live_owner(self):
        lock = mock.Mock()
        worker = mock.Mock()
        worker.is_alive.return_value = True
        worker.join.side_effect = RuntimeError("join failed")
        with self.assertRaises(RuntimeError):
            _release_after_worker_exit(SimpleNamespace(_worker_thread=worker), lock)
        lock.release.assert_not_called()

    def test_no_worker_releases_normally(self):
        lock = mock.Mock()
        _release_after_worker_exit(None, lock)
        lock.release.assert_called_once_with()

    def test_timeout_keeps_tk_alive_until_worker_stops(self):
        app = mock.Mock()
        app.desktop = None
        app._worker_thread.is_alive.return_value = True
        app._close_deadline_monotonic = 1
        with mock.patch("videotranslator.ui.settings.time.monotonic", return_value=2):
            UISettingsMixin._wait_for_worker_before_close(app)
        app._finalize_close.assert_not_called()
        app.root.after.assert_called_once_with(100, app._wait_for_worker_before_close)
        self.assertIsNone(app._close_deadline_monotonic)
        app._worker_thread.is_alive.return_value = False
        UISettingsMixin._wait_for_worker_before_close(app)
        app._finalize_close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
