import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from videotranslator.media.final_video import assemble_final_video
from videotranslator.media.process import filter_script_args

@unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS")=="1","native opt-in")
class NativeFragmentAssembler(unittest.TestCase):
    def test_real_assembler_and_reuse(self):
        f,p=shutil.which("ffmpeg"),shutil.which("ffprobe")
        self.assertTrue(f and p)
        def ff(*args):
            r=subprocess.run([f,"-v","error","-nostdin","-y",*map(str,args)],
                             capture_output=True,timeout=60)
            self.assertEqual(r.returncode,0,r.stderr.decode("utf-8","replace"))
            return r.stdout
        with tempfile.TemporaryDirectory(prefix="vt-fragment-assembler-") as tmp:
            root=Path(tmp);source=root/"source.mp4";master=root/"master.wav"
            ff("-f","lavfi","-i","testsrc2=size=256x144:rate=25:duration=4",
               "-f","lavfi","-i","sine=frequency=440:sample_rate=48000:duration=4",
               "-c:v","libx264","-pix_fmt","yuv420p","-g","20","-c:a","aac","-t","4",source)
            ff("-f","lavfi","-i","sine=frequency=660:sample_rate=48000:duration=4.813",master)
            args=["-c:v","libx264","-preset","veryfast","-crf","20","-pix_fmt","yuv420p"]
            pauses=[dict(at=.8,duration=.4),dict(at=2.4,duration=.4)]
            events=[]
            def run(name,source_path=source,cancel=None,hook=None):
                def diagnostic(event,**kw):
                    events.append((event,kw))
                    if hook:
                        hook(event)
                return assemble_final_video(f,p,str(source_path),str(master),str(root/name),
                    str(root),4.0,True,20,pause_plan=pauses,final_dur=4.813,
                    diagnostic=diagnostic,audio_stream_index=1,cancel_event=cancel)
            with patch("videotranslator.media.final_video.final_video_encoder_attempts",return_value=[("test x264",args)]), patch("videotranslator.media.fragment_assembly.get_translation_checkpoints_dir",return_value=root/"checkpoints"), patch("videotranslator.media.fragment_assembly.FRAGMENT_SECONDS",1), patch("videotranslator.media.final_video.ffmpeg_has_filter",return_value=False):
                with patch("videotranslator.media.final_video.HEAVY_PAUSE_SYNC_COUNT",999):
                    legacy=run("legacy.mp4")
                events.clear()
                with patch("videotranslator.media.final_video.HEAVY_PAUSE_SYNC_COUNT",1):
                    first=run("first.mp4")
                    self.assertTrue(any(e=="fragment_assembly_complete" for e,_ in events),events)
                    encoded=sum(e=="fragment_encoded" for e,_ in events)
                    self.assertGreater(encoded,1)
                    receipts=list((root/"checkpoints").rglob("fragment-*.json"))
                    self.assertEqual(len(receipts),encoded)
                    before={str(x):x.stat().st_mtime_ns for x in receipts}
                    events.clear()
                    second=run("second.mp4")
                    self.assertTrue(any(e=="fragment_assembly_complete" for e,_ in events),events)
                    self.assertEqual(sum(e=="fragment_encoded" for e,_ in events),0)
                    self.assertEqual(sum(e=="fragment_reused" for e,_ in events),encoded)
                    self.assertEqual(before,{str(x):x.stat().st_mtime_ns for x in receipts})
                    self.assertFalse(any(e=="fragment_fallback" for e,_ in events))
                    damaged=receipts[2].with_suffix(".mp4")
                    damaged.write_bytes(b"corrupt synthetic fragment")
                    events.clear()
                    third=run("third.mp4")
                    self.assertEqual(sum(e=="fragment_encoded" for e,_ in events),1)
                    self.assertEqual(sum(e=="fragment_reused" for e,_ in events),encoded-1)
                    self.assertFalse(any(e=="fragment_fallback" for e,_ in events))
                    self.assertEqual({str(x):x.stat().st_mtime_ns for x in receipts if x!=damaged.with_suffix(".json")},
                                     {k:v for k,v in before.items() if k!=str(damaged.with_suffix(".json"))})
                    from threading import Event
                    from videotranslator.core.cancel import CancelledError
                    from videotranslator.media.final_video import FinalVideoSaveError, output_has_video_and_audio
                    cancel=Event()
                    events.clear()
                    with self.assertRaises(CancelledError):
                        run("cancelled.mp4",cancel=cancel,
                            hook=lambda e:cancel.set() if e=="fragment_reused" else None)
                    self.assertFalse((root/"cancelled.mp4").exists())
                    self.assertFalse(any(e=="fragment_fallback" for e,_ in events))
                    self.assertTrue(any(e=="fragment_reused" for e,_ in events))
                    collision=root/"collision.mp4"
                    collision.write_bytes(b"unrelated destination")
                    events.clear()
                    with self.assertRaises(FinalVideoSaveError) as error:
                        run(collision.name)
                    self.assertEqual(collision.read_bytes(),b"unrelated destination")
                    self.assertTrue(output_has_video_and_audio(p,error.exception.candidate_path))
                    self.assertTrue(any(e=="fragment_assembly_complete" for e,_ in events))
                    self.assertFalse(any(e=="fragment_fallback" or e=="fragment_encoded" for e,_ in events))
                    # An unsupported container must select the old valid path.
                    unsupported=root/"source.mov"
                    shutil.copyfile(source,unsupported)
                    events.clear()
                    result=run("fallback.mp4",source_path=unsupported)
                    self.assertTrue(output_has_video_and_audio(p,result))
                    self.assertTrue(any(e=="fragment_fallback" for e,_ in events))
                    self.assertFalse(any(e=="fragment_assembly_complete" for e,_ in events))
                    # Controlled low-space admission, not a filled user disk.
                    events.clear()
                    with patch("videotranslator.media.fragment_assembly.shutil.disk_usage",
                               return_value=shutil._ntuple_diskusage(1024,1024,0)):
                        result=run("low-space.mp4")
                    self.assertTrue(output_has_video_and_audio(p,result))
                    self.assertTrue(any(e=="fragment_fallback" for e,_ in events))
                    self.assertFalse(any(e=="fragment_assembly_complete" for e,_ in events))
                    print("ACTUAL GUARDS cancel/collision/unsupported/low-space PASS",flush=True)
                    # Exhausted fragment attempt must not start a second full
                    # encode using a fresh timeout; durable parts are retained.
                    for exc in (TimeoutError("fragment deadline expired"),
                                subprocess.TimeoutExpired(["ffmpeg"],600)):
                        with self.subTest(timeout=type(exc).__name__):
                            events.clear()
                            with patch("videotranslator.media.fragment_assembly.build_fragmented_candidate",
                                       side_effect=exc):
                                with self.assertRaises(type(exc)):
                                    run("timeout-"+type(exc).__name__+".mp4")
                            self.assertFalse(any(e=="fragment_fallback" or e=="video_encoder_attempt_started" for e,_ in events))
                            self.assertFalse((root/("timeout-"+type(exc).__name__+".mp4")).exists())
                    print("ACTUAL GUARDS timeout PASS",flush=True)
            def pcm(path):return ff("-i",path,"-map","0:a:0","-f","s16le","-")
            def video(path):return ff("-i",path,"-map","0:v:0","-pix_fmt","yuv420p","-f","rawvideo","-")
            # AAC is lossy; repeated encoding may differ by a few PCM LSBs.
            # Exact sample count and sample-by-sample alignment are mandatory.
            from array import array
            from math import sqrt
            for left,right in ((legacy,first),(first,second)):
                a,b=array("h",pcm(left)),array("h",pcm(right))
                self.assertEqual(len(a),len(b))
                delta=[abs(x-y) for x,y in zip(a,b)]
                rms=sqrt(sum(x*x for x in delta)/len(delta))
                print("PCM_DELTA",len(a),"max",max(delta),"rms",rms,flush=True)
                self.assertLessEqual(max(delta),32)
                self.assertLessEqual(rms,3)
            first_video,legacy_video,source_video=video(first),video(legacy),video(source)
            self.assertEqual(first_video,video(second))
            self.assertEqual(first_video,video(third))
            self.assertEqual(len(first_video),len(legacy_video))
            size=256*144*3//2
            expected=list(range(20))+[19]*10+list(range(20,60))+[59]*10+list(range(60,100))
            self.assertEqual(len(first_video),len(expected)*size)
            def errors(raw):
                values=[]
                for j,i in enumerate(expected):
                    a=raw[j*size:j*size+256*144:16]
                    b=source_video[i*size:i*size+256*144:16]
                    values.append(sum(abs(x-y) for x,y in zip(a,b))/len(a))
                return sum(values)/len(values),max(values)
            new_mean,new_worst=errors(first_video)
            old_mean,old_worst=errors(legacy_video)
            print("VIDEO_LUMA_MAE legacy",old_mean,old_worst,"fragment",new_mean,new_worst,flush=True)
            self.assertLessEqual(new_mean,old_mean+1)
            self.assertLessEqual(new_worst,old_worst+3)
            print("ACTUAL ASSEMBLER encoded",encoded,"reused",encoded,flush=True)


    def test_fractional_selected_audio_modes(self):
        from array import array
        from math import sqrt
        from fractions import Fraction
        import json
        f,p=shutil.which("ffmpeg"),shutil.which("ffprobe")
        self.assertTrue(f and p)
        def ff(*args):
            r=subprocess.run([f,"-v","error","-nostdin","-y",*map(str,args)],
                             capture_output=True,timeout=60)
            self.assertEqual(r.returncode,0,r.stderr.decode("utf-8","replace"))
            return r.stdout
        with tempfile.TemporaryDirectory(prefix="vt-frac-assembler-") as tmp:
            root=Path(tmp); source=root/"source.mp4"; master=root/"master.wav"
            ff("-f","lavfi","-i","testsrc2=size=256x144:rate=30000/1001:duration=4.004",
               "-f","lavfi","-i","sine=frequency=440:sample_rate=48000:duration=4.004",
               "-f","lavfi","-i","sine=frequency=880:sample_rate=48000:duration=4.004",
               "-map","0:v","-map","1:a","-map","2:a","-c:v","libx264","-pix_fmt","yuv420p",
               "-g","20","-c:a","aac","-t","4.004",source)
            ff("-f","lavfi","-i","sine=frequency=660:sample_rate=48000:duration=4.813",master)
            args=["-c:v","libx264","-preset","veryfast","-crf","20","-pix_fmt","yuv420p"]
            pauses=[dict(at=.8,duration=.4),dict(at=2.4,duration=.4)]
            for mode,keep,duck in (("fixed",True,False),("duck",True,True),("voice",False,False)):
                with self.subTest(mode=mode):
                    events=[]
                    def run(name,threshold):
                        with patch("videotranslator.media.final_video.HEAVY_PAUSE_SYNC_COUNT",threshold):
                            return assemble_final_video(f,p,str(source),str(master),str(root/name),
                                str(root),4.004,keep,20,pause_plan=pauses,final_dur=4.813,
                                diagnostic=lambda event,**kw:events.append((event,kw)),audio_stream_index=2)
                    with patch("videotranslator.media.final_video.final_video_encoder_attempts",return_value=[("test x264",args)]), patch("videotranslator.media.fragment_assembly.get_translation_checkpoints_dir",return_value=root/"checkpoints"), patch("videotranslator.media.fragment_assembly.FRAGMENT_SECONDS",1), patch("videotranslator.media.final_video.ffmpeg_has_filter",return_value=duck):
                        legacy=run(mode+"-legacy.mp4",999)
                        events.clear()
                        first=run(mode+"-fragment.mp4",1)
                    self.assertTrue(any(e=="fragment_assembly_complete" for e,_ in events),events)
                    self.assertFalse(any(e=="fragment_fallback" for e,_ in events),events)
                    def pcm(path):return array("h",ff("-i",path,"-map","0:a:0","-f","s16le","-"))
                    a,b=pcm(legacy),pcm(first)
                    self.assertEqual(len(a),len(b))
                    delta=[abs(x-y) for x,y in zip(a,b)]
                    rms=sqrt(sum(x*x for x in delta)/len(delta))
                    print("FRACTIONAL_PCM",mode,"samples",len(a),"max",max(delta),"rms",rms,flush=True)
                    from videotranslator.config import SAMPLE_RATE
                    if duck:
                        # Two independently encoded lossy AAC streams need not
                        # have near-identical PCM. First prove exact pre-AAC
                        # equality, then measure each against that common oracle.
                        from videotranslator.sync.pause import make_audio_filter_script_for_pauses
                        audio_script=make_audio_filter_script_for_pauses(str(root),pauses,4.004,4.813,
                            keep,20,audio_stream_index=2,duck_original=True)
                        def raw_audio(full,single=False):
                            graph=root/"pause_sync_filter.txt" if full else audio_script
                            video_opts=["-map","[vout]","-t","4.813","-f","null",os.devnull] if full else []
                            opts=["-filter_complex_threads","1"] if single else []
                            return array("h",ff(*opts,"-i",source,"-i",master,*filter_script_args(f, graph),
                                *video_opts,"-map","[aout]","-ac","2","-ar",str(SAMPLE_RATE),"-t","4.813","-f","s16le","-"))
                        x,y=raw_audio(True),raw_audio(False)
                        for j in range(3):
                            z,w=raw_audio(True,True),raw_audio(False,True)
                            differences=[i for i,(u,v) in enumerate(zip(z,w)) if u!=v]
                            print("DUCK_SINGLE_THREAD",j,len(z),len(w),len(differences),
                                  "first_last",differences[:1],differences[-1:],flush=True)
                            self.assertEqual(len(differences),0)
                            self.assertEqual(len(z),len(w))
                        self.assertEqual(x,y)
                        self.assertEqual(len(x),round(4.813*SAMPLE_RATE)*2)
                        self.assertLess(len(a)-len(x),2048)
                        def mse(decoded,lag):
                            # Stereo offsets in samples, excluding AAC boundaries.
                            return sum((x[i]-decoded[i+2*lag])**2 for i in range(2048,len(x)-2048,8))/((len(x)-4096)//8)
                        for decoded in (a,b):
                            self.assertLess(mse(decoded,0),min(mse(decoded,k) for k in (-2,-1,1,2)))
                        old_error,new_error=mse(a,0),mse(b,0)
                        print("DUCK_COMMON_ORACLE",len(x),"legacy_mse",old_error,"fragment_mse",new_error,flush=True)
                        # No more than 1 dB additional coding error relative to
                        # the legacy encoder, with exact pre-AAC PCM and zero lag.
                        if new_error>max(1,old_error)*10**.1:
                            # Diagnose variance on the unchanged legacy path.
                            # Preserve the failing criterion until the cause is known.
                            with patch("videotranslator.media.final_video.final_video_encoder_attempts",return_value=[("test x264",args)]), patch("videotranslator.media.fragment_assembly.get_translation_checkpoints_dir",return_value=root/"checkpoints"), patch("videotranslator.media.fragment_assembly.FRAGMENT_SECONDS",1), patch("videotranslator.media.final_video.ffmpeg_has_filter",return_value=True):
                                for j in range(3):
                                    old=pcm(run(f"duck-legacy-repeat-{j}.mp4",999))
                                    new=pcm(run(f"duck-fragment-repeat-{j}.mp4",1))
                                    print("DUCK_REPEAT",j,mse(old,0),mse(new,0),flush=True)
                        self.assertLessEqual(new_error,max(1,old_error)*10**.1)
                    else:
                        self.assertLessEqual(max(delta),32)
                        self.assertLessEqual(rms,3)
                    # Independent track-selection oracle over the first active
                    # half-second: 880 Hz selected, 440 Hz rejected.
                    from math import sin,cos,pi,hypot
                    def amplitude(freq):
                        samples=b[2*round(.1*SAMPLE_RATE):2*round(.5*SAMPLE_RATE):2]
                        re=sum(v*cos(2*pi*freq*i/SAMPLE_RATE) for i,v in enumerate(samples))
                        im=sum(v*sin(2*pi*freq*i/SAMPLE_RATE) for i,v in enumerate(samples))
                        return 2*hypot(re,im)/len(samples)
                    selected,unselected,voice=amplitude(880),amplitude(440),amplitude(660)
                    self.assertGreater(voice,100)
                    if keep:
                        self.assertGreater(selected,5*max(1,unselected))
                    else:
                        self.assertLess(max(selected,unselected),voice*.01)
                    def pts(path):
                        r=subprocess.run([p,"-v","error","-select_streams","v:0","-show_frames",
                            "-show_entries","frame=best_effort_timestamp:stream=time_base","-show_streams",
                            "-of","json",str(path)],capture_output=True,timeout=60,check=True)
                        data=json.loads(r.stdout)
                        tb=Fraction(data["streams"][0]["time_base"])
                        return [int(x["best_effort_timestamp"])*tb for x in data["frames"]]
                    timeline=pts(first)
                    self.assertEqual(timeline,[i*Fraction(1001,30000) for i in range(len(timeline))])
                    # Independent frame oracle: 120 source frames, two 12-frame
                    # freezes at the 24th and 72nd source-frame boundaries.
                    expected=list(range(24))+[23]*12+list(range(24,72))+[71]*12+list(range(72,120))
                    self.assertEqual(len(timeline),len(expected))
                    def video(path):
                        return ff("-i",path,"-map","0:v:0","-fps_mode","passthrough","-pix_fmt","yuv420p","-f","rawvideo","-")
                    raw,src=video(first),video(source)
                    size=256*144*3//2
                    self.assertEqual(len(src),120*size)
                    self.assertEqual(len(raw),len(expected)*size)
                    errors=[]
                    for j,i in enumerate(expected):
                        x=raw[j*size:j*size+256*144:16]
                        y=src[i*size:i*size+256*144:16]
                        errors.append(sum(abs(u-v) for u,v in zip(x,y))/len(x))
                    self.assertLessEqual(max(errors),4)
                    # Legacy uses microsecond PTS and may drop a frame at
                    # fractional rates. Record rather than use it as an oracle.
                    print("FRACTIONAL",mode,len(timeline),"legacy",len(pts(legacy)),
                          "pcm",len(a),"max_delta",max(delta),"max_luma_mae",max(errors),flush=True)
