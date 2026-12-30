"""The local Argos adapter must not reach an upstream online provider graph."""
from enum import Enum
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest import mock

from videotranslator.translation.local.argos_engine import (
    ArgosEngine, OfflineArgosSentencizer, find_argos_translation,
    get_argos_translation_module,
)


class Provider(Enum):
    OPENNMT = 0
    LIBRETRANSLATE = 1
    OPENAI = 2


class PackageTranslation:
    def __init__(self):
        self.translate = mock.Mock(return_value="local")


class CachedTranslation:
    def __init__(self, underlying):
        self.underlying = underlying


class CompositeTranslation:
    def __init__(self, t1, t2):
        self.t1, self.t2 = t1, t2


class IdentityTranslation:
    pass


class OnlineTranslation:
    def __init__(self):
        self.translate = mock.Mock(side_effect=AssertionError("online send"))


class ArgosProviderBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.package = ModuleType("argostranslate")
        self.package.__path__ = []
        self.settings = ModuleType("argostranslate.settings")
        self.settings.ModelProvider = Provider
        self.settings.model_provider = Provider.OPENNMT
        self.settings.ChunkType = SimpleNamespace(MINISBD=5)
        self.settings.chunk_type = 5
        self.module = ModuleType("argostranslate.translate")
        self.module.settings = self.settings
        self.module.MiniSBDSentencizer = OfflineArgosSentencizer
        self.module.installed_translates = []
        self.module.PackageTranslation = PackageTranslation
        self.module.CachedTranslation = CachedTranslation
        self.module.CompositeTranslation = CompositeTranslation
        self.module.IdentityTranslation = IdentityTranslation
        self.src = SimpleNamespace(code="en", get_translation=mock.Mock())
        self.dst = SimpleNamespace(code="ru")
        self.module.get_installed_languages = mock.Mock(return_value=[self.src, self.dst])
        self.package.settings = self.settings
        self.package.translate = self.module
        self.modules = mock.patch.dict(sys.modules, {
            "argostranslate": self.package,
            "argostranslate.settings": self.settings,
            "argostranslate.translate": self.module,
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_nonlocal_provider_denied_before_language_discovery(self):
        for provider in (Provider.LIBRETRANSLATE, Provider.OPENAI, None):
            with self.subTest(provider=provider):
                self.settings.model_provider = provider
                with self.assertRaises(RuntimeError):
                    get_argos_translation_module()
                self.assertFalse(ArgosEngine().available("en", "ru"))
                with mock.patch("videotranslator.translation.local.argos_engine.enable_sentencepiece_unicode_paths"):
                    with self.assertRaises(RuntimeError):
                        ArgosEngine().translate("Hello", "en", "ru")
                self.module.get_installed_languages.assert_not_called()

    def test_provider_rechecked_at_graph_boundary(self):
        self.assertIs(get_argos_translation_module(), self.module)
        self.settings.model_provider = Provider.LIBRETRANSLATE
        with self.assertRaises(RuntimeError):
            find_argos_translation(self.module, "en", "ru")
        self.module.get_installed_languages.assert_not_called()

    def test_cached_online_and_mixed_pivot_route_rejected(self):
        online = OnlineTranslation()
        for route in (online, CachedTranslation(online),
                      CompositeTranslation(PackageTranslation(), online)):
            self.src.get_translation.return_value = route
            self.assertIsNone(find_argos_translation(self.module, "en", "ru"))
            self.assertFalse(ArgosEngine().available("en", "ru"))
            with mock.patch("videotranslator.translation.local.argos_engine.enable_sentencepiece_unicode_paths"):
                with self.assertRaises(RuntimeError):
                    ArgosEngine().translate("Hello", "en", "ru")
        online.translate.assert_not_called()

    def test_direct_and_local_pivot_remain_available(self):
        direct = PackageTranslation()
        for route in (direct, CachedTranslation(direct),
                      CompositeTranslation(CachedTranslation(direct), PackageTranslation())):
            self.src.get_translation.return_value = route
            self.assertIs(find_argos_translation(self.module, "en", "ru"), route)
            self.assertTrue(ArgosEngine().available("en", "ru"))

    def test_malformed_cyclic_route_fails_closed(self):
        cycle = CachedTranslation(None)
        cycle.underlying = cycle
        self.src.get_translation.return_value = cycle
        self.assertIsNone(find_argos_translation(self.module, "en", "ru"))
        self.assertFalse(ArgosEngine().available("en", "ru"))

    def test_branching_graph_has_bounded_total_work(self):
        route = PackageTranslation()
        for _ in range(20):
            route = CompositeTranslation(route, route)
        self.src.get_translation.return_value = route
        self.assertIsNone(find_argos_translation(self.module, "en", "ru"))


if __name__ == "__main__":
    unittest.main()
