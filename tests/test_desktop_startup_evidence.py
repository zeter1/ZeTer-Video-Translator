import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from videotranslator.ui.desktop.host import Window


class DesktopStartupEvidenceTests(unittest.TestCase):
    def window(self):
        w = object.__new__(Window)
        w.app = Mock(_closing=False)
        w.closed = w.painted = w.sta = False
        w.active = w.loaded = True
        w.core = SimpleNamespace(Source="about:blank")
        w.key, w.seq = "test", 0
        w.startup_phase = "runtime"
        w.started_at = time.monotonic()
        w.view = Mock()
        w.close = Mock()
        return w

    def test_initialization_exception_keeps_exception_evidence(self):
        w = self.window()
        w.fallback = Mock()
        ole = Mock()
        ole.ole32.OleInitialize.return_value = 0
        with patch("videotranslator.ui.desktop.host.ctypes.windll", ole, create=True), patch(
                "videotranslator.ui.desktop.host.load_runtime", side_effect=OSError("loader unavailable")):
            w._begin()
        w.app.problem_logger.write_exception.assert_called_once()
        self.assertEqual(w.app.problem_logger.write_exception.call_args.args[0], "desktop_view_failed")
        self.assertEqual(w.startup_phase, "runtime")
        self.assertGreater(w.deadline - w.started_at, 18)
        w.fallback.assert_called_once_with("OSError")

    def test_fallback_records_exact_startup_phase_before_closing(self):
        w = self.window()
        w.startup_phase = "controller"
        w.fallback("WebView2 timeout")
        args, kwargs = w.app._problem.call_args
        self.assertEqual(args[0], "desktop_fallback")
        self.assertEqual(kwargs["phase"], "controller")
        self.assertEqual(kwargs["reason"], "WebView2 timeout")
        self.assertFalse(kwargs["painted"])
        w.close.assert_called_once_with(reopen=True)

    def test_script_error_records_only_bounded_metadata(self):
        w = self.window()
        w._dispatch(json.dumps(["test", 1, "uiError",
            {"kind": "TypeError", "line": 45, "column": 7, "message": "private text"}]))
        args, kwargs = w.app._problem.call_args
        self.assertEqual(args[0], "desktop_script_error")
        self.assertEqual(kwargs["kind"], "TypeError")
        self.assertEqual(kwargs["line"], 45)
        self.assertNotIn("message", kwargs)
        self.assertEqual(w.failure, "Interface script")
