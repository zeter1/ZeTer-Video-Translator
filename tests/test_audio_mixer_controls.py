"""Mixer control contract: no network, models, real media or publication."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from videotranslator.media import final_video


class AudioMixerControlTests(unittest.TestCase):
    def _check(self, *, pause, available, requested, expected, keep=True, volume=60):
        timing = {"format_duration": 4.0,
                  "video": {"duration": 4.0, "start_time": 0.0, "fps": 25.0}}
        diagnostics = []
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(final_video, "probe_media_timing", return_value=timing), \
                 mock.patch.object(final_video, "ffmpeg_has_filter", return_value=available), \
                 mock.patch.object(final_video, "make_filter_script_for_pauses", return_value="filter.txt") as script, \
                 mock.patch.object(final_video, "filter_script_args", return_value=["-filter_complex_script", "filter.txt"]), \
                 mock.patch.object(final_video, "final_video_encoder_attempts", return_value=[("test", ["-c:v", "libx264"])]), \
                 mock.patch.object(final_video, "run_subprocess", side_effect=final_video.CancelledError()) as runner:
                # Cancel at the first FFmpeg invocation: no output can be published.
                options = {} if requested is None else {"duck_original": requested}
                with self.assertRaises(final_video.CancelledError):
                    final_video.assemble_final_video(
                        "ffmpeg", "ffprobe", "source.mp4", "voice.wav",
                        str(Path(directory) / "out.mp4"), directory, 4.0, keep, volume,
                        pause_plan=[{"at": 2.0, "duration": 0.5}] if pause else [],
                        diagnostic=lambda event, **details: diagnostics.append((event, details)),
                        **options)
                runner.assert_called_once()
                if pause:
                    self.assertIs(script.call_args.kwargs["duck_original"], expected)
                else:
                    cmd = runner.call_args.args[0]
                    graph = cmd[cmd.index("-filter_complex") + 1]
                    self.assertEqual("sidechaincompress=" in graph, expected)
                if keep:
                    event = next(d for name, d in diagnostics if name == "original_audio_mix_mode")
                    self.assertEqual(event["mode"], "adaptive_ducking" if expected else "fixed_background_mix")
                self.assertFalse((Path(directory) / "out.mp4").exists())

    def test_explicit_off_and_on_for_both_export_paths(self):
        for pause in (False, True):
            for requested in (False, True):
                with self.subTest(pause=pause, requested=requested):
                    self._check(pause=pause, available=True, requested=requested, expected=requested)

    def test_requested_ducking_falls_back_if_filter_missing(self):
        for pause in (False, True):
            with self.subTest(pause=pause):
                self._check(pause=pause, available=False, requested=True, expected=False)

    def test_legacy_auto_and_disabled_original_are_preserved(self):
        for pause in (False, True):
            with self.subTest(pause=pause):
                self._check(pause=pause, available=True, requested=None, expected=True)
                self._check(pause=pause, available=True, requested=True, expected=False, keep=False)
                self._check(pause=pause, available=True, requested=True, expected=False, volume=0)


if __name__ == "__main__":
    unittest.main()
