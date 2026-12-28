"""Windows job containment tests; never use real user data or models."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from videotranslator.tts.local_contract import LocalTTSError
from videotranslator.tts.local_worker import run_external_staged_worker


class QwenJobContainmentTests(unittest.TestCase):
    def test_native_launch_failure_never_falls_back_to_uncontained_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'speech.wav'
            out.write_bytes(b'old')
            with patch('videotranslator.tts.windows_job.start_job_process', side_effect=OSError('no job')), \
                    patch('videotranslator.tts.local_worker.subprocess.Popen') as uncontained:
                with self.assertRaises(LocalTTSError) as exc:
                    run_external_staged_worker([sys.executable, '-I', '-c', 'pass'], b'{}', out,
                                               timeout=5, contain_tree=True)
                self.assertEqual(exc.exception.code, 'WORKER_FAILED')
                uncontained.assert_not_called()
            self.assertEqual(out.read_bytes(), b'old')

    def test_tree_stop_failure_never_publishes_staged_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'speech.wav'
            out.write_bytes(b'old')
            child = Mock(returncode=0)
            child.poll.return_value = 0
            child.finish.side_effect = OSError('job still active')
            with patch('videotranslator.tts.windows_job.start_job_process', return_value=child):
                with self.assertRaises(LocalTTSError) as exc:
                    run_external_staged_worker([sys.executable, '-I', '-c', 'pass'], b'{}', out,
                                               timeout=5, contain_tree=True)
            self.assertEqual(exc.exception.code, 'WORKER_STOP_FAILED')
            self.assertEqual(out.read_bytes(), b'old')
            self.assertEqual(list(Path(tmp).iterdir()), [out])

    @unittest.skipUnless(os.name == 'nt', 'requires real Windows Job Object')
    def test_cancel_stops_child_and_grandchild_before_cleanup(self):
        import _winapi
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / 'speech.wav'
            out.write_bytes(b'old')
            marker = root / 'pids.json'
            inner = ('import os,sys,subprocess,time,json,pathlib; '
                     'p=subprocess.Popen([sys.executable,"-I","-c","import time; time.sleep(60)"]); '
                     'pathlib.Path(sys.argv[1]).write_text(json.dumps([os.getpid(),p.pid])); time.sleep(60)')
            script = ('import subprocess,sys,time; '
                      f'subprocess.Popen([sys.executable,"-I","-c",{inner!r},sys.argv[1]]); time.sleep(60)')
            handles = []
            def cancel():
                if not marker.exists():
                    return False
                try:
                    pids = json.loads(marker.read_text())
                except (OSError, ValueError):
                    return False
                for pid in pids:
                    h = _winapi.OpenProcess(0x00100000, False, pid)
                    handles.append(h)
                    self.assertEqual(_winapi.WaitForSingleObject(h, 0), 258)
                return True
            try:
                with self.assertRaises(LocalTTSError) as exc:
                    run_external_staged_worker([sys.executable, '-I', '-c', script, str(marker)], b'{}', out,
                                               timeout=30, cancelled=cancel, contain_tree=True)
                self.assertEqual(exc.exception.code, 'CANCELLED')
                self.assertEqual(len(handles), 2)
                for h in handles:
                    self.assertEqual(_winapi.WaitForSingleObject(h, 0), 0)
                self.assertEqual(out.read_bytes(), b'old')
                self.assertEqual(set(root.iterdir()), {out, marker})
            finally:
                for h in handles:
                    _winapi.CloseHandle(h)

    @unittest.skipUnless(os.name == 'nt', 'requires real Windows Job Object')
    def test_native_job_allows_valid_pcm(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'speech.wav'
            script = ('import sys,wave,subprocess; assert sys.stdin.buffer.read()==b"{}"; '
                      + 'exec(' + repr('try:\n subprocess.Popen([sys.executable, "-I", "-c", "pass"], creationflags=0x01000000)\nexcept OSError as e:\n assert e.winerror == 5\nelse:\n raise AssertionError("job breakaway allowed")') + '); '
                      + 'w=wave.open("speech.wav","wb"); w.setparams((1,2,24000,0,"NONE","not compressed")); '
                      'w.writeframes(b"\\x01\\x00"*240); w.close()')
            run_external_staged_worker([sys.executable, '-I', '-c', script], b'{}', out,
                                       timeout=15, contain_tree=True)
            self.assertGreater(out.stat().st_size, 44)
            self.assertEqual(list(Path(tmp).iterdir()), [out])
