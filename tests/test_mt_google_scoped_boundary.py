"""Bounded scoped Google adapter tests; never use real HTTP."""
import unittest
from unittest.mock import Mock, patch

from tools.local_mt_dispatch_guard import DispatchGuard
from videotranslator.network.guard import ReusableGoogleTranslator
from videotranslator.translation.consent import ConsentScope, ConsentSnapshot, OnlineGrant

PROVIDER = "google-json-gtx"
TEXT = frozenset({"target_text"})
EMPTY = frozenset()


class ScopedGoogleTests(unittest.TestCase):
    def setUp(self):
        self.scope = ConsentScope("translation_job", "job-a")
        self.guard = DispatchGuard(consent_scope=self.scope,
                                   approved_providers=frozenset({PROVIDER}))
        self.session = Mock()
        self.session.get.return_value.status_code = 200
        self.session.get.return_value.json.return_value = [[["translated"]]]
        self.factory = Mock(return_value=self.session)

    def grant(self, *ops):
        self.guard.set_scoped_consent(ConsentSnapshot(self.scope, frozenset(
            OnlineGrant(PROVIDER, op, EMPTY if op == "construct" else TEXT)
            for op in ops)))

    def client(self, scope=None):
        return ReusableGoogleTranslator.for_scoped_job(
            "ru", guard=self.guard, scope=scope or self.scope,
            transport_factory=self.factory)

    def test_denied_before_factory_and_legacy_allowlist_cannot_bypass(self):
        with self.assertRaises(PermissionError):
            self.client()
        self.factory.assert_not_called()
        with self.assertRaises(PermissionError):
            self.guard.set_allowed(frozenset({PROVIDER}))
        self.grant("translate")
        with self.assertRaises(PermissionError):
            self.client()
        self.factory.assert_not_called()

    def test_clean_json_only_and_no_global_proxy(self):
        self.grant("construct", "translate")
        with patch("videotranslator.network.guard.importlib.import_module") as imported:
            client = self.client()
            self.assertEqual(client.translate("source"), "translated")
        imported.assert_not_called()
        self.assertEqual(self.session.get.call_count, 1)
        args, kwargs = self.session.get.call_args
        self.assertEqual(args, ("https://translate.googleapis.com/translate_a/single",))
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertEqual(kwargs["params"]["q"], "source")
        client.close()
        self.session.close.assert_called_once()

    def test_wrong_job_and_unapproved_provider(self):
        self.grant("construct", "translate")
        with self.assertRaises(PermissionError):
            self.client(ConsentScope("translation_job", "job-a"))
        self.factory.assert_not_called()
        self.guard = DispatchGuard(consent_scope=self.scope)
        self.grant("construct", "translate")
        with self.assertRaises(PermissionError):
            self.client()
        self.factory.assert_not_called()

    def test_repair_separate_and_mobile_forbidden(self):
        self.grant("construct", "translate")
        client = self.client()
        with self.assertRaises(PermissionError):
            client.translate("source", operation="repair")
        with self.assertRaises(PermissionError):
            client._translate_mobile("source")
        self.session.get.assert_not_called()
        self.grant("construct", "repair")
        client = self.client()
        with self.assertRaises(PermissionError):
            client.translate("source")
        self.assertEqual(client.translate("source", operation="repair"), "translated")

    def test_revoke_during_pacing_and_regrant_needs_fresh_client(self):
        self.grant("construct", "translate")
        client = self.client()
        with patch.object(client, "_pace", side_effect=lambda: self.grant()):
            with self.assertRaises(PermissionError):
                client.translate("source")
        self.session.get.assert_not_called()
        self.grant("construct", "translate")
        with self.assertRaises(PermissionError):
            client.translate("source")
        self.session.get.assert_not_called()
        self.assertEqual(self.client().translate("source"), "translated")

    def test_revoke_during_response_discards_result(self):
        self.grant("construct", "translate")
        client = self.client()
        def get(*args, **kwargs):
            self.grant()
            return response
        response = self.session.get.return_value
        self.session.get.side_effect = get
        with self.assertRaises(PermissionError):
            client.translate("source")
        self.session.get.assert_called_once()

    def test_no_fallback_on_redirect_or_transport_failure(self):
        self.grant("construct", "translate")
        client = self.client()
        self.session.get.return_value.status_code = 302
        with self.assertRaises(RuntimeError):
            client.translate("source")
        self.session.get.assert_called_once()
        self.session.get.reset_mock()
        self.session.get.side_effect = OSError("fake failure")
        with self.assertRaises(OSError):
            client.translate("source")
        self.session.get.assert_called_once()

    def test_revoke_during_factory_closes_and_denies(self):
        self.grant("construct", "translate")
        def factory():
            self.grant()
            return self.session
        self.factory.side_effect = factory
        with self.assertRaises(PermissionError):
            self.client()
        self.session.close.assert_called_once()

    def test_unscoped_start_cannot_bypass_scoped_consent(self):
        self.grant("construct", "translate")
        send = Mock()
        self.assertIsNone(self.guard.start(self.guard.prepare("1"), PROVIDER, send))
        send.assert_not_called()

    def test_cancel_denies_future_requests(self):
        self.grant("construct", "translate")
        client = self.client()
        self.guard.cancel()
        with self.assertRaises(PermissionError):
            client.translate("source")
        self.session.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
