import hashlib
import os
import runpy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.qwen_notice_delta import extract, notice_entries


class QwenNoticeDeltaTests(unittest.TestCase):
    def test_scanner_includes_licence_and_license_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fixture.whl'
            with zipfile.ZipFile(path, 'w') as wheel:
                wheel.writestr('x.dist-info/licenses/LICENCE', b'notice')
                wheel.writestr('x.dist-info/licenses/terms.txt', b'terms')
                wheel.writestr('x/unrelated.txt', b'not a notice')
            with patch.dict(os.environ, {'RUNNER_TEMP': tmp}):
                wheel_notice_entries = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                                                        'tools/smoke_commercial_qwen.py'))['wheel_notice_entries']
            with zipfile.ZipFile(path) as wheel:
                expected = ['x.dist-info/licenses/LICENCE', 'x.dist-info/licenses/terms.txt']
                self.assertEqual(wheel_notice_entries(wheel), expected)
                self.assertEqual([x.filename for x in notice_entries(wheel)], expected)

    def test_preserves_full_large_notice_and_fails_closed_on_wrong_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path, output = root / 'fixture.whl', root / 'evidence'
            output.mkdir()
            raw = b'line\r\n' * 63783
            member = 'torch.dist-info/LICENSE'
            with zipfile.ZipFile(path, 'w') as wheel:
                wheel.writestr(member, raw)
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            pin = ('torch', 'test', path.name, path.stat().st_size, sha)
            required = (member, len(raw), hashlib.sha256(raw).hexdigest())
            row = extract(path, pin, output, required)
            self.assertEqual(row['crc'], 'pass')
            self.assertEqual((output / row['notices'][0]['artifact']).read_bytes(), raw)
            with self.assertRaisesRegex(ValueError, 'wheel identity mismatch'):
                extract(path, (*pin[:-1], '0' * 64), output, required)
            other = root / 'other'
            other.mkdir()
            with self.assertRaisesRegex(ValueError, 'notice identity changed'):
                extract(path, pin, other, (member, len(raw), '0' * 64))


class QwenFixtureLoaderDeltaTests(unittest.TestCase):
    def test_comparison_requires_identical_copies_and_source(self):
        from tools.probe_qwen_fixture_loader import compare_runtime
        with tempfile.TemporaryDirectory() as tmp:
            base, stage, neutral = (Path(tmp) / n for n in ('base', 'stage', 'neutral'))
            for path in (base, stage, neutral):
                path.mkdir()
                (path / 'python.exe').write_bytes(b'exact fixture')
            self.assertEqual(compare_runtime(base, stage, neutral)['verified_files'], 1)
            (neutral / 'python.exe').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'runtime bytes differ'):
                compare_runtime(base, stage, neutral)
            (neutral / 'python.exe').write_bytes(b'exact fixture')
            (base / 'python.exe').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'Host runtime member differs'):
                compare_runtime(base, stage, neutral)

    def test_launch_errors_are_distinguished_from_exit_codes(self):
        from tools.probe_qwen_fixture_loader import launch
        with patch('tools.probe_qwen_fixture_loader.subprocess.run', side_effect=OSError(2, 'missing')):
            result = launch(Path('runtime'), Path('cwd'), {}, 'print(1)')
            self.assertEqual(result['errno'], 2)
            self.assertNotIn('exit', result)
