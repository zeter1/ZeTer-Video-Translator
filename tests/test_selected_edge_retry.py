import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from videotranslator.pipeline.tts_generate import TTSGenerateMixin
from videotranslator.network.guard import NetworkStormGuard


class SelectedEdgeRetryTests(unittest.TestCase):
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
