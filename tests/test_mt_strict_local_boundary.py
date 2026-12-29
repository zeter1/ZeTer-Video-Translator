"""Strict-local production boundary regressions. All providers are fake."""
import unittest
from unittest.mock import Mock, patch

from videotranslator.pipeline.translation import TranslationMixin


class StrictLocalBoundaryTests(unittest.TestCase):
    def make_owner(self):
        owner = TranslationMixin()
        owner.hybrid_translation_settings = {
            "quality_mode": "offline", "local_first": True,
            "auto_install_argos_pairs": True,
        }
        owner.source_language = "en"
        owner.target_info = {"code": "ru"}
        owner.translation_client = None
        owner.translator = None
        owner._check_cancel = Mock()
        owner._sleep_or_cancel = Mock()
        owner.translation_network_guard = Mock()
        owner._problem = Mock()
        owner.log = Mock()
        return owner

    def test_offline_direct_client_construction_is_denied(self):
        owner = self.make_owner()
        with patch("videotranslator.pipeline.translation.ReusableGoogleTranslator") as factory, \
             patch("videotranslator.pipeline.translation.install_requests_default_timeout") as timeout:
            with self.assertRaises(RuntimeError):
                owner._get_translation_client()
            factory.assert_not_called()
            timeout.assert_not_called()
            self.assertIsNone(owner.translation_client)

    def test_offline_preexisting_client_cannot_be_acquired(self):
        owner = self.make_owner()
        owner.translation_client = Mock()
        with self.assertRaises(RuntimeError):
            owner._get_translation_client()

    def test_offline_local_manager_does_not_inherit_install_flag(self):
        owner = self.make_owner()
        with patch("videotranslator.pipeline.translation.LocalTranslationManager") as factory:
            owner._get_local_translation_manager()
            self.assertIs(factory.call_args.kwargs["auto_install_pairs"], False)

    def test_offline_existing_manager_cannot_keep_install_flag(self):
        owner = self.make_owner()
        owner.local_translation_manager = Mock(auto_install_pairs=True)
        self.assertIs(owner._get_local_translation_manager().auto_install_pairs, False)

    def test_offline_single_and_batch_do_not_reach_google_or_network_guard(self):
        owner = self.make_owner()
        rows = [(1, {"source": "Hello"}), (2, {"source": "World"})]
        with patch("videotranslator.pipeline.translation.ReusableGoogleTranslator") as factory, \
             patch("videotranslator.pipeline.translation.install_requests_default_timeout") as timeout:
            with self.assertRaises(RuntimeError):
                owner._translate_google_segment("Hello")
            with self.assertRaises(RuntimeError):
                owner._translate_google_records_batch(rows)
            factory.assert_not_called()
            timeout.assert_not_called()
            owner.translation_network_guard.before_request.assert_not_called()
            self.assertTrue(all("translated" not in row for _, row in rows))
