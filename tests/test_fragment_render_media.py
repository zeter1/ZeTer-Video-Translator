"""Native test of the actual fragment renderer, including lossy frame markers."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from fractions import Fraction
from videotranslator.media.audio import final_video_encoder_attempts
from videotranslator.media.fragment_render import (probe_index, render_command,
    validate_video, concat_manifest)
from videotranslator.recovery.fragment_plan import plan_cfr, slice_runs

W,H=256,144
SIZE=W*H*3//2

def marker(i):
    row=bytes(220 if (i>>(x//32))&1 else 32 for x in range(W))
    return row*H+bytes([100])*(W*H//4)+bytes([150])*(W*H//4)

def identity(frame):
    return sum(1<<i for i in range(7) if frame[72*W+i*32+16]>126)

@unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS")=="1","native opt-in")
class NativeFragmentRender(unittest.TestCase):
    def test_native(self):
        f,p=shutil.which("ffmpeg"),shutil.which("ffprobe")
        self.assertTrue(f and p)
        attempts=final_video_encoder_attempts(f,1000,3600)
        encoders=[next(a for n,a in attempts if a[1]=="libx264")]
        if os.environ.get("VT_RUN_NVENC_TESTS")=="1":
            encoders.append(next(a for n,a in attempts if a[1]=="h264_nvenc"))
        def run(*args):
            r=subprocess.run([str(x) for x in args],capture_output=True,timeout=60)
            self.assertEqual(r.returncode,0,r.stderr.decode("utf-8","replace"))
            return r.stdout
        def ff(*args):return run(f,"-v","error","-nostdin","-y",*args)
        def decoded(path):
            raw=ff("-i",path,"-map","0:v:0","-fps_mode","passthrough",
                   "-pix_fmt","yuv420p","-f","rawvideo","-")
            self.assertEqual(len(raw)%SIZE,0)
            return [raw[i:i+SIZE] for i in range(0,len(raw),SIZE)]
        with tempfile.TemporaryDirectory(prefix="vt-fragment-render-") as tmp:
            root=Path(tmp)
            for rate in (Fraction(25),Fraction(30000,1001)):
                source=root/f"source-{rate.numerator}.mp4";raw=root/"raw.yuv"
                raw.write_bytes(b"".join(marker(i) for i in range(100)))
                ff("-f","rawvideo","-pix_fmt","yuv420p","-s",f"{W}x{H}","-r",str(rate),"-i",raw,
                   "-c:v","libx264","-crf","18","-g","20","-keyint_min","7","-bf","3","-threads","1",source)
                index=probe_index(p,source)
                self.assertEqual(index.rate,rate)
                frames=decoded(source)
                self.assertEqual([identity(x) for x in frames],list(range(100)))
                dur=100/rate
                plan=plan_cfr([dict(at=0,duration=.2),dict(at=.81,duration=.28),
                    dict(at=1.63,duration=.16),dict(at=float(dur),duration=.24)],float(dur),
                    float(dur)+.88,rate,index.time_base,
                    (i*index.step for i in range(index.count)),index.count)
                expected=[r.source_start+j*r.step for r in plan for j in range(r.count)]
                for args in encoders:
                    with self.subTest(rate=str(rate),encoder=args[1]):
                        sub=root/(str(rate.numerator)+"-"+args[1]);sub.mkdir()
                        parts=[];fingerprint=None
                        chunk=7 if rate.denominator!=1 else 23
                        for start in range(0,len(expected),chunk):
                            end=min(start+chunk,len(expected))
                            path=sub/f"f{start:08d}.mp4";script=sub/"filter.txt"
                            command,graph=render_command(f,source,path,script,index,
                                slice_runs(plan,start,end),args)
                            script.write_text(graph,encoding="ascii")
                            run(*command)
                            fingerprint=validate_video(p,path,rate,end-start,fingerprint)
                            parts.append((path,end-start))
                        manifest=sub/"concat.txt"
                        manifest.write_text(concat_manifest(parts,rate),encoding="ascii")
                        out=sub/"joined.mp4"
                        ff("-f","concat","-safe","1","-i",manifest,"-map","0:v:0","-c","copy",
                           "-video_track_timescale",str(rate.numerator),"-movie_timescale",str(rate.numerator),out)
                        validate_video(p,out,rate,len(expected),fingerprint)
                        actual=decoded(out)
                        self.assertEqual([identity(x) for x in actual],expected)
                        # Independent spatial content check; simple marker fixture only.
                        worst=max(sum(abs(a-b) for a,b in zip(frame[:W*H:64],
                            frames[i][:W*H:64]))/(W*H//64) for frame,i in zip(actual,expected))
                        self.assertLessEqual(worst,6)
                        print("NATIVE",rate,args[1],len(parts),len(expected),"worst_sampled_luma_mae",worst,flush=True)
