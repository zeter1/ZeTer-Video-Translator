"""Fresh-process actual assembler recovery. All media and paths are synthetic."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def write_json(path, value):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
        file.flush()
        os.fsync(file.fileno())


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def worker(root, mode, name):
    from videotranslator.media import final_video as final
    from videotranslator.recovery import fragments
    from videotranslator.core.cancel import CancelledError
    f,p=shutil.which("ffmpeg"),shutil.which("ffprobe")
    events=[]
    children=[]
    cancel=threading.Event()
    real_popen=subprocess.Popen

    class ObservedPopen(real_popen):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            children.append(self)

    def record(label):
        child_rows=[dict(pid=x.pid,returncode=x.poll(),command=[str(y) for y in x.args]) for x in children]
        assert all(x["returncode"] is not None for x in child_rows), child_rows
        write_json(root/(name+".json"), dict(label=label,pid=os.getpid(),events=events,children=child_rows))

    real_write=fragments.atomic_write_json
    def before_receipt(path,data):
        if mode=="before_receipt" and data["payload"]["index"]==1:
            assert path.with_suffix(".mp4").is_file() and not path.exists()
            record("before_receipt")
            os._exit(74)
        return real_write(path,data)

    def diagnostic(event,**details):
        events.append([event,details])
        if mode=="after_receipt" and event=="fragment_encoded" and details["index"]==1:
            record("after_receipt")
            os._exit(73)
        if mode=="cancel" and event=="fragment_reused":
            cancel.set()

    real_publish=final.publish_video_candidate
    def before_publish(source,destination,validate):
        if mode=="kill":
            assert not Path(destination).exists()
            record("before_publish")
            # Parent verifies PID and child exit records then terminates this Popen.
            while True:
                time.sleep(.1)
        return real_publish(source,destination,validate)

    args=["-c:v","libx264","-preset","veryfast","-crf","20","-pix_fmt","yuv420p","-threads","1"]
    if mode=="encoder":
        args[args.index("20")]="23"
    if mode=="nvenc":
        args=["-c:v","h264_nvenc","-preset","p5","-cq","21","-b:v","0","-pix_fmt","yuv420p"]
    with patch.object(subprocess,"Popen",ObservedPopen), \
         patch.object(fragments,"atomic_write_json",side_effect=before_receipt), \
         patch.object(final,"publish_video_candidate",side_effect=before_publish), \
         patch.object(final,"HEAVY_PAUSE_SYNC_COUNT",1), \
         patch.object(final,"final_video_encoder_attempts",return_value=[("fixture",args)]), \
         patch.object(final,"ffmpeg_has_filter",return_value=False), \
         patch("videotranslator.media.fragment_assembly.FRAGMENT_SECONDS",1), \
         patch("videotranslator.media.fragment_assembly.get_translation_checkpoints_dir",return_value=root/"checkpoints"):
        try:
            result=final.assemble_final_video(f,p,str(root/"source.mp4"),str(root/"master.wav"),
                str(root/(name+".mp4")),str(root),2.4,True,35 if mode=="settings" else 20,
                pause_plan=[dict(at=.4,duration=.2),dict(at=1.6,duration=.2)],final_dur=2.8,
                audio_stream_index=1,cancel_event=cancel,diagnostic=diagnostic)
            assert Path(result).is_file()
            record("complete")
        except CancelledError:
            assert mode=="cancel"
            record("cancelled")
        except final.FinalVideoSaveError as exc:
            assert mode=="collision"
            assert final.output_has_video_and_audio(p,exc.candidate_path)
            record("collision")


@unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS")=="1","native opt-in")
class NativeAssemblerRestartTests(unittest.TestCase):
    def ff(self,*args):
        f=shutil.which("ffmpeg")
        result=subprocess.run([f,"-v","error","-nostdin","-y",*map(str,args)],
                              capture_output=True,timeout=60)
        self.assertEqual(result.returncode,0,result.stderr.decode("utf-8","replace"))
        return result.stdout

    def fixture(self, open_gop=False):
        runtime=os.environ.get("VIDEO_TRANSLATOR_RUNTIME_DIR")
        if runtime:
            Path(runtime).mkdir(parents=True,exist_ok=True)
        root=Path(tempfile.mkdtemp(prefix="actual-restart-",dir=runtime or None))
        self.ff("-f","lavfi","-i","testsrc2=size=256x144:rate=25:duration=2.4",
                "-f","lavfi","-i","sine=frequency=440:sample_rate=48000:duration=2.4",
                "-c:v","libx264","-pix_fmt","yuv420p","-g","15","-bf","2",
                "-x264-params",f"open-gop={int(open_gop)}","-threads","1","-c:a","aac","-t","2.4",root/"source.mp4")
        self.ff("-f","lavfi","-i","sine=frequency=660:sample_rate=48000:duration=2.8",root/"master.wav")
        (root/"unrelated.txt").write_bytes(b"untouched")
        print("NATIVE_RESTART_ROOT",root,flush=True)
        return root

    def launch(self,root,mode,name,expected_exit=0):
        cmd=[sys.executable,str(Path(__file__).resolve()),"--worker",str(root),mode,name]
        with open(root/(name+".log"),"wb") as log:
            process=subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT)
            try:
                if mode=="kill":
                    barrier=root/(name+".json")
                    deadline=time.monotonic()+60
                    while not barrier.exists() and process.poll() is None and time.monotonic()<deadline:
                        time.sleep(.025)
                    # JSON is fsynced before child blocks; tolerate a partial read while writing.
                    while time.monotonic()<deadline:
                        try:
                            info=json.loads(barrier.read_text(encoding="utf-8"))
                            break
                        except (OSError,ValueError):
                            time.sleep(.025)
                    else:
                        self.fail("no durable before-publish barrier")
                    self.assertEqual(info["pid"],process.pid)
                    self.assertEqual(info["label"],"before_publish")
                    self.assertTrue(info["children"])
                    self.assertTrue(all(x["returncode"] is not None for x in info["children"]))
                    self.assertIsNone(process.poll())
                    process.terminate()
                    process.wait(timeout=10)
                    self.assertNotEqual(process.returncode,0)
                else:
                    process.wait(timeout=90)
                    self.assertEqual(process.returncode,expected_exit,(root/(name+".log")).read_text(errors="replace"))
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=10)
        info=json.loads((root/(name+".json")).read_text(encoding="utf-8"))
        self.assertEqual(info["pid"],process.pid)
        self.assertTrue(info["children"])
        self.assertTrue(all(x["returncode"] is not None for x in info["children"]))
        info["worker_exit"]=process.returncode
        info["worker_command"]=cmd
        write_json(root/(name+".parent.json"),info)
        if mode=="open_gop":
            self.assertTrue(any(e=="fragment_fallback" for e,_ in info["events"]),info["events"])
        else:
            self.assertFalse(any(e=="fragment_fallback" for e,_ in info["events"]),info["events"])
        return info

    def receipts(self,root):
        return {str(p.relative_to(root)):(digest(p),p.stat().st_mtime_ns,digest(p.with_suffix(".mp4")))
                for p in (root/"checkpoints").rglob("fragment-*.json")}

    def counts(self,info,encoded,reused):
        self.assertEqual(sum(e=="fragment_encoded" for e,_ in info["events"]),encoded)
        self.assertEqual(sum(e=="fragment_reused" for e,_ in info["events"]),reused)

    def valid(self,root,name,legacy=False):
        from fractions import Fraction
        from videotranslator.media.fragment_render import validate_video
        from videotranslator.media.probe import output_has_video_and_audio
        path=root/(name+".mp4")
        p=shutil.which("ffprobe")
        self.assertTrue(output_has_video_and_audio(p,str(path)))
        if legacy:
            probe=subprocess.run([p,"-v","error","-select_streams","v:0","-show_frames","-show_streams",
                "-show_entries","frame=best_effort_timestamp:stream=time_base","-of","json",str(path)],
                capture_output=True,check=True,timeout=30)
            data=json.loads(probe.stdout)
            tb=Fraction(data["streams"][0]["time_base"])
            self.assertEqual([int(x["best_effort_timestamp"])*tb for x in data["frames"]],
                             [Fraction(i,25) for i in range(70)])
        else:
            validate_video(p,path,Fraction(25),70)
        audio=self.ff("-i",path,"-map","0:a:0","-ar","44100","-ac","2","-f","s16le","-")
        self.assertLessEqual(abs(len(audio)//4-123480),1024)
        def video(q):
            return self.ff("-i",q,"-map","0:v:0","-fps_mode","passthrough","-f","rawvideo","-pix_fmt","yuv420p","-")
        src,out=video(root/"source.mp4"),video(path)
        frame_size=256*144*3//2
        self.assertEqual(len(src),60*frame_size)
        self.assertEqual(len(out),70*frame_size)
        expected=list(range(10))+[9]*5+list(range(10,40))+[39]*5+list(range(40,60))
        errors=[]
        for i,j in enumerate(expected):
            x=src[j*frame_size:j*frame_size+256*144:16]
            y=out[i*frame_size:i*frame_size+256*144:16]
            errors.append(sum(abs(a-b) for a,b in zip(x,y))/len(x))
        print("SOURCE_FRAME_ORACLE",name,"max_luma_mae",max(errors),flush=True)
        self.assertLessEqual(max(errors),4)
        return (hashlib.sha256(out).hexdigest(),hashlib.sha256(audio).hexdigest())

    def test_native_fresh_process_boundaries(self):
        for mode,exitcode,committed in (("before_receipt",74,1),("after_receipt",73,2),("kill",None,3)):
            with self.subTest(mode=mode):
                root=self.fixture()
                source_sha=digest(root/"source.mp4")
                first=self.launch(root,mode,"interrupted",expected_exit=exitcode)
                before=self.receipts(root)
                self.assertEqual(len(before),committed)
                if mode=="before_receipt":
                    self.assertEqual(len(list((root/"checkpoints").rglob("fragment-*.mp4"))),2)
                self.assertFalse((root/"interrupted.mp4").exists())
                result=self.launch(root,"normal","resumed")
                self.counts(result,3-committed,committed)
                after=self.receipts(root)
                self.assertTrue(all(after[k]==v for k,v in before.items()))
                decoded=self.valid(root,"resumed")
                repeat=self.launch(root,"normal","repeat")
                self.counts(repeat,0,3)
                self.assertEqual(self.valid(root,"repeat"),decoded)
                self.assertEqual(self.receipts(root),after)
                if mode=="kill":
                    victim=next(p for p in (root/"checkpoints").rglob("fragment-*.json") if p.stem=="fragment-00000001")
                    victim.with_suffix(".mp4").write_bytes(b"corrupt")
                    repaired=self.launch(root,"normal","repaired")
                    self.counts(repaired,1,2)
                    self.assertEqual(self.valid(root,"repaired"),decoded)
                    fixed=self.receipts(root)
                    self.assertTrue(all(fixed[k]==v for k,v in after.items() if not k.endswith("00000001.json")))
                    cancel=self.launch(root,"cancel","cancelled")
                    self.assertEqual(cancel["label"],"cancelled")
                    self.assertFalse((root/"cancelled.mp4").exists())
                    sentinel=root/"collision.mp4"
                    sentinel.write_bytes(b"unrelated destination")
                    collision=self.launch(root,"collision","collision")
                    self.assertEqual(collision["label"],"collision")
                    self.assertEqual(sentinel.read_bytes(),b"unrelated destination")
                    for variant in ("settings","encoder"):
                        changed=self.launch(root,variant,variant)
                        self.counts(changed,3,0)
                        self.valid(root,variant)
                    self.ff("-f","lavfi","-i","sine=frequency=770:sample_rate=48000:duration=2.8",root/"master.wav")
                    changed=self.launch(root,"normal","master-changed")
                    self.counts(changed,3,0)
                    self.valid(root,"master-changed")
                    self.assertEqual(digest(root/"source.mp4"),source_sha)
                    self.ff("-f","lavfi","-i","testsrc2=size=256x144:rate=25:duration=2.4",
                            "-f","lavfi","-i","sine=frequency=550:sample_rate=48000:duration=2.4",
                            "-c:v","libx264","-pix_fmt","yuv420p","-threads","1","-c:a","aac","-t","2.4",root/"source.mp4")
                    changed=self.launch(root,"normal","source-changed")
                    self.counts(changed,3,0)
                    self.valid(root,"source-changed")
                self.assertEqual((root/"unrelated.txt").read_bytes(),b"untouched")
                print("RESTART",mode,"committed",committed,"encoded",3-committed,"reused",committed,flush=True)

    def test_open_gop_decoder_failure_preserves_legacy_fallback(self):
        root=self.fixture(open_gop=True)
        source_sha=digest(root/"source.mp4")
        result=self.launch(root,"open_gop","fallback")
        self.assertEqual(result["label"],"complete")
        self.valid(root,"fallback",legacy=True)
        self.assertEqual(digest(root/"source.mp4"),source_sha)
        self.assertEqual((root/"unrelated.txt").read_bytes(),b"untouched")

    @unittest.skipUnless(os.environ.get("VT_RUN_NVENC_TESTS")=="1","GPU opt-in")
    def test_actual_nvenc_assembler(self):
        root=self.fixture()
        first=self.launch(root,"nvenc","nvenc-first")
        self.counts(first,3,0)
        expected=self.valid(root,"nvenc-first")
        second=self.launch(root,"nvenc","nvenc-resume")
        self.counts(second,0,3)
        self.assertEqual(self.valid(root,"nvenc-resume"),expected)


if __name__=="__main__":
    if len(sys.argv)==5 and sys.argv[1]=="--worker":
        worker(Path(sys.argv[2]),sys.argv[3],sys.argv[4])
    else:
        unittest.main()
