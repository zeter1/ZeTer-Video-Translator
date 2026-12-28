import hashlib
from pathlib import Path
import tempfile
import unittest
import zipfile

from videotranslator.models.runtime_archive import (
    RuntimeArchivePin, _install_verified_archive, approved_runtime, runtime_tree_digest)


class RuntimeArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.original = self.root / 'original'
        self.original.mkdir()
        (self.original / 'python.exe').write_bytes(b'fixture interpreter')
        (self.original / 'Lib').mkdir()
        (self.original / 'Lib/license.txt').write_bytes(b'fixture license')
        self.archive = self.root / 'runtime.zip'
        with zipfile.ZipFile(self.archive, 'w') as z:
            for p in self.original.rglob('*'):
                if p.is_file():
                    z.write(p, p.relative_to(self.original).as_posix())
        self.target = self.root / 'installed runtime'
        self.pin = self.make_pin()

    def make_pin(self):
        return RuntimeArchivePin(hashlib.sha256(self.archive.read_bytes()).hexdigest(),
                                 runtime_tree_digest(self.original))

    def install(self, self_test=lambda p: None, **kwargs):
        return _install_verified_archive(self.archive, self.target, self.pin, self_test, **kwargs)

    def test_install_reuse_and_corruption(self):
        self.assertEqual(self.install(lambda p: self.assertTrue((p / 'python.exe').is_file())), self.target)
        self.assertEqual(runtime_tree_digest(self.target), self.pin.tree_sha256)
        self.assertEqual(self.install(), self.target)
        (self.target / 'python.exe').write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual((self.target / 'python.exe').read_bytes(), b'corrupt')

    def test_explicit_repair_stages_and_verifies_before_replacing_corruption(self):
        self.install()
        broken = self.target / 'python.exe'
        broken.write_bytes(b'corrupt')
        def probe(stage):
            self.assertEqual(broken.read_bytes(), b'corrupt')
            self.assertEqual(runtime_tree_digest(stage), self.pin.tree_sha256)
        self.install(probe, repair=True)
        self.assertEqual(runtime_tree_digest(self.target), self.pin.tree_sha256)
        self.assertFalse(list(self.root.glob('.runtime-repair-*')))

    def test_failed_or_cancelled_repair_preserves_existing_directory(self):
        self.install()
        broken = self.target / 'python.exe'
        broken.write_bytes(b'corrupt')
        def fail(stage):
            raise ValueError('failed self-test')
        with self.assertRaises(ValueError):
            self.install(fail, repair=True)
        self.assertEqual(broken.read_bytes(), b'corrupt')
        stop = False
        def cancel(stage):
            nonlocal stop
            stop = True
        with self.assertRaises(InterruptedError):
            self.install(cancel, repair=True, cancelled=lambda: stop)
        self.assertEqual(broken.read_bytes(), b'corrupt')
        self.archive.write_bytes(b'wrong archive')
        with self.assertRaises(ValueError):
            self.install(repair=True)
        self.assertEqual(broken.read_bytes(), b'corrupt')

    def test_repair_rollback_on_publish_failure(self):
        from unittest.mock import patch
        self.install()
        broken = self.target / 'python.exe'
        broken.write_bytes(b'corrupt')
        original = Path.rename
        def rename(path, destination):
            if path.name == 'runtime' and path.parent.name.startswith('.runtime-install-'):
                raise OSError('fixture publication failure')
            return original(path, destination)
        with patch.object(Path, 'rename', rename):
            with self.assertRaises(OSError):
                self.install(repair=True)
        self.assertEqual(broken.read_bytes(), b'corrupt')
        self.assertFalse(list(self.root.glob('.runtime-repair-*')))

    def test_interrupted_rollback_keeps_backup_and_allows_fresh_verified_install(self):
        from unittest.mock import patch
        self.install()
        (self.target / 'python.exe').write_bytes(b'corrupt')
        original = Path.rename
        def rename(path, destination):
            if path.name in ('runtime', 'previous'):
                raise OSError('fixture rename failure')
            return original(path, destination)
        with patch.object(Path, 'rename', rename):
            with self.assertRaises(OSError):
                self.install(repair=True)
        self.assertFalse(self.target.exists())
        backups = list(self.root.glob('.runtime-repair-*/previous/python.exe'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b'corrupt')
        self.install(repair=True)
        self.assertEqual(runtime_tree_digest(self.target), self.pin.tree_sha256)
        self.assertEqual(backups[0].read_bytes(), b'corrupt')

    def test_repair_refuses_unsafe_existing_tree(self):
        self.install()
        import shutil
        shutil.rmtree(self.target)
        self.target.write_bytes(b'not a directory')
        with self.assertRaises(ValueError):
            self.install(repair=True)
        self.assertTrue(self.target.exists())

    def test_selftest_failure_or_mutation_never_publishes(self):
        def fail(stage):
            raise RuntimeError('fixture failure')
        with self.assertRaises(RuntimeError):
            self.install(fail)
        with self.assertRaises(ValueError):
            self.install(lambda p: (p / 'extra').write_bytes(b'unexpected'))
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.root.glob('.runtime-install-*')))

    def test_cancel_and_wrong_archive_digest(self):
        with self.assertRaises(InterruptedError):
            self.install(cancelled=lambda: True)
        self.archive.write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse(self.target.exists())

    def test_unsafe_archive_members(self):
        for name in ('../escape', 'C:/escape', 'NUL.txt', 'Lib/LICENSE.TXT', 'Lib/trailing. '):
            with self.subTest(name=name):
                with zipfile.ZipFile(self.archive, 'a') as z:
                    z.writestr(name, 'bad')
                self.pin = self.make_pin()
                with self.assertRaises(ValueError):
                    self.install()
                self.assertFalse(self.target.exists())

    def test_no_production_pin(self):
        with self.assertRaises(ValueError):
            approved_runtime('xtts', self.root)
