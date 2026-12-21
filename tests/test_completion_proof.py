import os
from pathlib import Path
import tempfile
import threading
import unittest

from videotranslator.core.cancel import CancelledError
from videotranslator.recovery.batch import input_file_signature
from videotranslator.recovery.completion import file_proof,make_receipt,matches_receipt
from videotranslator.recovery.stages import _identity


class CompletionProofTests(unittest.TestCase):
    def test_hash_cancellation_and_same_stat_source_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            src,out=Path(d)/"source.mp4",Path(d)/"output.mp4"
            src.write_bytes(b"first")
            out.write_bytes(b"output")
            info=input_file_signature(str(src))
            receipt=make_receipt("task",0,info,"settings",_identity(src),out,out,"encoded")
            entry={"input":info,"output_path":str(out),"completion_receipt":receipt}
            self.assertTrue(matches_receipt(entry,"task",0,"settings"))
            stat=src.stat()
            src.write_bytes(b"other")
            os.utime(src,ns=(stat.st_atime_ns,stat.st_mtime_ns))
            self.assertEqual(_identity(src),receipt["source_identity"])
            self.assertFalse(matches_receipt(entry,"task",0,"settings"))
            cancel=threading.Event()
            cancel.set()
            with self.assertRaises(CancelledError):
                file_proof(out,cancel)
            with self.assertRaises(CancelledError):
                make_receipt("task",0,info,"settings",_identity(src),out,out,"encoded",cancel)
