"""QuickMT adapter contract; native inference is a separate acceptance gate."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from videotranslator.translation.local.quickmt_engine import QuickMTEngine, MODEL_FILES


class QuickMTContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.engine = QuickMTEngine(self.root)

    def test_missing_model_never_loads_or_downloads(self):
        self.assertFalse(self.engine.available("en", "ru"))
        with patch.object(self.engine, "_load") as load:
            with self.assertRaises(RuntimeError):
                self.engine.translate("hello", "en", "ru")
            load.assert_not_called()

    def test_pair_is_explicit(self):
        self.assertFalse(self.engine.available("ru", "en"))
        with self.assertRaises(ValueError):
            self.engine.translate("hello", "de", "ru")

    def test_order_empty_lines_and_eos(self):
        for name in MODEL_FILES:
            (self.root / name).write_bytes(b"fixture")
        src, dst, runtime = Mock(), Mock(), Mock()
        src.encode.side_effect = lambda value, **kw: value.split()
        dst.decode.side_effect = lambda tokens: " ".join(tokens)
        runtime.translate_batch.side_effect = lambda rows, **kw: [
            Mock(hypotheses=[row[:-1]]) for row in rows
        ]
        with patch.object(self.engine, "_load", return_value=(runtime, src, dst)):
            self.assertEqual(self.engine.translate_many(["one two", "", "three\nfour"], "en", "ru"), ["one two", "", "three\nfour"])
        self.assertEqual(runtime.translate_batch.call_args.args[0], [["one", "two", "</s>"], ["three", "</s>"], ["four", "</s>"]])
        self.assertEqual(runtime.translate_batch.call_args.kwargs["max_input_length"], 0)

    def test_bad_cardinality_fails(self):
        for name in MODEL_FILES:
            (self.root / name).write_bytes(b"fixture")
        src, dst, runtime = Mock(), Mock(), Mock()
        src.encode.return_value = ["hello"]
        runtime.translate_batch.return_value = []
        with patch.object(self.engine, "_load", return_value=(runtime, src, dst)):
            with self.assertRaises(RuntimeError):
                self.engine.translate("hello", "en", "ru")


if __name__ == "__main__":
    unittest.main()
