import tempfile
import unittest
from unittest import mock
from videotranslator.models.manager_v8 import RuntimeModelManager

class FrozenArgosTests(unittest.TestCase):
    def test_dependency_failure_preserves_cause_and_never_uses_pip(self):
        for route in (False, True):
            with self.subTest(route=route), tempfile.TemporaryDirectory() as folder:
                manager = RuntimeModelManager(folder)
                missing = ModuleNotFoundError("No module named 'sentencepiece'", name="sentencepiece")
                with mock.patch("sys.frozen", True, create=True), \
                     mock.patch("importlib.import_module", side_effect=missing), \
                     mock.patch.object(manager, "_argos_pair_installed", return_value=False), \
                     mock.patch.object(manager, "_pip_install") as pip:
                    with self.assertRaises(RuntimeError) as error:
                        if route:
                            manager.ensure_argos_pair("en", "ru")
                        else:
                            manager._install_argos_pair("en", "ru")
                    pip.assert_not_called()
                    self.assertIs(error.exception.__cause__, missing)
                    self.assertEqual(error.exception.diagnostic_code, "local_runtime_import_failed")
                    self.assertEqual(error.exception.evidence["missing_module"], "sentencepiece")

    def test_native_loader_failure_preserves_dll_context(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = RuntimeModelManager(folder)
            missing = ImportError("DLL load failed: The specified module could not be found", name="sentencepiece._sentencepiece")
            with mock.patch("sys.frozen", True, create=True), \
                 mock.patch("importlib.import_module", side_effect=missing), \
                 mock.patch.object(manager, "_pip_install") as pip:
                with self.assertRaises(RuntimeError) as error:
                    manager._require_argos_package()
                pip.assert_not_called()
                self.assertIs(error.exception.__cause__, missing)
                self.assertEqual(error.exception.evidence["missing_module"], "sentencepiece._sentencepiece")
                self.assertIn("DLL load failed", str(error.exception))

    def test_successful_frozen_package_import_never_calls_pip(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = RuntimeModelManager(folder)
            imported = mock.Mock()
            with mock.patch("sys.frozen", True, create=True), \
                 mock.patch("importlib.import_module", return_value=imported) as load, \
                 mock.patch.object(manager, "_pip_install") as pip:
                self.assertIs(manager._require_argos_package(), imported)
                load.assert_called_once_with("argostranslate.package")
                pip.assert_not_called()

    def test_probe_uses_empty_isolated_profile(self):
        import os
        from pathlib import Path
        from videotranslator.models.packaged_probe import configure_probe_environment
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "чистый профиль"
            with mock.patch.dict(os.environ, {"ZETER_MODEL_SELF_TEST_ROOT": str(root)}):
                self.assertEqual(configure_probe_environment(), root.resolve())
                self.assertEqual(Path(os.environ["ARGOS_PACKAGES_DIR"]), root.resolve() / "argos packages")
                self.assertEqual(Path(os.environ["VIDEO_TRANSLATOR_MODELS_DIR"]), root.resolve() / "модели")
                with self.assertRaises(FileExistsError):
                    configure_probe_environment()

    def test_unicode_loader_reads_exact_bytes_and_keeps_ascii_native(self):
        from pathlib import Path
        from videotranslator.translation.local.sentencepiece_compat import _install_unicode_loader
        class Processor:
            def LoadFromFile(self, arg):
                return ("native", arg)
            load_from_file = LoadFromFile
            def LoadFromSerializedProto(self, arg):
                return ("proto", arg)
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "модель с пробелами.spm"
            p.write_bytes(b"synthetic-tokenizer")
            _install_unicode_loader(Processor)
            first = Processor.LoadFromFile
            _install_unicode_loader(Processor)
            self.assertIs(Processor.LoadFromFile, first)
            self.assertEqual(Processor().LoadFromFile(str(p)), ("proto", b"synthetic-tokenizer"))
            self.assertEqual(Processor().load_from_file(str(p)), ("proto", b"synthetic-tokenizer"))
            self.assertEqual(Processor().LoadFromFile("ascii.spm"), ("native", "ascii.spm"))
            with self.assertRaises(FileNotFoundError):
                Processor().LoadFromFile(str(p.with_name("нет файла.spm")))
