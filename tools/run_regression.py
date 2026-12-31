"""Run all discovered unittests, isolating Tk/Tcl modules in fresh processes."""
from __future__ import annotations

import argparse
import ast
import gc
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
REQUIRED_ISOLATION = {
    "test_modal_ownership", "test_quality_settings", "test_external_ai_ui",
    "test_mixer_settings_ui",
}
TK_CONSTRUCTORS = {"Tk", "Tcl", "Toplevel", "StringVar", "IntVar",
                   "DoubleVar", "BooleanVar", "PhotoImage"}
COUNTS = re.compile(r"^ZETER_TEST_COUNTS (\d+) (\d+) (\d+)$", re.MULTILINE)
MIN_BASELINE = 952


def imports_tk(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
                name.name == "tkinter" or name.name.startswith("tkinter.") for name in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and (
                node.module == "tkinter" or (node.module or "").startswith("tkinter.")):
            return True
        if isinstance(node, ast.Call):
            target = node.func
            if (isinstance(target, ast.Name) and target.id in TK_CONSTRUCTORS
                    or isinstance(target, ast.Attribute) and target.attr in TK_CONSTRUCTORS):
                return True
    return False


def isolated_modules(directory=TESTS):
    modules = {}
    isolated = set()
    for path in sorted(directory.rglob("test_*.py")):
        module = ".".join(path.relative_to(directory).with_suffix("").parts)
        tree = ast.parse(path.read_bytes(), filename=str(path))
        modules[module] = tree
        if module in REQUIRED_ISOLATION or imports_tk(tree):
            isolated.add(module)
    # Include test modules that import Tk fixtures indirectly.
    while True:
        previous = set(isolated)
        for module, tree in modules.items():
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [name.name for name in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                if any(name in previous or name.rsplit(".", 1)[-1] in previous for name in names):
                    isolated.add(module)
        if previous == isolated:
            return sorted(isolated)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def select_cases(cases, isolated, module=None):
    if module is not None:
        return [case for case in cases if case.__class__.__module__ == module]
    return [case for case in cases if case.__class__.__module__ not in isolated]


def child(module):
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS), pattern="test_*.py")
    if loader.errors:
        for error in loader.errors:
            print(error, file=sys.stderr, flush=True)
        return 1
    cases = list(flatten(suite))
    selected = select_cases(cases, set(isolated_modules()), module)
    discovered_count, selected_count = len(cases), len(selected)
    print(f"GROUP {module or 'non-Tk'}: {selected_count} / {discovered_count} discovered tests", flush=True)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(selected))
    executed, success = result.testsRun, result.wasSuccessful()
    # Tcl/widget cycles are collected on the creating thread before process exit.
    del result, selected, cases, suite, loader
    gc.collect()
    print(f"ZETER_TEST_COUNTS {discovered_count} {selected_count} {executed}", flush=True)
    return 0 if success and selected_count == executed else 1


def run_child(module, coverage, coverage_file):
    env = dict(os.environ)
    env.update(PYTHONFAULTHANDLER="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    if coverage:
        env["COVERAGE_FILE"] = str(coverage_file)
    argv = [sys.executable, "-X", "faulthandler"]
    if coverage:
        argv.extend(["-m", "coverage", "run", "--parallel-mode", "--branch", "--source=."])
    argv.extend([str(Path(__file__).resolve()), "--child"])
    if module:
        argv.extend(["--module", module])
    print(f"\n=== Starting {module or 'non-Tk regression'} in a fresh process ===", flush=True)
    try:
        proc = subprocess.run(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=900)
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        print(output, flush=True)
        raise RuntimeError(f"Regression group timed out: {module or 'non-Tk'}") from exc
    print(proc.stdout, end="" if proc.stdout.endswith("\n") else "\n", flush=True)
    if proc.returncode:
        raise RuntimeError(f"Regression group {module or 'non-Tk'} exited {proc.returncode}")
    matches = COUNTS.findall(proc.stdout)
    if len(matches) != 1:
        raise RuntimeError(f"Missing or ambiguous test counts for {module or 'non-Tk'}")
    discovered, selected, executed = map(int, matches[0])
    if selected != executed or (module in REQUIRED_ISOLATION and selected == 0):
        raise RuntimeError(f"Test count mismatch for {module or 'non-Tk'}: {selected} selected, {executed} executed")
    return discovered, executed


def run_all(coverage=False):
    modules = isolated_modules()
    if not REQUIRED_ISOLATION.issubset(modules):
        raise RuntimeError("Required Tk isolation modules missing")
    print("Isolated Tk modules: " + ", ".join(modules), flush=True)
    total = 0
    expected = None
    with tempfile.TemporaryDirectory(prefix="zeter-regression-") as tmp:
        coverage_file = Path(tmp) / ".coverage"
        for module in [None, *modules]:
            discovered, executed = run_child(module, coverage, coverage_file)
            if expected is None:
                expected = discovered
            elif expected != discovered:
                raise RuntimeError("Discovery count changed between regression groups")
            total += executed
        if total != expected or total < MIN_BASELINE:
            raise RuntimeError(f"Incomplete regression: {total} executed, {expected} discovered, minimum {MIN_BASELINE}")
        if coverage:
            env = dict(os.environ, COVERAGE_FILE=str(ROOT / ".coverage"))
            subprocess.run([sys.executable, "-m", "coverage", "combine", tmp],
                           cwd=ROOT, env=env, check=True, timeout=120)
    print(f"REGRESSION TOTAL: {total} tests", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coverage", action="store_true")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--module")
    args = parser.parse_args()
    if args.child:
        raise SystemExit(child(args.module))
    if args.module:
        parser.error("--module requires --child")
    try:
        run_all(args.coverage)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"REGRESSION FAILED: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
