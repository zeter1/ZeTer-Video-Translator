"""Mixer control contract: no network, models, real media or publication."""
import subprocess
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
                 mock.patch.object(final_video, "run_subprocess", side_effect=[
                     subprocess.CompletedProcess([], 0, "", ""), final_video.CancelledError()
                 ]) as runner:
                # The strict source-decode stage succeeds. Cancel only at encode;
                # the original mixer graph assertions still exercise production code.
                options = {} if requested is None else {"duck_original": requested}
                with self.assertRaises(final_video.CancelledError):
                    final_video.assemble_final_video(
                        "ffmpeg", "ffprobe", "source.mp4", "voice.wav",
                        str(Path(directory) / "out.mp4"), directory, 4.0, keep, volume,
                        pause_plan=[{"at": 2.0, "duration": 0.5}] if pause else [],
                        diagnostic=lambda event, **details: diagnostics.append((event, details)),
                        **options)
                self.assertEqual(runner.call_count, 2)
                decode_cmd, encode_cmd = (call.args[0] for call in runner.call_args_list)
                self.assertIn("-xerror", decode_cmd)
                self.assertIn("0:V:0", decode_cmd)
                self.assertEqual(decode_cmd[-3:], ["-f", "null", "-"])
                self.assertNotIn("-xerror", encode_cmd)
                if pause:
                    self.assertIs(script.call_args.kwargs["duck_original"], expected)
                else:
                    graph = encode_cmd[encode_cmd.index("-filter_complex") + 1]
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


class MixerSettingsRoutingTests(unittest.TestCase):
    def test_strict_opt_in_normalization(self):
        from videotranslator.config import normalize_audio_settings

        self.assertNotIn("duck_original", normalize_audio_settings())
        for value in (None, 0, 1, "true", "false", [], {}):
            with self.subTest(value=value):
                self.assertNotIn("duck_original", normalize_audio_settings({"duck_original": value}))
        for value in (True, False):
            with self.subTest(value=value):
                settings = normalize_audio_settings({"duck_original": value, "extension": "preserved"})
                self.assertIs(settings["duck_original"], value)
                self.assertEqual(settings["extension"], "preserved")
                self.assertEqual(normalize_audio_settings(settings), settings)

    def test_legacy_facade_receives_new_keyword_only_for_explicit_opt_in(self):
        import video_translator as vt
        from videotranslator.config import normalize_audio_settings
        from videotranslator.pipeline import process

        def legacy_export(source, *, audio_stream_index):
            return (source, audio_stream_index)

        with mock.patch.object(vt, "assemble_final_video", side_effect=legacy_export) as export:
            for settings in ({}, {"duck_original": None}, {"duck_original": "false"}):
                with self.subTest(settings=settings):
                    self.assertEqual(process._assemble_with_mixer_settings(
                        normalize_audio_settings(settings), "source", audio_stream_index=2), ("source", 2))
                    export.assert_called_with("source", audio_stream_index=2)

        with mock.patch.object(vt, "assemble_final_video", return_value="out") as export:
            for value in (True, False):
                with self.subTest(value=value):
                    self.assertEqual(process._assemble_with_mixer_settings(
                        normalize_audio_settings({"duck_original": value}),
                        "source", audio_stream_index=2), "out")
                    export.assert_called_with("source", audio_stream_index=2, duck_original=value)


if __name__ == "__main__":
    unittest.main()
