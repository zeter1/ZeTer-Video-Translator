import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from videotranslator.translation import external_contract as c
from videotranslator.translation.external_store import ExternalStore, fingerprint

REAL = Path(__file__).with_name("Qwen_json_20261230_jvv2pp56p.json")
SCENE = [
    (0, 3200, "Open the Settings panel and select Audio."),
    (3400, 7800, "Do not enable noise reduction if you want to preserve the original music."),
    (8000, 12100, "Set the voice volume to 120 percent and the original audio to 35 percent."),
    (12300, 16900, "Whisper recognizes the speech, but Piper generates the new voice."),
    (17100, 20700, "The file is called demo_01.mp4; do not rename it."),
    (20900, 25100, "If the translated phrase is too long, Pause Sync adds a short pause instead of cutting the speech."),
    (25300, 28400, "For example, the original clip lasts 12.5 seconds."),
    (28600, 31900, "The next lesson explains how to export the final MP4."),
]


def scene(path):
    rows = tuple(c.Segment(f"s{i:04d}", *r) for i, r in enumerate(SCENE, 1))
    return c.Manifest("qwen-test-20261230-02", "r1", "en", "ru", fingerprint(path), rows,
                      (c.Batch("b01", tuple(s.id for s in rows[:-1]), ("s0008",)),
                       c.Batch("b02", ("s0008",))))


class QwenTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.video = Path(tmp.name) / "пример.mp4"
        self.video.write_bytes(b"synthetic")
        self.m = scene(self.video)
        self.store = ExternalStore(self.video.with_suffix(".db"))
        self.store.create(self.m, self.video)
        self.raw = REAL.read_bytes()
        self.assertEqual(len(self.raw), 1400)
        self.assertEqual(hashlib.sha256(self.raw).hexdigest(),
                         "06368d1b6c6360f175230f660c115e097037973e252cce967caf647f92e00f89")

    def test_prompts(self):
        for task in (c.export_task(self.m, "b01"), self.store.export_missing("b02", self.video)):
            self.assertIn("exactly one Markdown code block", task)
            self.assertNotIn("no Markdown or", task)

    def test_real_partial(self):
        result = c.parse_result(self.raw, self.m)
        self.assertTrue(result.complete)
        self.assertEqual(len(result.translations), 7)
        self.assertIn("12,5", result.translations[-1][1])
        payload = c.normalize_result(b" ```json\r\n" + self.raw + b"\r\n``` ")
        self.assertEqual(payload, self.raw)
        s = self.store.merge(payload, self.video, 0)
        self.assertEqual(ExternalStore(self.store.path).read(), s)
        self.assertEqual(s.missing_ids, ("s0008",))
        self.assertEqual(s.status, "PARTIAL")
        self.assertEqual(self.store.merge(self.raw, self.video, 1), s)
        with self.assertRaises(c.ContractError):
            self.store.confirm(self.video, 1)
        synthetic = dict(json.loads(payload), segments=[dict(id="s0008", translation="Пример")])
        with self.assertRaises(c.ContractError):
            self.store.merge(json.dumps(synthetic).encode(), self.video, 1)
        synthetic["batch_id"] = "b02"
        self.store.merge(json.dumps(synthetic).encode(), self.video, 1)
        self.assertTrue(self.store.confirm(self.video, 2).confirmed)

    def test_wrappers(self):
        block = b"```json\n" + self.raw + b"\n```"
        for x in (b"\xff", block + block, block[:-1], block + b"!", b"x" + block,
                  block.replace(b"json", b"text"), b" " * 2000001, b"", b'{"a":1,"a":2}'):
            with self.subTest(length=len(x)), self.assertRaises(c.ContractError):
                c.parse_result(c.normalize_result(x), self.m)
        with self.assertRaises(c.ContractError):
            c.parse_result(block, self.m)
        self.assertEqual(c.normalize_result("\ufeff" + self.raw.decode()), self.raw)
