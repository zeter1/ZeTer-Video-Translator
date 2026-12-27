"""R2: bounded windows must never change checkpoint records or cross known boundaries."""
import copy
import unittest

from videotranslator.translation.batching import split_translation_batches, build_translation_batch, parse_translation_batch
from videotranslator.config import TRANSLATION_BATCH_MAX_SEGMENTS, TRANSLATION_BATCH_MAX_CHARS


def row(i, start, end, source="a phrase"):
    return i, dict(start=start, end=end, source=source, translated="")


def ids(batches):
    return [[i for i, _ in batch] for batch in batches]


class ContextWindowTests(unittest.TestCase):
    def test_adjacent_fragments_and_no_mutation(self):
        records = [row(1, 0, 3, "If you want"), row(2, 3.2, 6, "to understand it"), row(3, 6.1, 8, "look here.")]
        snapshot = copy.deepcopy(records)
        windows = split_translation_batches(records, context_segments=[{}, {}, {}])
        self.assertEqual(ids(windows), [[1, 2, 3]])
        self.assertEqual(records, snapshot)
        self.assertIs(windows[0][0][1], records[0][1])

    def test_boundaries_and_checkpoint_hole(self):
        records = [row(1, 0, 2), row(2, 2.1, 4), row(4, 4.1, 6), row(5, 9, 10), row(6, 10.1, 11)]
        meta = [{"_language": "en", "speaker": "a"}, {"_language": "en", "speaker": "b"}, {},
                {"_language": "en", "speaker": "b"}, {"_language": "en", "speaker": "b"},
                {"_language": "de", "speaker": "b"}]
        self.assertEqual(ids(split_translation_batches(records, context_segments=meta)), [[1], [2], [4], [5], [6]])

    def test_music_and_manual_are_isolated(self):
        records = [row(1, 0, 2), row(2, 2, 3, "[Music]"), row(3, 3, 4), row(4, 4, 5), row(5, 5, 6)]
        records[3][1]["manual"] = True
        self.assertEqual(ids(split_translation_batches(records, context_segments=[{}]*5)), [[1], [2], [3], [4], [5]])

    def test_duration_bound_and_legacy_default(self):
        records = [row(1, 0, 12), row(2, 12, 24), row(3, 24, 36)]
        self.assertEqual(ids(split_translation_batches(records, context_segments=[{}]*3)), [[1, 2], [3]])
        self.assertEqual(ids(split_translation_batches(records)), [[1, 2, 3]])

    def test_bad_timing_and_size_bounds(self):
        records = [row(1, 0, 2), row(2, float("nan"), 4), row(3, 4, 6)]
        self.assertEqual(ids(split_translation_batches(records, context_segments=[{}]*3)), [[1], [2], [3]])
        many = [row(i+1, i, i+1, "x"*500) for i in range(50)]
        windows = split_translation_batches(many, context_segments=[{}]*50)
        self.assertEqual([i for w in windows for i, _ in w], list(range(1, 51)))
        for window in windows:
            self.assertLessEqual(len(window), TRANSLATION_BATCH_MAX_SEGMENTS)
            if len(window)>1:
                self.assertLessEqual(sum(len(r["source"])+100 for _, r in window), TRANSLATION_BATCH_MAX_CHARS)

    def test_strict_marker_projection_never_guesses(self):
        payload, markers = build_translation_batch([(1, "first"), (2, "second")])
        self.assertEqual(parse_translation_batch(payload, markers), {1: "first", 2: "second"})
        with self.assertRaises(ValueError):
            parse_translation_batch(payload.replace(markers[1][1], ""), markers)
        with self.assertRaises(ValueError):
            parse_translation_batch(payload + "\nextra", markers)
        with self.assertRaises(ValueError):
            parse_translation_batch(payload.replace("second", ""), markers)


if __name__ == "__main__":
    unittest.main()
