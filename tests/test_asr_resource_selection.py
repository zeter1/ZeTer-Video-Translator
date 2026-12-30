import unittest
from unittest.mock import patch, Mock

from videotranslator.config import MODELS_MAP
from videotranslator.speech.local_asr import choose_automatic, select_automatic, GIB


class ResourceSelectionTests(unittest.TestCase):
    def test_existing_model_indices_and_new_choices(self):
        self.assertEqual(list(MODELS_MAP.values())[:4], ["tiny", "base", "small", "medium"])
        self.assertIn("tinyasr", MODELS_MAP.values())
        self.assertIn("auto", MODELS_MAP.values())
        self.assertNotEqual(MODELS_MAP["TinyASR — EN / RU / UK (CPU)"], "tiny")

    def test_gpu_and_cpu_resources(self):
        installed = {"base", "small", "medium"}
        for ram, vram, cores, cuda, expected in [
            (8, 10, 12, True, (False, "medium")),
            (4, 4, 12, True, (False, "small")),
            (3, 2, 12, True, (False, "base")),
            (8, 0, 12, False, (False, "small")),
            (3, 0, 4, False, (False, "base")),
            (1, 0, 4, False, (True, "base")),
            (4, 0, 8, True, (True, "base")),
        ]:
            with self.subTest(ram=ram, vram=vram, cuda=cuda):
                self.assertEqual(choose_automatic(installed, True, ram=ram*GIB,
                    vram=vram*GIB, cores=cores, cuda=cuda)[:2], expected)

    def test_missing_models_and_node(self):
        kwargs = dict(ram=4*GIB, vram=4*GIB, cores=8, cuda=True)
        self.assertEqual(choose_automatic({"base"}, True, **kwargs)[:2], (False, "base"))
        self.assertEqual(choose_automatic(set(), True, **kwargs)[:2], (True, "base"))
        self.assertEqual(choose_automatic({"small"}, False, **kwargs)[:2], (False, "small"))
        self.assertFalse(choose_automatic(set(), False, **kwargs)[0])

    def test_probe_uses_free_memory_and_node(self):
        with patch("videotranslator.speech.local_asr.available", side_effect=lambda k: k in ("tiny","base")), patch(
                "videotranslator.speech.local_asr.node_runtime.find", return_value=("24", "node")), patch(
                "videotranslator.speech.local_asr._free_ram", return_value=GIB), patch(
                "videotranslator.speech.local_asr.Path.stat", side_effect=OSError), patch(
                "videotranslator.speech.whisper._whisper_cache", {}):
            self.assertEqual(select_automatic(False)[:2], (True, "base"))
