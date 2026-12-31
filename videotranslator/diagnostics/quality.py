"""Time-coded review hints only. Never copy speech, translations or prompts."""
from __future__ import annotations

from .assembly import _numbers, _timing

MAX_SPANS = 150


def span(kind, index, row):
    return {"kind": kind, "segment_index": index, **_numbers(row, "start", "end")}


def translation_flags(rows):
    flags = []
    total = 0
    previous = ""
    for i, row in enumerate(rows, 1):
        source = " ".join(str(row.get("source") or "").casefold().split())
        text = " ".join(str(row.get("translated") or "").casefold().split())
        kind = None
        if source and not text:
            kind = "translation_missing"
        elif text and text == previous:
            kind = "adjacent_translation_repeat"
        elif source and source == text and any(c.isalpha() for c in source):
            kind = "unchanged_translation"
        if kind:
            total += 1
            if len(flags) < MAX_SPANS:
                flags.append(span(kind, i, row))
        previous = text
    return {"review_spans": flags, "review_total": total, "review_omitted": total-len(flags)}


def quality_rows(event, d, previous_voice):
    if event in ("whisper_quality_summary", "translation_quality"):
        for row in d.get("review_spans", []):
            yield span(row["kind"], row["segment_index"], row)
        if d.get("review_omitted"):
            yield {"kind": "review_limit", "stage": event, "omitted": d["review_omitted"]}
    elif event in ("tts_phrase_quality", "tts_phrase_missing"):
        metrics = _numbers(d, "speed", "effective_speed_limit", "pause_extra_sec")
        kinds = []
        if event == "tts_phrase_missing":
            kinds.append("speech_missing")
        if previous_voice and d.get("voice") and previous_voice != d["voice"]:
            kinds.append("voice_changed")
        if d.get("spectral_change_hint"):
            kinds.append("spectral_change_hint")
        if metrics.get("speed", 0) > (metrics.get("effective_speed_limit") or 1.25) + .001:
            kinds.append("speech_speed_over_limit")
        if metrics.get("pause_extra_sec", 0) >= 2:
            kinds.append("long_pause")
        if kinds:
            yield {"kind": "speech", "flags": kinds, "segment_index": d.get("tts_segment_index"),
                   "start": d.get("original_start_sec"), "end": d.get("original_end_sec"), **metrics}
    elif event == "pause_sync_quality_summary":
        for pause in d.get("top_pause_segments") or []:
            yield {"kind": "merged_pause", "segments": pause.get("segments"),
                   "at_sec": pause.get("at_sec"), "duration_sec": pause.get("duration_sec")}
    elif event in ("video_output_validation_passed", "video_output_validation_failed"):
        validation = d.get("validation") or {}
        timing = _timing(validation.get("timing") or {})
        delta = timing.get("audio_minus_video_end_sec")
        if delta is not None or event.endswith("_failed"):
            yield {"kind": "stream_timing", "passed": event.endswith("_passed"),
                   "audio_minus_video_end_sec": delta,
                   "checks": [{"stream": c.get("stream"), **_numbers(c, "end_delta_sec", "tolerance")}
                              for c in (validation.get("checks") or [])[:2] if isinstance(c, dict)]}
