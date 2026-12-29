"""Production-facing consent declarations; synthetic providers, never network."""
import unittest
from unittest.mock import Mock

from tools.local_mt_dispatch_guard import DispatchGuard
from videotranslator.translation.consent import (
    ConsentScope, ConsentSnapshot, ModelGrant, OnlineGrant,
    online_allowed, model_action_allowed,
)

EMPTY = frozenset()
TEXT = frozenset({"target_text"})
CONTEXT = TEXT | {"neighbor_context"}
ALLOW = frozenset({"fake-google", "fake-other"})


class ConsentContractTests(unittest.TestCase):
    def setUp(self):
        self.job = ConsentScope("translation_job", "synthetic-job")
        self.action = ConsentScope("model_action", "synthetic-install")

    def snapshot(self, *grants):
        return ConsentSnapshot(self.job, frozenset(grants))

    def test_missing_and_empty_consent_denies_every_external_operation(self):
        for current in (None, self.snapshot(), True, {"allow_online": True}):
            for op, data in (("construct", EMPTY), ("probe", EMPTY),
                             ("translate", TEXT), ("repair", TEXT)):
                with self.subTest(current=type(current), op=op):
                    self.assertFalse(online_allowed(current, self.job, "fake-google",
                                                    op, data, ALLOW))
            self.assertFalse(model_action_allowed(current, self.job, "argos-en-ru", "install"))

    def test_legacy_flags_and_reconstructed_scope_are_not_grants(self):
        grant = OnlineGrant("fake-google", "translate", TEXT)
        current = self.snapshot(grant)
        self.assertTrue(online_allowed(current, self.job, "fake-google", "translate", TEXT, ALLOW))
        same_label = ConsentScope("translation_job", "synthetic-job")
        self.assertFalse(online_allowed(current, same_label, "fake-google", "translate", TEXT, ALLOW))
        self.assertFalse(online_allowed({"translation_context_online_consent": True}, self.job,
                                        "fake-google", "translate", TEXT, ALLOW))

    def test_exact_provider_and_current_allowlist(self):
        current = self.snapshot(OnlineGrant("fake-google", "translate", TEXT))
        self.assertFalse(online_allowed(current, self.job, "fake-other", "translate", TEXT, ALLOW))
        self.assertFalse(online_allowed(current, self.job, "fake-google", "translate", TEXT, EMPTY))
        self.assertFalse(online_allowed(current, self.job, "fake-google", "translate", TEXT, ["fake-google"]))

    def test_construction_probe_and_repair_are_not_inferred(self):
        current = self.snapshot(OnlineGrant("fake-google", "translate", TEXT))
        for op, data in (("construct", EMPTY), ("probe", EMPTY), ("repair", TEXT)):
            self.assertFalse(online_allowed(current, self.job, "fake-google", op, data, ALLOW))
        current = self.snapshot(OnlineGrant("fake-google", "construct", EMPTY),
                                OnlineGrant("fake-google", "probe", EMPTY))
        self.assertTrue(online_allowed(current, self.job, "fake-google", "construct", EMPTY, ALLOW))
        self.assertTrue(online_allowed(current, self.job, "fake-google", "probe", EMPTY, ALLOW))
        self.assertFalse(online_allowed(current, self.job, "fake-google", "probe", TEXT, ALLOW))

    def test_additional_data_needs_explicit_grant(self):
        current = self.snapshot(OnlineGrant("fake-google", "repair", TEXT))
        self.assertFalse(online_allowed(current, self.job, "fake-google", "repair", CONTEXT, ALLOW))
        current = self.snapshot(OnlineGrant("fake-google", "repair", CONTEXT))
        self.assertTrue(online_allowed(current, self.job, "fake-google", "repair", TEXT, ALLOW))
        self.assertTrue(online_allowed(current, self.job, "fake-google", "repair", CONTEXT, ALLOW))
        self.assertFalse(online_allowed(current, self.job, "fake-google", "repair", CONTEXT | {"glossary"}, ALLOW))
        self.assertFalse(online_allowed(current, self.job, "fake-google", "repair", CONTEXT | {"audio"}, ALLOW))

    def test_install_and_repair_are_separate_explicit_model_actions(self):
        current = ConsentSnapshot(self.action, model_grants=frozenset({ModelGrant("argos-en-ru", "install")}))
        self.assertTrue(model_action_allowed(current, self.action, "argos-en-ru", "install"))
        self.assertFalse(model_action_allowed(current, self.action, "argos-en-ru", "repair"))
        self.assertFalse(model_action_allowed(current, self.action, "argos-en-ru", "maintenance"))
        self.assertFalse(model_action_allowed(current, self.action, "argos-fr-ru", "install"))
        self.assertFalse(model_action_allowed(current, self.job, "argos-en-ru", "install"))
        self.assertFalse(online_allowed(current, self.action, "fake-google", "translate", TEXT, ALLOW))

    def test_invalid_or_mixed_grants_fail_closed(self):
        for args in (("fake-google", "probe", TEXT), ("*", "translate", TEXT),
                     ("fake-google", "translate", EMPTY), ("fake-google", "repair", frozenset({"audio"})),
                     ("fake-google", "translate", {"target_text"})):
            with self.subTest(args=args), self.assertRaises(ValueError):
                OnlineGrant(*args)
        with self.assertRaises(ValueError):
            ConsentSnapshot(self.job, model_grants=frozenset({ModelGrant("argos-en-ru", "install")}))
        with self.assertRaises(ValueError):
            ConsentSnapshot(self.action, frozenset({OnlineGrant("fake-google", "translate", TEXT)}))
        with self.assertRaises(ValueError):
            ModelGrant("argos-en-ru", "maintenance")

    def test_revocation_uses_existing_dispatch_guard_without_another_executor(self):
        current = self.snapshot(OnlineGrant("fake-google", "translate", TEXT))
        guard = DispatchGuard()
        send = Mock()
        def sync(snapshot):
            allowed = frozenset(p for p in ALLOW if online_allowed(snapshot, self.job, p, "translate", TEXT, ALLOW))
            guard.set_allowed(allowed)
        sync(current)
        stamp = guard.prepare("row-1")
        # A fresh current snapshot revokes the grant before any dispatch.
        sync(self.snapshot())
        self.assertIsNone(guard.start(stamp, "fake-google", send))
        send.assert_not_called()
        self.assertFalse(online_allowed(None, self.job, "fake-google", "translate", TEXT, ALLOW))
        # Clean control: explicit current grant allows a trusted fake adapter.
        sync(current)
        self.assertIsNotNone(guard.start(guard.prepare("row-2"), "fake-google", send))
        send.assert_called_once()
