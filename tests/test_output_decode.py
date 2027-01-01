import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from videotranslator.core.cancel import CancelledError
from videotranslator.media import final_video
from videotranslator.sync.pause import distribute_long_pause, pause_frame_counts


class DecodeTests(unittest.TestCase):
    def test_strict_decode_rejects_errors_even_with_zero_exit(self):
        for code, stderr, valid in ((0, "", True), (1, "invalid packet", False), (0, "invalid frame", False)):
            with self.subTest(code=code, stderr=stderr):
                with mock.patch.object(final_video, "run_subprocess", return_value=subprocess.CompletedProcess(
                        [], code, "", stderr)) as run:
                    result = final_video.verify_decoded_media("ffmpeg", "file.mp4", 2, audio_map="0:a:0")
                self.assertEqual(result["valid"], valid)
                command = run.call_args.args[0]
                self.assertIn("-xerror", command)
                self.assertIn("0:V:0", command)
                self.assertIn("0:a:0", command)
                self.assertEqual(run.call_args.kwargs["max_capture_bytes"], 65536)

    def test_cancellation_and_timeout(self):
        with mock.patch.object(final_video, "run_subprocess", side_effect=CancelledError()):
            with self.assertRaises(CancelledError):
                final_video.verify_decoded_media("ffmpeg", "file.mp4", 2)
        with mock.patch.object(final_video, "run_subprocess", side_effect=subprocess.TimeoutExpired("ffmpeg", 2)):
            self.assertEqual(final_video.verify_decoded_media("ffmpeg", "file.mp4", 2)["reason"], "decode_timeout")

    @unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS") == "1", "Opt-in FFmpeg")
    def test_real_truncated_faststart_video(self):
        ffmpeg = shutil.which("ffmpeg")
        self.assertTrue(ffmpeg)
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory) / "good.mp4"
            broken = Path(directory) / "broken.mp4"
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=25:d=3",
                            "-f", "lavfi", "-i", "sine=frequency=997:duration=3",
                            "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(good)],
                           check=True, capture_output=True, timeout=30)
            data = good.read_bytes()
            broken.write_bytes(data[:len(data)*2//3])
            self.assertTrue(final_video.verify_decoded_media(ffmpeg, good, 3, audio_map="0:a:0")["valid"])
            self.assertFalse(final_video.verify_decoded_media(ffmpeg, broken, 3, audio_map="0:a:0")["valid"])

    def test_pause_distribution_preserves_timing(self):
        pauses = distribute_long_pause(8., 3., 12, 6.)
        self.assertGreater(len(pauses), 1)
        self.assertAlmostEqual(sum(p["duration"] for p in pauses), 3.)
        self.assertEqual(pauses[-1]["at"], 8.)
        self.assertTrue(all(6. < p["at"] <= 8. for p in pauses))
        self.assertEqual(sum(pause_frame_counts(pauses, 25.)), 75)
        self.assertEqual(len(distribute_long_pause(8., 3., 12, 7.8)), 1)
        self.assertEqual(len(distribute_long_pause(8., .5, 12, 6.)), 1)
