"""Read-only pilot compatibility with the actual production v1 writer."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest

from videotranslator.recovery.translation import (
    load_translation_checkpoint, save_translation_checkpoint, translation_segment_key)
from tools.local_mt_legacy_checkpoint import read_legacy_checkpoint


class LegacyCompatibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.input = self.root / 'sample.mp4'
        self.input.write_bytes(b'synthetic-not-media')
        self.path = self.root / 'legacy.json'
        self.rows = [
            dict(start=0.0, end=1.5, source='source X', translated='manual X',
                 manual=True, skip_tts=True),
            dict(start=1.5, end=2.0, source='next', translated='draft'),
            dict(start=2.0, end=3.0, source='pending', translated=''),
        ]
        save_translation_checkpoint(self.path, str(self.input), 'en', 'ru', self.rows)

    def read(self, **changes):
        args = dict(input_path=str(self.input), source_lang='en', target_code='ru')
        return read_legacy_checkpoint(self.path, **(args | changes))

    def modify(self, fn):
        data = json.loads(self.path.read_text(encoding='utf-8-sig'))
        fn(data)
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def test_production_writer_legacy_roundtrip_is_readonly_and_idempotent(self):
        before = self.path.read_bytes()
        first = self.read()
        self.assertEqual(self.read(), first)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(first.schema_version, 1)
        self.assertEqual(first.checkpoint_sha256, sha256(before).hexdigest())
        self.assertEqual(len(first.segments), 3)
        row = first.segments[0]
        self.assertEqual((row.start, row.end, row.source, row.translated, row.manual, row.skip_tts),
                         (0.0, 1.5, 'source X', 'manual X', True, True))
        self.assertIsNone(row.provenance)
        self.assertIsNone(first.segments[1].provenance)
        self.assertEqual(first.segments[2].translated, '')
        self.assertEqual(load_translation_checkpoint(self.path)[row.key], row.translated)
        self.assertFalse(list(self.root.glob('*.tmp')))

    def test_rounded_key_collision_does_not_match_exact_source_timing(self):
        snapshot = self.read()
        row = snapshot.segments[0]
        self.assertEqual(translation_segment_key(0.0001, row.end, row.source), row.key)
        self.assertEqual(snapshot.match(0, row.end, row.source), row)
        self.assertIsNone(snapshot.match(0.0001, row.end, row.source))
        self.assertIsNone(snapshot.match(0, row.end, row.source + ' '))
        self.assertIsNone(snapshot.match(0, row.end, 'different'))

    def test_changed_scope_and_source_file_fail_closed_without_rewriting(self):
        before = self.path.read_bytes()
        for change in (dict(source_lang='de'), dict(target_code='fr'),
                       dict(input_path=str(self.root / 'absent.mp4'))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read(**change)
        self.input.write_bytes(b'changed-size')
        with self.assertRaises(ValueError):
            self.read()
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_scope_or_invalid_schema_is_not_treated_as_empty(self):
        for mutation in (lambda d: d['input'].pop('modified_ns'),
                         lambda d: d.update(schema_version=True),
                         lambda d: d.update(schema_version=2),
                         lambda d: d.pop('segments')):
            with self.subTest(mutation=mutation):
                save_translation_checkpoint(self.path, str(self.input), 'en', 'ru', self.rows)
                self.modify(mutation)
                before = self.path.read_bytes()
                with self.assertRaises(ValueError):
                    self.read()
                self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_rows_flags_nonfinite_and_duplicate_keys_rejected(self):
        for mutation in (lambda d: d['segments'][0].update(key='wrong'),
                         lambda d: d['segments'][0].update(manual='true'),
                         lambda d: d['segments'][0].update(start=float('nan')),
                         lambda d: d['segments'][0].update(end=-1),
                         lambda d: d['segments'].append(dict(d['segments'][0])),
                         lambda d: d['segments'][0].update(translated=123),
                         lambda d: d['segments'][0].update(source=' source X')):
            with self.subTest(mutation=mutation):
                save_translation_checkpoint(self.path, str(self.input), 'en', 'ru', self.rows)
                self.modify(mutation)
                before = self.path.read_bytes()
                with self.assertRaises(ValueError):
                    self.read()
                self.assertEqual(self.path.read_bytes(), before)

    def test_malformed_and_duplicate_json_fields_fail_closed(self):
        self.path.write_bytes(b'{"schema_version":1,"schema_version":1}')
        with self.assertRaises(ValueError):
            self.read()
        self.path.write_bytes(b'{"schema_version":')
        with self.assertRaises(ValueError):
            self.read()

    def test_missing_checkpoint_is_distinct_from_corrupt_checkpoint(self):
        self.path.unlink()
        self.assertIsNone(self.read())
        self.assertFalse(self.path.exists())

    def test_unicode_and_limits_preserve_original_checkpoint(self):
        from unittest.mock import patch
        self.rows[0].update(source='\u0422\u0435\u043a\u0441\u0442 X',
                            translated='\u041f\u0435\u0440\u0435\u0432\u043e\u0434 X')
        save_translation_checkpoint(self.path, str(self.input), 'en', 'ru', self.rows)
        original = self.path.read_bytes()
        row = self.read().segments[0]
        self.assertEqual((row.source, row.translated), (self.rows[0]['source'], self.rows[0]['translated']))
        self.assertTrue(row.manual and row.skip_tts)
        for limit in ('_MAX_BYTES', '_MAX_SEGMENTS'):
            with patch('tools.local_mt_legacy_checkpoint.' + limit, 1):
                with self.assertRaises(ValueError):
                    self.read()
        self.assertEqual(self.path.read_bytes(), original)
