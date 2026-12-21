"""Native media boundary tests; no live ASR/TTS or personal data."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_task_queue_pass12 as base
from videotranslator.media.final_video import publish_video_candidate
from videotranslator.media.probe import output_has_video_and_audio
from videotranslator.recovery.batch import create_batch_recovery_state, load_batch_recovery_state, save_batch_recovery_state
from videotranslator.ui import batch_worker as bw


@unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS")=="1","native opt-in")
class NativeCompletionTests(unittest.TestCase):
    def test_foreign_valid_mp4_then_publish_before_commit_resume(self):
        f,p=shutil.which("ffmpeg"),shutil.which("ffprobe")
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            source,foreign=root/"source.mp4",root/"source_TR.mp4"
            for path,color in ((source,"red"),(foreign,"blue")):
                subprocess.run([f,"-v","error","-nostdin","-y","-f","lavfi","-i",
                    f"color={color}:size=256x144:rate=25:duration=1","-f","lavfi","-i",
                    "sine=frequency=440:duration=1","-c:v","libx264","-threads","1",
                    "-c:a","aac","-shortest",str(path)],check=True,timeout=30)
                self.assertTrue(output_has_video_and_audio(p,str(path)))
            before=foreign.read_bytes()
            state=root/"batch.json"
            batch=create_batch_recovery_state([str(source)],str(root),{"model":"small"})
            batch["files"][0].update(status="processing",output_path=str(foreign))
            calls=[]
            captured=[]
            class Translator:
                def __init__(self,*args,**kwargs): pass
                def process(self,src,dst,*args,**kwargs):
                    calls.append(dst)
                    candidate=root/"candidate.mp4"
                    shutil.copyfile(src,candidate)
                    publish_video_candidate(str(candidate),dst,lambda q:output_has_video_and_audio(p,q))
                    captured.append(load_batch_recovery_state(state))
                    raise RuntimeError("interrupted after publish")
            def worker(data):
                h=base.BatchWorkerPass12Tests.Harness()
                with patch.object(bw,"VideoTranslator",Translator), \
                     patch.object(bw,"save_batch_recovery_state",side_effect=lambda s:save_batch_recovery_state(s,state)), \
                     patch.object(bw,"find_ffmpeg",return_value=f), patch.object(bw,"find_ffprobe",return_value=p):
                    h._worker(data,str(root),"voice","small",False,15,{"suffix":"_TR"},False,{})
            worker(batch)
            self.assertEqual(len(calls),1)
            self.assertNotEqual(calls[0],str(foreign))
            self.assertEqual(foreign.read_bytes(),before)
            self.assertTrue(output_has_video_and_audio(p,calls[0]))
            saved=captured[0]
            self.assertEqual(saved["files"][0]["status"],"processing")
            self.assertIn("completion_receipt",saved["files"][0])
            calls.clear()
            worker(saved)
            self.assertEqual(calls,[])
            self.assertEqual(saved["files"][0]["status"],"succeeded")
            self.assertEqual(foreign.read_bytes(),before)
