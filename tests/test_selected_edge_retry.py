import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from videotranslator.pipeline.tts_generate import TTSGenerateMixin, SelectedEdgeRecoveryBudget
from videotranslator.network.guard import NetworkStormGuard


class SelectedEdgeRetryTests(unittest.TestCase):
    def test_budget_counts_outage_once_and_reduces_concurrency(self):
        now = [0.0]
        budget = SelectedEdgeRecoveryBudget(limit=10, clock=lambda: now[0])
        self.assertTrue(budget.try_enter())
        self.assertTrue(budget.try_enter())
        budget.failure()
        budget.leave()
        self.assertFalse(budget.try_enter())
        budget.leave()
        self.assertTrue(budget.try_enter())
        budget.leave()
        now[0] = 4
        budget.failure()
        self.assertEqual(budget.remaining(), 6)
        budget.recovered()
        now[0] = 100
        self.assertEqual(budget.remaining(), 6)
        budget.failure()
        now[0] = 106
        self.assertEqual(budget.remaining(), 0)
        self.assertFalse(budget.try_enter())

    def test_exhausted_budget_prevents_new_network_requests(self):
        h = Mock()
        now = [0.0]
        budget = SelectedEdgeRecoveryBudget(limit=5, clock=lambda: now[0])
        h._selected_edge_recovery_budget = budget
        budget.failure()
        now[0] = 5
        self.assertIsNone(TTSGenerateMixin._retry_selected_edge(
            h, "test", "unused", "voice", 0, 9, "+0%", "ru", "hash", "key"))
        h._run_edge_tts.assert_not_called()
        h.tts_cache.store.assert_not_called()

    def test_retries_selected_voice_and_caches_only_success(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "audio.mp3")
            h = Mock()
            now = [1.0]
            h.edge_network_guard = NetworkStormGuard(clock=lambda: now[0], threshold=2,
                                                     recovery_successes=1, initial_pause_sec=2)
            h.edge_parallel_gate = threading.Semaphore(2)
            h._acquire_network_gate.side_effect = lambda gate: gate.acquire()
            h._sleep_or_cancel.side_effect = lambda sec: now.__setitem__(0, now[0] + sec)
            seen = []
            def run(text, path, voice, rate):
                seen.append(voice)
                if len(seen) <= 2:
                    raise ConnectionError("WebSocket closed")
                Path(path).write_bytes(b"x" * 300)
            h._run_edge_tts.side_effect = run
            value = TTSGenerateMixin._retry_selected_edge(
                h, "test", path, "ru-RU-DmitryNeural", 0, 1, "+0%", "ru", "hash", "key")
            self.assertEqual(value, "edge_tts")
            self.assertEqual(seen, ["ru-RU-DmitryNeural"] * 3)
            h.tts_cache.store.assert_called_once()

    def test_long_transient_outage_recovers_without_voice_substitution(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "audio.mp3")
            h = Mock()
            now = [1.0]
            h.edge_network_guard = NetworkStormGuard(clock=lambda: now[0], threshold=2,
                                                     recovery_successes=1, initial_pause_sec=2)
            h._selected_edge_recovery_budget = SelectedEdgeRecoveryBudget(clock=lambda: now[0])
            h.edge_parallel_gate = threading.Semaphore(2)
            h._acquire_network_gate.side_effect = lambda gate: gate.acquire()
            h._sleep_or_cancel.side_effect = lambda sec: now.__setitem__(0, now[0] + sec)
            seen = []
            def run(text, path, voice, rate):
                seen.append((now[0], voice))
                if now[0] < 601:
                    raise ConnectionError("ConnectionClosedBeforeAudio 1006")
                Path(path).write_bytes(b"x" * 300)
            h._run_edge_tts.side_effect = run
            value = TTSGenerateMixin._retry_selected_edge(
                h, "test", path, "ru-RU-DmitryNeural", 0, 1, "+0%", "ru", "hash", "key")
            self.assertEqual(value, "edge_tts")
            self.assertGreater(now[0], 600)
            self.assertGreater(len(seen), 8)
            self.assertTrue(all(voice == "ru-RU-DmitryNeural" for _, voice in seen))
            self.assertTrue(all(b[0] - a[0] >= 5 for a, b in zip(seen, seen[1:])))
            h.tts_cache.store.assert_called_once()

    def test_permanent_configuration_error_does_not_retry_forever(self):
        with tempfile.TemporaryDirectory() as temp:
            h = Mock()
            h.edge_network_guard = NetworkStormGuard()
            h.edge_parallel_gate = threading.Semaphore(2)
            h._acquire_network_gate.side_effect = lambda gate: gate.acquire()
            h._run_edge_tts.side_effect = ValueError("Invalid voice")
            result = TTSGenerateMixin._retry_selected_edge(
                h, "test", str(Path(temp) / "audio.mp3"), "invalid", 0, 1,
                "+0%", "ru", "hash", "key")
            self.assertIsNone(result)
            h._run_edge_tts.assert_called_once()
            h.tts_cache.store.assert_not_called()
