import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from videotranslator.speech import local_asr
from videotranslator.core.cancel import CancelledError


class TinyProgressTests(unittest.TestCase):
    def test_progress_reader_checks_bounds_and_partial_lines(self):
        import io
        stream = io.BytesIO(b"TINYASR_PROGRESS 16000 48000\n"
                            b"junk\nTINYASR_PROGRESS 100 48000\n"
                            b"TINYASR_PROGRESS 50000 48000\n"
                            b"TINYASR_PROGRESS 32000 99999\n"
                            b"TINYASR_PROGRESS 32000 48000")
        reader = local_asr.ProgressReader(stream, 48000)
        self.assertEqual(reader.poll(), 16000)
        end = stream.tell()
        stream.seek(0, 2)
        stream.write(b"\n")
        stream.seek(end)
        self.assertEqual(reader.poll(), 32000)
        self.assertIsNone(reader.poll())

    def test_worker_progress_and_result_separate(self):
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d)/"fixture.wav"
            with wave.open(str(audio), "wb") as w:
                w.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                w.writeframes(bytes(96000))
            result = dict(lang="en", prob=.9, groups=[[dict(start=0,end=1,text="Hello")]])
            script = ("import sys,time; "
                      "print('TINYASR_PROGRESS 16000 48000',file=sys.stderr,flush=True); "
                      "time.sleep(.35); "
                      "print('TINYASR_PROGRESS 48000 48000',file=sys.stderr,flush=True); "
                      "print(" + repr(json.dumps(result)) + ")")
            real_popen = subprocess.Popen
            def launch(_cmd, **kwargs):
                return real_popen([sys.executable, "-c", script], **kwargs)
            updates = []
            with patch.object(local_asr.node_runtime,"executable",return_value=sys.executable), patch.object(
                    local_asr.subprocess,"Popen",side_effect=launch):
                answer, features = local_asr.recognize(audio, threading.Event(),
                    progress=lambda *args: updates.append(args))
            self.assertEqual(answer["text"], "Hello")
            self.assertEqual(features["engine"], "tinyasr")
            self.assertEqual([x[:2] for x in updates], [(16000,48000),(48000,48000)])
            self.assertTrue(all(x[2]>=0 for x in updates))

    def test_language_failure_reports_confidence(self):
        with self.assertRaisesRegex(ValueError, "unknown.*0.100"):
            local_asr.convert({"lang": "unknown", "prob": .1, "groups": []}, 3600)

    def test_language_samples_do_not_shift_word_timestamps(self):
        result, features = local_asr.convert({
            "lang": "en", "prob": .9, "samples": [{"offset_sec": 300, "lang": "en", "prob": .9}],
            "groups": [[{"start": 310, "end": 311, "text": "Hello"}]],
        }, 7200)
        self.assertEqual(result["segments"][0]["start"], 310)
        self.assertEqual(features["language_samples"][0]["offset_sec"], 300)

    def test_cancel_stops_worker(self):
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d)/"fixture.wav"
            with wave.open(str(audio), "wb") as w:
                w.setparams((1,2,16000,0,"NONE","not compressed"))
                w.writeframes(bytes(96000))
            real_popen = subprocess.Popen
            processes = []
            stop = threading.Event()
            def launch(_cmd, **kwargs):
                p = real_popen([sys.executable,"-c",
                    "import sys,time; print('TINYASR_PROGRESS 16000 48000',file=sys.stderr,flush=True); time.sleep(20)"], **kwargs)
                processes.append(p)
                return p
            with patch.object(local_asr.node_runtime,"executable",return_value=sys.executable), patch.object(
                    local_asr.subprocess,"Popen",side_effect=launch):
                with self.assertRaises(CancelledError):
                    local_asr.recognize(audio, stop, progress=lambda *_: stop.set())
            self.assertIsNotNone(processes[0].poll())

    def test_display_progress_is_bounded_and_truthful(self):
        from videotranslator.speech.local_asr import progress_status
        p, message = progress_status(16000*60,16000*120,15)
        self.assertEqual(p,20)
        self.assertIn("50%",message)
        self.assertIn("01:00 / 02:00",message)
        self.assertIn("4.0",message)
        self.assertIn("00:15",message)
        p, message = progress_status(48000,48000,1)
        self.assertEqual(p,27)
        self.assertIn("завершение",message)
