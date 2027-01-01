"""Immutable neutral-v1 audio render contract shared by export and future preview."""
from __future__ import annotations

from dataclasses import dataclass, asdict
import math
from pathlib import Path
import wave

from videotranslator.config import SAMPLE_RATE, normalize_audio_settings
from videotranslator.media.audio import neutral_voice_gain_filter, build_original_voice_mix_tail
from videotranslator.recovery.stages import _identity, _check_audio
from videotranslator.sync.pause import sanitize_pause_plan, pause_frame_counts


def validate_neutral_voice(path, duration):
    """Reject invalid or incomplete neutral PCM before any graph is built."""
    path = Path(path)
    try:
        _check_audio(path, duration, neutral_version=1)
        with wave.open(str(path), "rb") as wav:
            # Timeline synthesis rounds to milliseconds; allow that rounding only.
            if abs(wav.getnframes() / wav.getframerate() - duration) > 0.002:
                raise ValueError("incomplete neutral voice timeline")
    except (OSError, EOFError, wave.Error) as exc:
        raise ValueError("invalid neutral voice WAV") from exc


@dataclass(frozen=True)
class NeutralMixPlan:
    source_identity: tuple
    voice_identity: tuple
    audio_stream_index: int | None
    audio_start: float | None
    audio_offset: float | None
    video_duration: float
    final_duration: float
    pauses: tuple
    fps: float | None
    pause_frames: tuple
    keep_original: bool
    original_volume_pct: int
    voice_volume_pct: int
    requested_ducking: bool | None
    effective_ducking: bool
    voice_artifact_version: int = 1
    graph_version: int = 1

    def pause_plan(self):
        return [{"at": at, "duration": duration, "segments": list(segments)}
                for at, duration, segments in self.pauses]

    def contract(self):
        return asdict(self)

    def fragment_contract(self):
        """Portable render key; FragmentStore separately hashes the master WAV.

        Keep the full identity for live assert_current checks. Only the
        checkpoint key omits the intermediate voice's location/inode.
        """
        contract = self.contract()
        del contract["voice_identity"]
        contract["voice_binding"] = "fragment-master-sha256-v1"
        return contract

    def voice_filter(self):
        return neutral_voice_gain_filter(self.voice_volume_pct)

    def assert_current(self, source, voice):
        if (tuple(_identity(Path(source))) != self.source_identity or
                tuple(_identity(Path(voice))) != self.voice_identity):
            raise ValueError("mix plan source or voice changed")


def build_neutral_mix_plan(source, voice, *, timing, audio_stream_index, video_duration,
                           final_duration, pauses, keep_original, original_volume_pct,
                           voice_volume_pct, requested_ducking, effective_ducking):
    video_duration, final_duration = float(video_duration), float(final_duration)
    if not all(math.isfinite(x) and x > 0 for x in (video_duration, final_duration)):
        raise ValueError("invalid mix timeline")
    validate_neutral_voice(voice, final_duration)
    audio = timing.get("audio") or {}
    if keep_original and not audio:
        raise ValueError("selected original audio stream unavailable")
    if audio_stream_index is not None and audio.get("index") != audio_stream_index:
        raise ValueError("selected original audio stream mismatch")
    selected = audio.get("index")
    start = audio.get("start_time")
    offset = None if start is None else float(start) - float(timing.get("format_start_time", 0.0))
    fps = (timing.get("video") or {}).get("fps")
    sanitized = sanitize_pause_plan(pauses, video_duration)
    frozen_pauses = tuple((float(p["at"]), float(p["duration"]),
                           tuple(int(x) for x in p.get("segments", ()))) for p in sanitized)
    if abs(video_duration + sum(p[1] for p in frozen_pauses) - final_duration) > 0.002:
        raise ValueError("mix pause timeline duration mismatch")
    return NeutralMixPlan(
        tuple(_identity(Path(source))), tuple(_identity(Path(voice))), selected,
        start, offset, video_duration, final_duration, frozen_pauses, fps,
        tuple(pause_frame_counts(sanitized, fps)) if fps else (),
        bool(keep_original), max(0, min(100, int(original_volume_pct))),
        normalize_audio_settings({"voice_volume_pct": voice_volume_pct})["voice_volume_pct"],
        requested_ducking, bool(effective_ducking),
    )



def ordinary_audio_graph(original_audio, keep_original, orig_vol_pct, voice_filter, duck_original):
    """One continuous ordinary audio graph shared by preview and export."""
    if keep_original:
        original_volume = max(0.0, min(1.0, float(orig_vol_pct) / 100.0))
        filter_complex = (
            f"{original_audio}volume={original_volume:.4f},"
            f"aresample={SAMPLE_RATE}:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo[orig];"
            f"[1:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"{voice_filter}[ru];"
            + build_original_voice_mix_tail(
                "[orig]", "[ru]", duck_original=duck_original, label_prefix="final_duck"
            )
        )
    else:
        filter_complex = (
            f"[1:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"{voice_filter}[aout]"
        )
    return filter_complex
