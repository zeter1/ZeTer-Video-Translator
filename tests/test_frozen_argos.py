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


    def test_argos_splitter_preserves_text_and_bounds_long_chunks(self):
        from videotranslator.translation.local.argos_engine import OfflineArgosSentencizer
        splitter = OfflineArgosSentencizer(None)
        self.assertEqual(splitter.split_sentences("Hello world. This is a test!"),
                         ["Hello world.", "This is a test!"])
        self.assertEqual(splitter.split_sentences("你好。世界！"), ["你好。", "世界！"])
        self.assertEqual(splitter.split_sentences("  "), [])
        text = "word " * 300 + "x" * 901 + " end."
        chunks = splitter.split_sentences(text)
        self.assertTrue(all(0 < len(chunk) <= splitter.MAX_CHARS for chunk in chunks))
        self.assertEqual("".join("".join(chunk.split()) for chunk in chunks),
                         "".join(text.split()))

    def test_argos_absent_route_is_not_reported_as_available(self):
        from types import SimpleNamespace
        from videotranslator.translation.local.argos_engine import ArgosEngine
        src = SimpleNamespace(code="en", get_translation=mock.Mock(return_value=None))
        dst = SimpleNamespace(code="ru")
        local_provider = object()
        class LocalRoute:
            def __init__(self):
                self.translate = mock.Mock()
        settings = SimpleNamespace(ModelProvider=SimpleNamespace(OPENNMT=local_provider),
                                   model_provider=local_provider)
        module = SimpleNamespace(get_installed_languages=lambda: [src, dst],
                                 settings=settings, PackageTranslation=LocalRoute)
        with mock.patch("videotranslator.translation.local.argos_engine.get_argos_translation_module",
                        return_value=module), \
             mock.patch("videotranslator.translation.local.argos_engine.enable_sentencepiece_unicode_paths"):
            engine = ArgosEngine()
            self.assertFalse(engine.available("en", "ru"))
            self.assertFalse(RuntimeModelManager._argos_pair_installed("en", "ru"))
            with self.assertRaisesRegex(RuntimeError, "маршрут перевода"):
                engine.translate("Hello", "en", "ru")
            real_route = LocalRoute()
            real_route.translate.return_value = "Привет"
            src.get_translation.return_value = real_route
            self.assertTrue(engine.available("en", "ru"))
            self.assertTrue(RuntimeModelManager._argos_pair_installed("en", "ru"))
            self.assertEqual(engine.translate("Hello", "en", "ru"), "Привет")
            real_route.translate.assert_called_once_with("Hello")

    def test_real_argos_graph_accepts_supported_offline_splitter(self):
        import importlib.util
        from types import SimpleNamespace
        if importlib.util.find_spec("argostranslate") is None:
            self.skipTest("optional Argos runtime not installed")
        import argostranslate.settings as settings
        import argostranslate.translate as translate_module
        from videotranslator.translation.local.argos_engine import (
            OfflineArgosSentencizer, find_argos_translation, get_argos_translation_module,
        )
        pkg = SimpleNamespace(type="translate", from_code="en", to_code="ru",
                              from_name="English", to_name="Russian")
        translate_module.get_installed_languages.cache_clear()
        try:
            with mock.patch.object(settings, "chunk_type", settings.ChunkType.NONE), \
                 mock.patch.object(translate_module, "MiniSBDSentencizer",
                                   translate_module.MiniSBDSentencizer), \
                 mock.patch.object(translate_module, "installed_translates", []), \
                 mock.patch.object(translate_module.package, "get_installed_packages",
                                   return_value=[pkg]):
                # Reproduce the actual upstream NONE failure, then exercise
                # the actual Argos language graph (no model/GPU/network).
                self.assertIsNone(find_argos_translation(translate_module, "en", "ru"))
                configured = get_argos_translation_module()
                self.assertEqual(settings.chunk_type, settings.ChunkType.MINISBD)
                route = find_argos_translation(configured, "en", "ru")
                self.assertIsNotNone(route)
                self.assertIsInstance(route.underlying.sentencizer, OfflineArgosSentencizer)
                self.assertIs(get_argos_translation_module(), configured)
                self.assertIs(find_argos_translation(configured, "en", "ru"), route)
        finally:
            translate_module.get_installed_languages.cache_clear()
