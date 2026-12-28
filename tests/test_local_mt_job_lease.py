from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest

from tools.local_mt_job_lease import JobLease, JobLeaseBusy, JobLifecycle, job_operation


class LocalMTJobLeaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'job.sqlite'

    def test_same_process_exclusion_and_explicit_release(self):
        first = JobLease(self.path)
        self.addCleanup(first.close)
        with self.assertRaises(JobLeaseBusy):
            JobLease(self.path)
        first.close()
        second = JobLease(self.path)
        self.addCleanup(second.close)
        first.close()  # idempotent old close must not unlock the new owner
        with self.assertRaises(JobLeaseBusy):
            JobLease(self.path)

    def test_other_process_denied_then_abrupt_exit_releases(self):
        root = str(Path(__file__).resolve().parents[1])
        script = ('import os,sys; from tools.local_mt_job_lease import JobLease; '
                  'lease=JobLease(sys.argv[1]); print("owned",flush=True); '
                  'sys.stdin.readline(); os._exit(7)')
        child = subprocess.Popen([sys.executable, '-c', script, str(self.path)], cwd=root,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True)
        try:
            # Bound the startup handshake even if the child fails or hangs.
            ready = Event()
            output = []
            def receive():
                output.append(child.stdout.readline())
                ready.set()
            reader = Thread(target=receive, daemon=True)
            reader.start()
            self.assertTrue(ready.wait(10), 'lease child did not report readiness')
            self.assertEqual(output, ['owned\n'])
            with self.assertRaises(JobLeaseBusy):
                JobLease(self.path)
            child.stdin.write('\n')
            child.stdin.flush()
            self.assertEqual(child.wait(timeout=10), 7)
            reopened = JobLease(self.path)
            reopened.close()
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
            for pipe in (child.stdin, child.stdout, child.stderr):
                pipe.close()

    def test_active_operations_block_close_and_closed_owner_cannot_reenter(self):
        owner = JobLifecycle(JobLease(self.path))
        self.addCleanup(owner.close)
        entered, release = Event(), Event()
        errors = []
        def operation():
            try:
                with owner.operation():
                    entered.set()
                    if not release.wait(10):
                        raise TimeoutError('operation did not release')
                    with owner.operation():
                        pass
            except Exception as exc:
                errors.append(exc)
        worker = Thread(target=operation)
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            with self.assertRaisesRegex(RuntimeError, 'JOB_BUSY'):
                owner.close()
            with self.assertRaises(JobLeaseBusy):
                JobLease(self.path)
        finally:
            release.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        owner.close()
        with self.assertRaisesRegex(RuntimeError, 'JOB_CLOSED'):
            with owner.operation():
                self.fail('closed owner entered')
        new = JobLease(self.path)
        new.close()

    def test_exception_releases_operation_and_decorator_preserves_nested_access(self):
        class Fixture:
            def __init__(self, lifecycle):
                self._lifecycle = lifecycle

            @job_operation
            def outer(self):
                self.inner()

            @job_operation
            def inner(self):
                raise ValueError('synthetic error')

        lifecycle = JobLifecycle(JobLease(self.path))
        self.addCleanup(lifecycle.close)
        fixture = Fixture(lifecycle)
        with self.assertRaisesRegex(ValueError, 'synthetic error'):
            fixture.outer()
        lifecycle.close()
        with self.assertRaisesRegex(RuntimeError, 'JOB_CLOSED'):
            fixture.outer()
