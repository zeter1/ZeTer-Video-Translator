import unittest
from dataclasses import replace

from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy, rank_routes


class AutoPolicyTests(unittest.TestCase):
    def setUp(self):
        self.local = InventoryEntry('local', 'local', frozenset({('en', 'ru')}),
                                    True, True, True, 400, 0)
        self.online = InventoryEntry('online', 'online', frozenset({('en', 'ru')}),
                                     False, False, True, 0, 0)
        self.policy = RoutePolicy(False, frozenset(), 1000, 0)
        self.ranks = {'local': 1, 'online': 0}

    def route(self, inventory=None, policy=None, ranks=None, pair=('en', 'ru')):
        return rank_routes(self.local_pair if inventory is None else inventory, pair,
                           self.policy if policy is None else policy,
                           self.ranks if ranks is None else ranks)

    @property
    def local_pair(self):
        return (self.local, self.online)

    def test_strict_local_even_if_online_ready(self):
        self.assertEqual(self.route(), ('local',))
        self.assertEqual(self.route(policy=replace(self.policy, allowed_online=frozenset({'online'}))), ('local',))

    def test_only_installed_verified_ready(self):
        for field in ('installed', 'verified', 'ready'):
            with self.subTest(field=field):
                self.assertEqual(self.route(inventory=(replace(self.local, **{field: False}),)), ())

    def test_online_requires_explicit_provider_consent(self):
        enabled = replace(self.policy, allow_online=True)
        self.assertEqual(self.route(policy=enabled), ('local',))
        allowed = replace(enabled, allowed_online=frozenset({'online'}))
        self.assertEqual(self.route(policy=allowed), ('online', 'local'))
        self.assertEqual(self.route(inventory=(self.online,), policy=allowed), ('online',))

    def test_local_preferred_on_equal_evidence(self):
        allowed = replace(self.policy, allow_online=True, allowed_online=frozenset({'online'}))
        self.assertEqual(self.route(policy=allowed, ranks={'local': 1, 'online': 1}), ('local', 'online'))

    def test_resource_and_language_limits(self):
        self.assertEqual(self.route(policy=replace(self.policy, free_ram_mib=399)), ())
        self.assertEqual(self.route(inventory=(replace(self.local, vram_mib=1),)), ())
        self.assertEqual(self.route(pair=('fr', 'ru')), ())

    def test_unranked_candidates_excluded_and_duplicate_ids_rejected(self):
        self.assertEqual(self.route(ranks={}), ())
        with self.assertRaises(ValueError):
            self.route(inventory=(self.local, self.local))

    def test_availability_and_consent_recomputed_per_segment(self):
        allowed = replace(self.policy, allow_online=True, allowed_online=frozenset({'online'}))
        self.assertEqual(self.route(policy=allowed)[0], 'online')
        self.assertEqual(self.route(inventory=(self.local, replace(self.online, ready=False)), policy=allowed)[0], 'local')
        self.assertEqual(self.route(policy=allowed)[0], 'online')
        self.assertEqual(self.route()[0], 'local')

    def test_invalid_budget_or_rank_rejected(self):
        with self.assertRaises(ValueError):
            self.route(policy=replace(self.policy, free_ram_mib=-1))
        with self.assertRaises(ValueError):
            self.route(ranks={'local': True})


if __name__ == '__main__':
    unittest.main()
