import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from tools.local_mt_baselines import safe_archive, verify_hf_entry


class BaselineContracts(unittest.TestCase):
    def test_pinned_lfs(self):
        actual = dict(size=3, sha256="abc", git_blob="def")
        verify_hf_entry(dict(size=3, lfs=dict(oid="abc")), actual)
        with self.assertRaises(RuntimeError):
            verify_hf_entry(dict(size=3, lfs=dict(oid="wrong")), actual)

    def test_pinned_git_blob(self):
        actual = dict(size=3, sha256="abc", git_blob="def")
        verify_hf_entry(dict(size=3, oid="def"), actual)
        with self.assertRaises(RuntimeError):
            verify_hf_entry(dict(size=4, oid="def"), actual)

    def test_archive_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "model.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("../outside", "bad")
            with self.assertRaises(RuntimeError):
                safe_archive(archive, root / "packages")


if __name__ == "__main__":
    unittest.main()
