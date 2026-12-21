import unittest
from fractions import Fraction
from pathlib import Path
from videotranslator.media.fragment_render import (VideoIndex, frame_index, render_command,
    concat_manifest, validate_frames, UnsupportedTimeline)
from videotranslator.recovery.fragment_plan import FrameRun

def frame(i):
    return dict(pts=i*512,key_frame=int(i%20==0),interlaced_frame=0,repeat_pict=0,width=256,height=144,pix_fmt="yuv420p")

def stream():
    return dict(index=2, codec_name="h264", pix_fmt="yuv420p", width=256, height=144,
        time_base="1/12800", avg_frame_rate="25/1", r_frame_rate="25/1",
        start_pts=0, duration_ts=51200, nb_frames="100", sample_aspect_ratio="1:1",
        profile="High", extradata_hash="SHA256:abc")

class FragmentRenderTest(unittest.TestCase):
    def test_seek_and_freeze(self):
        index=frame_index(stream(), [frame(i) for i in range(100)])
        cmd,graph=render_command("ffmpeg","in.mp4","out.mp4","filter.txt",index,
            (FrameRun(63,5,1),FrameRun(67,3,0)),["-c:v","libx264"])
        self.assertEqual(cmd[cmd.index("-ss")+1],"2.400000")
        self.assertIn("[0:2]trim=start_pts=32256:end_pts=34816",graph)
        self.assertIn("tpad=stop_mode=clone:stop=2",graph)
        self.assertEqual(cmd[cmd.index("-frames:v")+1],"8")
    def test_reject_incomplete_and_vfr(self):
        for frames in ([frame(i) for i in range(99)], [frame(i) if i!=20 else dict(frame(i),pts=10241) for i in range(100)]):
            with self.assertRaises(UnsupportedTimeline): frame_index(stream(),frames)
        s=stream();s["start_pts"]=1
        with self.assertRaises(UnsupportedTimeline): frame_index(s,[frame(i) for i in range(100)])
        s=stream();s["side_data_list"]=[{"side_data_type":"Display Matrix"}]
        with self.assertRaises(UnsupportedTimeline): frame_index(s,[frame(i) for i in range(100)])
        frames=[frame(i) for i in range(100)];frames[20]["interlaced_frame"]=1
        with self.assertRaises(UnsupportedTimeline): frame_index(stream(),frames)
        frames[20]=dict(frame(20),width=128)
        with self.assertRaises(UnsupportedTimeline): frame_index(stream(),frames)
    def test_color_and_sar_guards(self):
        for field,value in (("sample_aspect_ratio","4:3"),("color_range","pc"),("color_transfer","smpte2084")):
            s=stream();s[field]=value
            with self.assertRaises(UnsupportedTimeline): frame_index(s,[frame(i) for i in range(100)])
        s=stream();s["color_space"]="bt709"
        frames=[dict(frame(i),color_space="bt709") for i in range(100)]
        index=frame_index(s,frames)
        self.assertIn(("color_space","bt709"),index.color)
        frames[30]["color_space"]="bt2020nc"
        with self.assertRaises(UnsupportedTimeline): frame_index(s,frames)

    def test_concat_rounding(self):
        rate=Fraction(30000,1001)
        paths=[(Path("root")/f"f{i:08d}.mp4",1) for i in range(10000)]
        manifest=concat_manifest(paths,rate)
        durations=[Fraction(line.split()[1]) for line in manifest.splitlines() if line.startswith("duration ")]
        self.assertLessEqual(abs(sum(durations)-10000/rate),Fraction(1,2000000))
        self.assertGreater(len(set(durations)),1)
        with self.assertRaises(ValueError): concat_manifest([(Path("root/a'bad.mp4"),1)],rate)
    def test_validate_reject_wrong_pts_and_incompatible(self):
        rate=Fraction(25);s=stream();s["time_base"]="1/25";s["duration_ts"]=5
        frames=[dict(frame(i),pts=i,key_frame=int(i==0)) for i in range(5)]
        fp=validate_frames(s,frames,rate,5)
        with self.assertRaises(ValueError): validate_frames(s,frames[:-1],rate,5)
        frames[3]["pts"]=4
        with self.assertRaises(ValueError): validate_frames(s,frames,rate,5)
        frames[3]["pts"]=3;s["extradata_hash"]="SHA256:changed"
        with self.assertRaises(ValueError): validate_frames(s,frames,rate,5,fp)

if __name__=="__main__": unittest.main()
