import sys
import subprocess
import threading
import unittest

from videotranslator.core.cancel import CancelledError
from videotranslator.media.process import run_subprocess


class BoundedProbeCaptureTests(unittest.TestCase):
    def run_child(self, code, **kwargs):
        return run_subprocess([sys.executable, "-c", code], timeout=kwargs.pop("timeout", 5),
                              max_capture_bytes=kwargs.pop("limit", 65536), **kwargs)

    def test_normal_output(self):
        result = self.run_child("print('ok')")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_overflow_stdout_and_stderr(self):
        for stream in ("stdout", "stderr"):
            with self.subTest(stream=stream):
                with self.assertRaisesRegex(ValueError, "capture limit"):
                    self.run_child("import sys; sys."+stream+".buffer.write(b'x'*1000000)")

    def test_combined_output_budget(self):
        with self.assertRaisesRegex(ValueError, "capture limit"):
            self.run_child("import sys; sys.stdout.buffer.write(b'x'*40000); sys.stderr.buffer.write(b'y'*40000)")

    def test_timeout_and_cancel(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_child("import time; time.sleep(10)", timeout=.15)
        event = threading.Event()
        timer = threading.Timer(.15, event.set)
        timer.start()
        try:
            with self.assertRaises(CancelledError):
                self.run_child("import time; time.sleep(10)", cancel_event=event)
        finally:
            timer.cancel()
            timer.join()
