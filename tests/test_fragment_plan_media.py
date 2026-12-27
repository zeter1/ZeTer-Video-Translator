"""Native R7.3a oracle: old full graph vs compact frame plan and explicit audio graph."""
import json
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from fractions import Fraction
from videotranslator.media.process import filter_script_args
from videotranslator.recovery.fragment_plan import plan_cfr
from videotranslator.sync.pause import make_filter_script_for_pauses, make_audio_filter_script_for_pauses

@unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS")=="1","opt-in FFmpeg")
class FragmentPlanMediaTests(unittest.TestCase):
    def test_native(self):
        f,p=shutil.which("ffmpeg"),shutil.which("ffprobe")
        self.assertTrue(f and p)
        def run(*args):
            r=subprocess.run([str(x) for x in args],capture_output=True,timeout=45)
            self.assertEqual(r.returncode,0,r.stderr.decode("utf-8","replace"))
            return r.stdout
        def ff(*args):
            return run(f,"-v","error","-nostdin","-y","-filter_complex_threads","1",*args)
        def frames(path):
            raw=ff("-i",path,"-map","0:v:0","-fps_mode","passthrough","-pix_fmt","yuv420p","-f","rawvideo","-")
            size=96*64*3//2
            self.assertEqual(len(raw)%size,0)
            return [hashlib.sha256(raw[i:i+size]).hexdigest() for i in range(0,len(raw),size)]
        def pcm(path):
            return ff("-i",path,"-map","0:a:0","-f","s16le","-ac","2","-ar","48000","-")
        enc=["-c:v","libx264","-preset","ultrafast","-qp","0","-threads","1","-pix_fmt","yuv420p"]
        aenc=["-c:a","aac","-b:a","192k","-ar","44100","-ac","2"]
        for rate in (Fraction(25),Fraction(30000,1001)):
            with tempfile.TemporaryDirectory() as d:
                root=Path(d)
                source,voice,raw=root/"source.mp4",root/"voice.wav",root/"frames.yuv"
                n=100; dur=n/rate
                raw.write_bytes(b"".join(bytes([20+i])*6144+bytes([80+i%30])*1536+bytes([140+i%30])*1536 for i in range(n)))
                ff("-f","rawvideo","-pix_fmt","yuv420p","-s","96x64","-r",str(rate),"-i",raw,
                   "-f","lavfi","-i",f"sine=frequency=440:sample_rate=48000:duration={float(dur):.6f}",
                   "-f","lavfi","-i",f"sine=frequency=660:sample_rate=48000:duration={float(dur):.6f}",
                   "-map","0:v","-map","1:a","-map","2:a",*enc,"-c:a","aac",source)
                data=json.loads(run(p,"-v","error","-select_streams","v:0","-show_frames","-show_streams",
                                    "-show_entries","frame=pts:stream=time_base","-of","json",source))
                pts=[x["pts"] for x in data["frames"]]
                tb=Fraction(data["streams"][0]["time_base"])
                src=frames(source)
                self.assertEqual(len(set(src)),n)
                cases=[[(0,.2),(.81,.28),(1.63,.16),(float(dur),.24)],
                       [(.32,.02),(.35,.09),(.36,.08),(1.23,.22)],
                       [(.01,.12),(.79,.13),(1.61,.18)]]
                for i,case in enumerate(cases):
                    for keep,duck in ((True,False),(True,True),(False,False)):
                        with self.subTest(rate=str(rate),case=i,keep=keep,duck=duck):
                            pauses=[dict(at=a,duration=b) for a,b in case]
                            final=round(float(dur)+sum(b for a,b in case)-(.2 if i==2 else 0),3)
                            ff("-f","lavfi","-i",f"sine=frequency=880:sample_rate=48000:duration={final}",voice)
                            full=make_filter_script_for_pauses(d,pauses,float(dur),final,keep,30,audio_stream_index=2,duck_original=duck,video_fps=float(rate))
                            audio=make_audio_filter_script_for_pauses(d,pauses,float(dur),final,keep,30,audio_stream_index=2,duck_original=duck)
                            old,mixed=root/"baseline.mp4",root/"mixed.m4a"
                            ff("-i",source,"-i",voice,*filter_script_args(f, full),"-map","[vout]","-map","[aout]",*enc,*aenc,"-t",str(final),old)
                            ff("-i",source,"-i",voice,*filter_script_args(f, audio),"-map","[aout]","-vn",*aenc,"-t",str(final),mixed)
                            self.assertEqual(pcm(old),pcm(mixed),"continuous PCM mismatch")
                            plan=plan_cfr(pauses,float(dur),final,rate,tb,pts,n)
                            expected=[src[r.source_start+j*r.step] for r in plan for j in range(r.count)]
                            actual=frames(old)
                            mismatch=next((j for j,(a,b) in enumerate(zip(expected,actual)) if a!=b),None)
                            self.assertEqual((len(expected),mismatch),(len(actual),None),"frame oracle mismatch")
