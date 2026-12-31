"""Media and task-level acceptance checks for translated captions."""
import array
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from videotranslator.media import final_video
from videotranslator.media.captions import prepare_captions
from videotranslator.subtitles import options
from videotranslator.ui.batch_worker import batch_summary
from videotranslator.reports.output import make_unique_output_path
from videotranslator.recovery.completion import make_receipt, file_proof, matches_receipt
from videotranslator.recovery.batch import input_file_signature
from videotranslator.recovery.stages import _identity

ROWS = [dict(start=.32, end=.92, translated="Начало перевода"),
        dict(start=1.64, end=2.44, translated="Конец перевода")]


class CaptionTests(unittest.TestCase):
    def test_history_respects_selected_task_and_per_file_audio(self):
        from videotranslator.ui.qwen import Panel
        from videotranslator.ui.task_details import build_task_details_snapshot
        def task(name, mode):
            entry = dict(external_job="job", status="succeeded", subtitle_override=dict(mode=mode))
            batch = dict(settings=dict(voice="Голос",subtitles=dict(mode="orig" if mode=="both" else "dub")),
                         files=[entry],output_dir=name)
            return dict(task_id=name, status="completed", batch_state=batch)
        a,b = task("first","orig"),task("second","both")
        panel = object.__new__(Panel)
        panel.app = Mock()
        panel.app._task_snapshot.side_effect = {"first":a,"second":b}.get
        panel.tasks = lambda: [a,b]
        panel.rows = {"job": (None, None, Mock())}
        panel.rows["job"][2].manifest.target_language = "ru"
        panel.history = True
        for t, mode, voice in [(a,"orig","Оригинальный звук"), (b,"both","Голос")]:
            panel.replay_source = (t["task_id"],0,"job")
            self.assertEqual(panel._caption_settings("job")["mode"], mode)
            self.assertEqual(panel._replay_owner("job")[0], t)
            snapshot = build_task_details_snapshot(t)
            self.assertEqual(snapshot["rows"][0]["voice"], voice)
            self.assertEqual(snapshot["voice"], voice)

    def test_waiting_message(self):
        self.assertIn("Ожидают перевода", batch_summary(0, 1, 1, 0, False))
        self.assertNotIn("0/1", batch_summary(0, 1, 1, 0, False))
        self.assertIn("Ошибок: 1", batch_summary(0, 2, 1, 1, False))

    def test_style_and_literal(self):
        self.assertEqual(options()["mode"], "dub")
        for key, bad in (("x", float("nan")), ("y", 101), ("size", -1), ("font","x,y"),
                         ("color","&H00"), ("lines", 3), ("mode","bad"), ("box",1)):
            with self.assertRaises(ValueError):
                options(dict(mode="orig", **{key:bad}) if key!="mode" else {"mode":bad}, strict=True)
        with tempfile.TemporaryDirectory() as d:
            rows = [dict(ROWS[0], translated=r"{\pos(10,30)}Перевод\N текста")]
            spec = prepare_captions(dict(mode="both", size=64, x=80, y=15), rows, [], 4, d,
                                    dict(width=720, height=1280), "ru", None)
            self.assertNotIn(r"{\pos(10,30)}",spec.path.read_text(encoding="utf-8"))

    def test_sidecar_no_clobber_and_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            video = root / "тест.mp4"
            out = root / "тест_TR.mp4"
            video.write_bytes(b"input")
            out.write_bytes(b"video")
            spec = prepare_captions(dict(mode="orig",format="srt"), ROWS, [], 3, d, {}, "ru", None)
            srt = spec.publish_srt(out)
            with self.assertRaises(FileExistsError):
                spec.publish_srt(out)
            entry = {"input":input_file_signature(str(video)), "output_path":str(out)}
            receipt = make_receipt("task",1,entry["input"],"cfg",_identity(video),out,out,"encoded")
            receipt["srt_proof"] = file_proof(srt)
            entry["completion_receipt"] = receipt
            self.assertTrue(matches_receipt(entry,"task",1,"cfg"))
            srt.write_text("changed",encoding="utf-8")
            self.assertFalse(matches_receipt(entry,"task",1,"cfg"))
            out.unlink()
            self.assertNotEqual(make_unique_output_path(d,"тест",with_srt=True),str(out))


@unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS")=="1","Synthetic FFmpeg checks")
class CaptionMedia(unittest.TestCase):
    def test_box_transparency_in_decoded_pixels(self):
        with tempfile.TemporaryDirectory() as d:
            levels = []
            for opacity in (0, 50, 100):
                spec = prepare_captions(dict(mode="orig", opacity=opacity, stroke=0, size=94), ROWS,
                                        [], 3, d, dict(width=640,height=360), "ru", None)
                frame = subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-v", "error", "-f", "lavfi",
                    "-i", "color=white:s=640x360:r=25:d=1", "-vf", spec.filter, "-ss", "0.5",
                    "-frames:v", "1", "-pix_fmt","gray","-f","rawvideo","-"],
                    capture_output=True, check=True, timeout=20).stdout
                self.assertEqual(len(frame), 640*360)
                levels.append(sorted(frame)[500])
            self.assertGreater(levels[0],250)
            self.assertAlmostEqual(levels[1],127,delta=6)
            self.assertLess(levels[2],5)

    def test_selected_streams_and_late_speech(self):
        ff, probe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        with tempfile.TemporaryDirectory() as d:
            src = str(Path(d)/"input.mkv")
            out = str(Path(d)/"out.mp4")
            subprocess.run([ff, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=320x180:r=25:d=3",
                            "-f","lavfi","-i","sine=frequency=250:duration=3",
                            "-f","lavfi","-i","sine=frequency=880:duration=3.65",
                            "-map","0:v","-map","1:a","-map","2:a","-c:v","libx264","-c:a","aac",src],
                           capture_output=True, check=True, timeout=30)
            events = []
            def encode(track, rows, fmt):
                return final_video.assemble_final_video(ff,probe,src,None,out,d,3.68,False,0,
                    audio_stream_index=track, caption_spec=({"mode":"orig","format":fmt},rows,"ru"),
                    diagnostic=lambda event,**d: events.append((event,d)))
            with self.assertRaisesRegex(ValueError, "видеокадров"):
                encode(2, [dict(start=3.20,end=3.56,translated="Хвост")], "burn")
            self.assertFalse(Path(out).exists())
            from videotranslator.recovery.completion import publication_hook
            hook = Mock(side_effect=PermissionError("blocked"))
            token = publication_hook.set(hook)
            try:
                with self.assertRaises(final_video.FinalVideoSaveError):
                    encode(1,ROWS,"srt")
                self.assertIn("subtitle_proof", hook.call_args.kwargs)
                self.assertFalse(Path(out).with_suffix(".srt").exists())
            finally:
                publication_hook.reset(token)
            self.assertEqual(encode(1,ROWS,"srt"),out)
            result = final_video.probe_media_timing(probe,out)
            self.assertAlmostEqual(result["video"]["duration"],3,delta=.1)
            self.assertAlmostEqual(result["audio"]["duration"],3,delta=.1)
            self.assertIn("Конец перевода",Path(out).with_suffix(".srt").read_text(encoding="utf-8"))
            self.assertEqual(events[-1][1]["phase"],"saved")

    def test_original_and_dubbed(self):
        ff, probe = shutil.which("ffmpeg"),shutil.which("ffprobe")
        def run(*cmd):
            return subprocess.run(cmd, check=True, capture_output=True, timeout=30).stdout
        with tempfile.TemporaryDirectory(prefix="тест титров ") as d, patch.object(
                final_video,"final_video_encoder_attempts",return_value=[("test",["-c:v","libx264","-preset","ultrafast"])]):
            src = str(Path(d)/"исходник.mp4")
            voice = str(Path(d)/"озвучка.wav")
            run(ff,"-v","error","-nostdin","-f","lavfi","-i","color=c=blue:s=640x360:r=25:d=3",
                "-f","lavfi","-i","sine=frequency=250:duration=3","-itsoffset","0.20",
                "-f","lavfi","-i","sine=frequency=880:duration=2.8",
                "-map","0:v","-map","1:a","-map","2:a","-disposition:a:0","0","-disposition:a:1","default",
                "-c:v","libx264","-c:a","aac",src)
            run(ff,"-v","error","-nostdin","-f","lavfi","-i","sine=frequency=570:sample_rate=48000:duration=3.4",voice)
            def bright(path, t):
                gray=run(ff,"-v","error","-nostdin","-ss",str(t),"-i",path,"-frames:v","1","-pix_fmt","gray","-f","rawvideo","-")
                self.assertEqual(len(gray),640*360)
                return [(i%640,i//640) for i,v in enumerate(gray) if v>160]
            for mode in ("orig","both"):
                for fmt in ("burn","track","srt"):
                    with self.subTest(mode=mode,fmt=fmt):
                        out=Path(d)/f"{mode}-{fmt}.mp4"
                        stage=Path(d)/(mode+fmt)
                        stage.mkdir()
                        orig=mode=="orig"
                        pauses=[] if orig else [dict(at=1.2,duration=.4)]
                        args=dict(mode=mode,format=fmt,x=32,y=20,size=62)
                        final_video.assemble_final_video(ff,probe,src,None if orig else voice,str(out),str(stage),
                            3,False,0,pause_plan=pauses,final_dur=3 if orig else 3.4,audio_stream_index=2,
                            cancel_event=threading.Event(),caption_spec=(args,ROWS,"ru"))
                        streams=json.loads(run(probe,"-v","error","-show_streams","-of","json",str(out)))["streams"]
                        self.assertEqual([x["codec_type"] for x in streams],
                                         ["video","audio"]+(["subtitle"] if fmt=="track" else []))
                        self.assertAlmostEqual(float(streams[1]["start_time"]),.18 if orig else 0,delta=.04)
                        signal=array.array("h",run(ff,"-v","error","-nostdin","-ss","2.5","-i",str(out),"-map","0:a",
                                                   "-t","0.25","-ac","1","-ar","8000","-f","s16le","-"))
                        self.assertGreater(len(signal),1700)
                        hz=sum(x<=0<y for x,y in zip(signal,signal[1:]))*8000/len(signal)
                        self.assertAlmostEqual(hz,880 if orig else 570,delta=12)
                        if fmt=="burn":
                            for t in (.52, 1.8 if orig else 2.64):
                                pixels=bright(str(out),t)
                                self.assertGreater(len(pixels),200)
                                self.assertAlmostEqual(sum(x for x,y in pixels)/len(pixels),640*.32,delta=21)
                                self.assertAlmostEqual(sum(y for x,y in pixels)/len(pixels),360*.2,delta=10)
                            self.assertFalse(bright(str(out),1.32 if orig else 1.8))
                        else:
                            self.assertFalse(bright(str(out),.52))
                            if fmt=="track":
                                data=run(ff,"-v","error","-nostdin","-i",str(out),"-map","0:s","-f","srt","-").decode()
                            else:
                                data=out.with_suffix(".srt").read_text(encoding="utf-8")
                            self.assertIn("Начало перевода",data)
                            self.assertIn("Конец перевода",data)
                            self.assertIn("00:00:01,640" if orig else "00:00:02,040",data)
