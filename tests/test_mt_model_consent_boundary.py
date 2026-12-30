"""MT model admission regressions; no actual network or model operations."""
import threading
import unittest
from unittest.mock import Mock, patch

from videotranslator.pipeline.translation import TranslationMixin
from videotranslator.translation.local.manager import LocalTranslationManager
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.translation.consent import ConsentScope, ConsentSnapshot, ModelGrant


class MTModelConsentBoundaryTests(unittest.TestCase):
    def owner(self):
        item = TranslationMixin()
        item.hybrid_translation_settings = {
            "quality_mode": "smart", "local_first": True,
            "auto_install_argos_pairs": True,
        }
        item.log = Mock()
        item._problem = Mock()
        return item

    def test_job_cannot_enable_downloads_on_new_or_reused_manager(self):
        owner = self.owner()
        with patch("videotranslator.pipeline.translation.LocalTranslationManager") as factory:
            owner._get_local_translation_manager()
            self.assertIs(factory.call_args.kwargs["auto_install_pairs"], False)
        owner.local_translation_manager = Mock(auto_install_pairs=True)
        self.assertIs(owner._get_local_translation_manager().auto_install_pairs, False)

    def test_legacy_flag_cannot_install_missing_pair(self):
        manager = LocalTranslationManager.__new__(LocalTranslationManager)
        manager.auto_install_pairs = True
        manager.has_local_route = Mock(return_value=False)
        manager.model_manager = Mock()
        manager.model_manager.ensure_argos_pair.return_value = True
        manager.refresh = Mock()
        manager.log = Mock()
        with patch("importlib.util.find_spec", return_value=object()):
            result = manager.ensure_pair("en", "ru")
        manager.model_manager.ensure_argos_pair.assert_not_called()
        manager.refresh.assert_not_called()
        self.assertFalse(result)

    def test_installed_route_and_identity_still_work(self):
        manager = LocalTranslationManager.__new__(LocalTranslationManager)
        manager.has_local_route = Mock(return_value=True)
        manager.model_manager = Mock()
        self.assertTrue(manager.ensure_pair("en", "ru"))
        self.assertTrue(manager.ensure_pair("ru", "ru"))
        manager.model_manager.ensure_argos_pair.assert_not_called()

    def model(self):
        manager = RuntimeModelManager.__new__(RuntimeModelManager)
        manager._install_lock = threading.RLock()
        manager.status = Mock(return_value={"installed": False})
        manager._read_manifest = Mock(return_value={"previous": True})
        manager.install = Mock(return_value={"installed": True})
        return manager

    def test_missing_model_action_cannot_repair_translation_model(self):
        manager = self.model()
        result = manager.update_if_needed("argos-en-ru")
        manager.install.assert_not_called()
        self.assertEqual(result["maintenance_action"], "repair_needed")

    def test_scoped_exact_model_repair_and_revocation(self):
        scope = ConsentScope("model_action", "explicit action")
        snapshot = ConsentSnapshot(scope, model_grants=frozenset({ModelGrant("argos-en-ru", "repair")}))
        manager = self.model()
        current = Mock(return_value=snapshot)
        result = manager.update_if_needed("argos-en-ru", consent_scope=scope, current_consent=current)
        manager.install.assert_called_once_with("argos-en-ru", progress_cb=None, force=True)
        self.assertEqual(result["maintenance_action"], "repaired")
        for denied in (None, ConsentSnapshot(ConsentScope("model_action", "explicit action"),
                      model_grants=snapshot.model_grants),
                      ConsentSnapshot(scope, model_grants=frozenset({ModelGrant("marian-en-ru", "repair")})),
                      ConsentSnapshot(scope, model_grants=frozenset({ModelGrant("argos-en-ru", "install")}))):
            manager = self.model()
            result = manager.update_if_needed("argos-en-ru", consent_scope=scope,
                                              current_consent=lambda: denied)
            manager.install.assert_not_called()
            self.assertEqual(result["maintenance_action"], "repair_needed")

    def test_repair_rechecks_after_progress_callback(self):
        scope = ConsentScope("model_action", "explicit repair")
        snapshot = ConsentSnapshot(scope, model_grants=frozenset({ModelGrant("argos-en-ru", "repair")}))
        manager = self.model()
        current = Mock(return_value=snapshot)
        def revoke(_message):
            current.return_value = None
        result = manager.update_if_needed("argos-en-ru", progress_cb=revoke,
                                          consent_scope=scope, current_consent=current)
        manager.install.assert_not_called()
        self.assertEqual(result["maintenance_action"], "repair_needed")

    def test_catalog_update_requires_separate_explicit_action(self):
        manager = self.model()
        manager.status.return_value = {"installed": True}
        manager._catalog_changed = Mock(return_value=True)
        scope = ConsentScope("model_action", "repair only")
        snapshot = ConsentSnapshot(scope, model_grants=frozenset({ModelGrant("argos-en-ru", "repair")}))
        result = manager.update_if_needed("argos-en-ru", consent_scope=scope,
                                          current_consent=lambda: snapshot)
        manager.install.assert_not_called()
        self.assertEqual(result["maintenance_action"], "update_available")
