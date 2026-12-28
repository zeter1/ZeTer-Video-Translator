import struct
import subprocess
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from tools.qwen_fixture_runtime import copy_fixture_runtime, fixture_import_report, pe_import_names


def _pe(path, dependency):
    data = bytearray(1024)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 0x3c, 0x80)
    data[0x80:0x84] = b'PE\0\0'
    struct.pack_into('<H', data, 0x86, 1)
    struct.pack_into('<H', data, 0x94, 240)
    optional = 0x98
    struct.pack_into('<H', data, optional, 0x20b)
    struct.pack_into('<I', data, optional + 108, 16)
    struct.pack_into('<II', data, optional + 120, 0x1000, 40)
    struct.pack_into('<IIII', data, optional + 240 + 8, 512, 0x1000, 512, 512)
    struct.pack_into('<IIIII', data, 512, 0, 0, 0, 0x1040, 0)
    name = dependency.encode('ascii') + b'\0'
    data[576:576+len(name)] = name
    path.write_bytes(data)


class QwenFixtureRuntimeTests(unittest.TestCase):
    def test_stages_non_python_prefixed_dll_without_copying_other_root_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base, stage = root / 'host', root / 'stage'
            base.mkdir(); stage.mkdir()
            (base / 'DLLs').mkdir(); (base / 'Lib').mkdir()
            for name in ('python.exe', 'python312.dll', 'extra-dependency.dll', 'unrelated.txt'):
                (base / name).write_bytes(name.encode())
            copy_fixture_runtime(base, stage)
            self.assertEqual((stage / 'extra-dependency.dll').read_bytes(), b'extra-dependency.dll')
            self.assertFalse((stage / 'unrelated.txt').exists())

    def test_reports_named_static_dependency_and_ignores_api_set_aliases(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base, stage, system = (root / n for n in ('host', 'stage', 'system'))
            for p in (base, stage, system):
                p.mkdir()
            (stage / 'DLLs').mkdir()
            _pe(stage / 'python.exe', 'missing.dll')
            _pe(stage / 'DLLs' / 'module.pyd', 'api-ms-win-test.dll')
            self.assertEqual(pe_import_names(stage / 'python.exe'), ['missing.dll'])
            report = fixture_import_report(base, stage, system)
            self.assertEqual(report['static_unresolved_candidates'], {'python.exe': ['missing.dll']})
            (system / 'missing.dll').touch()
            self.assertEqual(fixture_import_report(base, stage, system)['static_unresolved_candidates'], {})

    def test_scoped_fixture_grant_rejects_broad_sids(self):
        from tools.qwen_fixture_runtime import fixture_read_execute_args
        root, system32 = Path('owned-temp'), Path('system32')
        sid = 'S-1-15-2-1-2-3-4-5-6-7'
        self.assertEqual(fixture_read_execute_args(root, sid, system32),
                         [str(system32 / 'icacls.exe'), str(root), '/grant:r', f'*{sid}:(OI)(CI)RX'])
        for broad in ('S-1-1-0', 'S-1-15-2-1', 'S-1-15-2-2', 'S-1-5-32-544', sid + '/T'):
            with self.assertRaises(ValueError):
                fixture_read_execute_args(root, broad, system32)

    def test_grant_failure_never_stages_or_yields_runtime(self):
        from tools.qwen_fixture_runtime import staged_fixture_runtime
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch('tools.qwen_fixture_runtime._require_hosted_windows'), \
                 patch.dict('os.environ', {'LOCALAPPDATA': tmp}), \
                 patch('tools.qwen_fixture_runtime._grant_fixture_read_execute',
                       side_effect=subprocess.CalledProcessError(1, 'icacls')) as grant, \
                 patch('tools.qwen_fixture_runtime.copy_fixture_runtime') as copy:
                with self.assertRaises(subprocess.CalledProcessError):
                    with staged_fixture_runtime(root / 'host', 1):
                        self.fail('unexpected runtime after failed grant')
                grant.assert_called_once()
                copy.assert_not_called()
                self.assertEqual(list(root.iterdir()), [])

    def test_runtime_is_scoped_outside_profile_and_cleaned(self):
        from tools.qwen_fixture_runtime import staged_fixture_runtime
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / 'host'; base.mkdir()
            (base / 'DLLs').mkdir(); (base / 'Lib').mkdir()
            (base / 'python.exe').write_bytes(b'fixture')
            with patch('tools.qwen_fixture_runtime._require_hosted_windows'), \
                 patch.dict('os.environ', {'LOCALAPPDATA': tmp}), \
                 patch('tools.qwen_fixture_runtime._grant_fixture_read_execute') as grant:
                with staged_fixture_runtime(base, 42) as runtime:
                    self.assertEqual(runtime.parent.parent, root)
                    self.assertEqual((runtime / 'python.exe').read_bytes(), b'fixture')
                    grant.assert_called_once_with(runtime.parent, 42)
                self.assertFalse(runtime.parent.exists())
                self.assertTrue(base.exists())
