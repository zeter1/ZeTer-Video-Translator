import copy
import unittest
from videotranslator.translation import batching


def raw(start, end, text, speaker='a'):
    return dict(start=start, end=end, text=text, speaker=speaker)


def rows(segments):
    return [(i, dict(start=s['start'], end=s['end'], source=s['text'], translated=''))
            for i, s in enumerate(segments, 1)]


class RawContextTests(unittest.TestCase):
    def test_merged_and_duplicate_rows_are_isolated(self):
        source = [raw(0, 1, 'one'), raw(1, 2, 'two', 'b'), raw(2, 3, 'three'), raw(3, 4, 'four')]
        final = [raw(0, 2, 'one two'), *source[2:]]
        before = copy.deepcopy((source, final))
        metadata = batching.context_window_metadata(final, source)
        self.assertIsNone(metadata[0])
        self.assertEqual([[i for i, _ in b] for b in batching.split_translation_batches(rows(final), context_segments=metadata)], [[1], [2, 3]])
        self.assertEqual((source, final), before)
        self.assertIsNone(batching.context_window_metadata([source[2]], source + [source[2]])[0])

    def test_raw_gap_and_speaker_boundary(self):
        source = [raw(0, 1, 'one'), raw(1, 1.1, '[Music]'), raw(1.1, 2, 'two'), raw(2, 3, 'three', 'b')]
        final = [source[0], source[2], dict(source[3], speaker='a')]
        metadata = batching.context_window_metadata(final, source)
        self.assertEqual([[i for i, _ in b] for b in batching.split_translation_batches(rows(final), context_segments=metadata)], [[1], [2], [3]])

    def test_missing_raw_data_is_conservative(self):
        final = [raw(0, 1, 'one'), raw(1, 2, 'two')]
        self.assertEqual(batching.context_window_metadata(final, []), [None, None])
        self.assertEqual([[i for i, _ in b] for b in batching.split_translation_batches(rows(final), context_segments=[None, None])], [[1], [2]])
