"""R7.3a compact timeline and explicit audio graph contract."""
import os
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from videotranslator.recovery.fragment_plan import plan_cfr, UnsupportedTimeline
from videotranslator.sync.pause import make_filter_script_for_pauses, make_audio_filter_script_for_pauses


def expand(plan):
    return [r.source_start + i*r.step for r in plan for i in range(r.count)]


class FragmentPlanTests(unittest.TestCase):
    def plan(self, pauses, final=10, fps=25, n=100, **kw):
        fps = Fraction(fps)
        scale = 512 if fps.denominator == 1 else 1
        return plan_cfr(pauses, n/fps, final, fps, Fraction(1, fps.numerator*scale),
                        (i*fps.denominator*scale for i in range(n)), n, **kw)

    def test_leading_middle_end_and_split(self):
        plan = self.plan([dict(at=0,duration=.2),dict(at=.8,duration=.28),
                          dict(at=4,duration=.24)], final=4.72)
        self.assertEqual(expand(plan), [0]*5 + list(range(20)) + [19]*7 +
                         list(range(20,100)) + [99]*6)
        self.assertLessEqual(len(plan),5)
        self.assertEqual(expand(plan_cfr_fragment(plan, 19, 34)), expand(plan)[19:34])

    def test_sanitized_and_cap(self):
        p = self.plan([dict(at=.32,duration=.02),dict(at=.35,duration=.09),
                       dict(at=.36,duration=.08)], final=.52)
        self.assertEqual(expand(p),list(range(9))+[8]*4)
        self.assertEqual(len(expand(p)),13)

    def test_non_aligned(self):
        p=self.plan([dict(at=.81,duration=.12)],final=4.12)
        self.assertEqual(expand(p),list(range(21))+[20]*3+list(range(21,100)))

    def test_fractional_fps(self):
        fps=Fraction(30000,1001)
        p=self.plan([dict(at=.81,duration=.15)],final=10,fps=fps,n=100)
        self.assertEqual(expand(p),list(range(25))+[24]*4+list(range(25,100)))

    def test_invalid_or_unproved_timeline(self):
        for pts in ([1,2,3],[0,1,3],[0,1],[0,1,2,3]):
            with self.subTest(pts=pts), self.assertRaises(UnsupportedTimeline):
                plan_cfr([], .12, .12, 25, Fraction(1,25), pts, 3)
        for pauses in ([dict(at=float("nan"),duration=.1)],
                       [dict(at=-1,duration=.1)], [dict(at=.1,duration=-1)],
                       [dict(at=.001,duration=.1),dict(at=.025,duration=.1)]):
            with self.subTest(pauses=pauses),self.assertRaises(UnsupportedTimeline):
                self.plan(pauses)

    def test_compact_large(self):
        p=self.plan([dict(at=3600,duration=1)],final=7201,n=180000)
        self.assertEqual(sum(r.count for r in p),180025)
        self.assertEqual(len(p),3)

    def test_audio_graph_has_no_video_and_preserves_audio(self):
        for keep in (False,True):
            for duck in (False,True):
                with self.subTest(keep=keep,duck=duck), tempfile.TemporaryDirectory() as d:
                    args=(d,[dict(at=0,duration=.2),dict(at=.81,duration=.12)],4,4.32,keep,30)
                    full=Path(make_filter_script_for_pauses(*args,audio_stream_index=2,
                              duck_original=duck,video_fps=25)).read_text(encoding="utf-8")
                    audio=Path(make_audio_filter_script_for_pauses(*args,audio_stream_index=2,
                               duck_original=duck)).read_text(encoding="utf-8")
                    self.assertNotIn("[0:V:0]",audio)
                    self.assertNotIn("[vout]",audio)
                    self.assertIn("[aout]",audio)
                    self.assertTrue(all(line in full.split(";\n") for line in audio.split(";\n")))
                    self.assertEqual("[0:2]" in audio,keep)


def plan_cfr_fragment(plan,start,end):
    from videotranslator.recovery.fragment_plan import slice_runs
    return slice_runs(plan,start,end)
