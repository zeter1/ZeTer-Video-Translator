"""Compact Pause Sync frame planning for a verified zero-origin CFR source.

No media probing or rendering here: caller must supply all presentation PTS
in stream timebase order, and must still prove encoder/concat compatibility.
Unsupported timelines must use the existing assembler.
"""
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, isfinite

from videotranslator.sync.pause import sanitize_pause_plan, pause_frame_counts


class UnsupportedTimeline(ValueError):
    """The fragment path cannot establish equivalent timing."""


@dataclass(frozen=True)
class FrameRun:
    source_start: int
    count: int
    step: int  # 1 = consecutive source frames, 0 = freeze frame


def _half_up(value):
    return int(value + Fraction(1, 2))


def plan_cfr(pauses, video_dur, final_dur, fps, time_base, pts, frame_count):
    """Return O(pause count) runs; reject unproved or incompatible timelines.

    PTS is an iterable of exact integer presentation timestamps, not DTS,
    avg_frame_rate alone, or a sample of frames. No frame list is retained.
    """
    try:
        rate, tb = Fraction(fps), Fraction(time_base)
        duration, final = float(video_dur), float(final_dur)
        if not (rate > 0 and tb > 0 and isfinite(duration) and
                isfinite(final) and duration > 0 and final > 0):
            raise ValueError("invalid timeline")
        if type(frame_count) is not int or frame_count <= 0:
            raise ValueError("invalid frame count")
        # A non-integral step in the stream timebase is not yet supported.
        step = 1 / (rate * tb)
        if step.denominator != 1:
            raise ValueError("nonintegral CFR timestamps")
        # Reject source/video duration skew beyond the printed timestamp precision.
        if abs(Fraction(str(duration)) - frame_count / rate) > Fraction(1, 1000000):
            raise ValueError("source duration skew")
        observed = 0
        for i, stamp in enumerate(pts):
            if type(stamp) is not int or i >= frame_count or stamp != i * step:
                raise ValueError("nonzero origin, VFR or missing timestamp")
            observed += 1
        if observed != frame_count:
            raise ValueError("incomplete timestamp proof")
        pauses = list(pauses or ())
        for item in pauses:
            at, d = float(item["at"]), float(item["duration"])
            if not (isfinite(at) and isfinite(d) and 0 <= at <= duration and d >= 0):
                raise ValueError("invalid pause")
        cleaned = sanitize_pause_plan(pauses, duration)
    except (TypeError, ValueError, KeyError, ZeroDivisionError, OverflowError) as exc:
        raise UnsupportedTimeline(str(exc)) from exc

    # Match the existing assembler's -t millisecond formatting.
    cap = ceil(Fraction(f"{final:.3f}") * rate)
    if cap <= 0:
        raise UnsupportedTimeline("empty output")
    runs, cursor = [], 0
    for p, repeats in zip(cleaned, pause_frame_counts(cleaned, rate)):
        at = p["at"]
        # trim uses six decimal seconds, rescaled to input ticks.
        tick = _half_up(Fraction(f"{at:.6f}") / tb)
        boundary = min(frame_count, ceil(Fraction(tick, 1) / step))
        if not repeats:
            continue
        if at == 0:
            runs.append(FrameRun(0, repeats, 0))
            continue
        if boundary <= cursor:
            raise UnsupportedTimeline("empty pause branch")
        runs.append(FrameRun(cursor, boundary-cursor, 1))
        runs.append(FrameRun(boundary-1, repeats, 0))
        cursor = boundary
    if cursor < frame_count:
        runs.append(FrameRun(cursor, frame_count-cursor, 1))
    return slice_runs(tuple(runs), 0, min(cap, sum(r.count for r in runs)))


def slice_runs(runs, start, end):
    """Slice output frame interval without expanding individual frames."""
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        raise ValueError("invalid output interval")
    result, offset = [], 0
    for run in runs:
        left, right = max(start, offset), min(end, offset+run.count)
        if left < right:
            result.append(FrameRun(run.source_start+(left-offset)*run.step,
                                   right-left, run.step))
        offset += run.count
        if offset >= end:
            return tuple(result)
    raise ValueError("interval exceeds output")
