"""Only an exact, stable source can replace a missing file during retry."""
from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import unittest

from videotranslator.recovery.batch import input_file_signature
from videotranslator.recovery.completion import file_proof


class SourceRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.old = Path(temp.name) / "old.mp4"
        self.new = Path(temp.name) / "новый файл.mp4"
        self.old.write_bytes(b"original")
        self.entry = dict(input=input_file_signature(self.old), source_proof=file_proof(self.old),
                          status="missing", output_path="old-result.mp4")
        self.old.rename(self.new)

    def verify(self):
        from videotranslator.recovery.batch import verify_retry_source
        return verify_retry_source(self.entry, self.new, threading.Event())

    def test_equal_copy_explicit_only(self):
        before = deepcopy(self.entry)
        signature, proof, identity = self.verify()
        self.assertEqual(signature["path"], str(self.new))
        self.assertEqual(proof, self.entry["source_proof"])
        self.assertEqual(identity[1], self.new.stat().st_size)
        self.assertEqual(self.entry, before)

    def test_wrong_same_size_and_old_without_proof_refused(self):
        self.new.write_bytes(b"modified")
        with self.assertRaises(ValueError):
            self.verify()
        self.entry.pop("source_proof")
        self.new.write_bytes(b"original")
        with self.assertRaises(ValueError):
            self.verify()

    def test_replaced_same_path_same_timestamp_refused(self):
        import os
        self.new.write_bytes(b"modified")
        self.new.rename(self.old)
        self.new = self.old
        stamp = self.entry["input"]["modified_ns"]
        os.utime(self.new, ns=(stamp, stamp))
        with self.assertRaises(ValueError):
            self.verify()
