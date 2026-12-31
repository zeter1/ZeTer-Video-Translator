"""Regression runner selection and Tcl isolation contract."""
import ast
from pathlib import Path
import tempfile
import unittest

from tools.run_regression import isolated_modules, select_cases, imports_tk


class RunnerIsolationTests(unittest.TestCase):
    def test_detects_tk_aliases_and_indirect_fixture_imports(self):
        self.assertTrue(imports_tk(ast.parse("import tkinter as tk")))
        self.assertTrue(imports_tk(ast.parse("from tkinter import Tcl as Interpreter")))
        self.assertTrue(imports_tk(ast.parse("root = gui.Tk()")))
        self.assertFalse(imports_tk(ast.parse("from threading import Thread")))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "test_gui.py").write_text("import tkinter as tk\n", encoding="utf-8")
            (root / "test_indirect.py").write_text("from test_gui import make_root\n", encoding="utf-8")
            (root / "test_deep.py").write_text("from test_indirect import make_root\n", encoding="utf-8")
            (root / "test_plain.py").write_text("import threading\n", encoding="utf-8")
            self.assertEqual(isolated_modules(root), ["test_deep", "test_gui", "test_indirect"])

    def test_partition_covers_every_case_once_including_duplicate_discovery(self):
        def case(module):
            kind = type("Example", (unittest.TestCase,), {"__module__": module})
            return kind()
        cases = [case("test_plain"), case("test_gui"), case("test_other"), case("test_gui")]
        isolated = {"test_gui", "test_other"}
        groups = [select_cases(cases, isolated)] + [
            select_cases(cases, isolated, module) for module in sorted(isolated)]
        self.assertEqual([len(group) for group in groups], [1, 2, 1])
        self.assertCountEqual([id(c) for group in groups for c in group], [id(c) for c in cases])

    def test_actual_modal_and_tcl_modules_are_isolated(self):
        isolated = set(isolated_modules())
        self.assertTrue({"test_modal_ownership", "test_quality_settings", "test_external_ai_ui",
                         "test_mixer_settings_ui"} <= isolated)


if __name__ == "__main__":
    unittest.main()
