"""Video-only Pause Sync fragment renderer and exact CFR validation.

No publication or persistent storage here. The assembler owns the audio,
attempt identity, recovery lifecycle, and final output validation.
"""
from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
import re
import time

from videotranslator.media.process import filter_script_args, run_subprocess
from videotranslator.core.cancel import CancelledError
from videotranslator.recovery.fragment_plan import UnsupportedTimeline

MAX_FRAMES = 1_000_000
MAX_METADATA_BYTES = 256 * 1024
MAX_FRAME_PROBE_BYTES = 64 * 1024 * 1024
RATES = (Fraction(25), Fraction(30000, 1001))
FIELDS = ("codec_name", "profile", "pix_fmt", "width", "height", "time_base",
          "extradata_hash", "sample_aspect_ratio", "color_range", "color_space",
          "color_transfer", "color_primaries", "field_order", "chroma_location", "level")
COLOR_FIELDS = ("color_range", "color_space", "color_transfer", "color_primaries", "chroma_location")
SOURCE_FIELDS = FIELDS + ("index", "avg_frame_rate", "r_frame_rate", "start_pts",
                          "duration_ts", "nb_frames")


@dataclass(frozen=True)
class VideoIndex:
    stream_index: int
    rate: Fraction
    time_base: Fraction
    step: int
    count: int
    keys: tuple
    width: int
    height: int
    color: tuple = ()


def _color(value):
    return None if value in (None, "unknown", "unspecified", "reserved") else value


def _frame_format_matches(frame, stream):
    return (frame.get("interlaced_frame") == 0 and frame.get("repeat_pict") == 0
            and all(frame.get(field) == stream.get(field) for field in ("width", "height", "pix_fmt"))
            and frame.get("sample_aspect_ratio") in (None, "1:1")
            and all(_color(frame.get(field)) == _color(stream.get(field))
                    for field in COLOR_FIELDS if field in frame or field in stream))


def _source_header(stream):
    """Reject unproved timelines before requesting a full decode."""
    try:
        rate = Fraction(stream["avg_frame_rate"])
        tb = Fraction(stream["time_base"])
        step = 1 / (rate * tb)
        count = int(stream["nb_frames"])
        if (rate not in RATES or rate != Fraction(stream["r_frame_rate"])
                or tb <= 0 or step.denominator != 1
                or not 1 <= count <= MAX_FRAMES
                or int(stream["start_pts"]) != 0
                or int(stream["duration_ts"]) != count * step
                or stream["codec_name"] != "h264"
                or stream["pix_fmt"] != "yuv420p"
                or stream.get("field_order", "progressive") not in ("progressive", "unknown")
                or stream.get("sample_aspect_ratio") not in ("1:1", None)
                or _color(stream.get("color_range")) not in (None, "tv")
                or _color(stream.get("color_transfer")) in ("smpte2084", "arib-std-b67")
                or not stream.get("extradata_hash")
                or stream.get("side_data_list") or (stream.get("tags") or {}).get("rotate")
                or not 1 <= int(stream["width"]) <= 4096
                or not 1 <= int(stream["height"]) <= 2160):
            raise ValueError("unproved source stream contract")
        return rate, tb, int(step), count
    except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError) as exc:
        raise UnsupportedTimeline(str(exc)) from exc


def frame_index(stream, frames):
    rate, tb, step, count = _source_header(stream)
    try:
        if len(frames) != count:
            raise ValueError("incomplete frame list")
        keys = []
        for i, frame in enumerate(frames):
            if (type(frame.get("pts")) is not int or frame["pts"] != i * step
                    or not _frame_format_matches(frame, stream)):
                raise ValueError("non-CFR or incomplete presentation PTS")
            if frame.get("key_frame") == 1:
                keys.append(i)
        if not keys or keys[0] != 0:
            raise ValueError("missing first seek anchor")
        return VideoIndex(int(stream["index"]), rate, tb, int(step), count,
                          tuple(keys), int(stream["width"]), int(stream["height"]),
                          tuple((key, _color(stream.get(key))) for key in COLOR_FIELDS))
    except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError) as exc:
        raise UnsupportedTimeline(str(exc)) from exc


def _probe(ffprobe, path, *, frames, timeout, cancel_event=None, runner=run_subprocess, expected_count=None):
    deadline = time.monotonic() + timeout
    entries = "stream=" + ",".join(SOURCE_FIELDS) + ":stream_side_data=side_data_type:stream_tags=rotate"
    if frames:
        entries += ":frame=pts,key_frame,interlaced_frame,repeat_pict,width,height,pix_fmt,sample_aspect_ratio," + ",".join(COLOR_FIELDS)
    cmd = [ffprobe, "-v", "error", "-err_detect", "explode", "-select_streams", "V:0",
           "-show_streams", "-show_data_hash", "sha256", "-show_entries", entries]
    if frames:
        cmd.insert(cmd.index("-show_entries"), "-show_frames")
    limit = MAX_METADATA_BYTES
    if frames:
        if type(expected_count) is not int or not 1 <= expected_count <= MAX_FRAMES:
            raise ValueError("frame count outside probe budget")
        # Compact JSON has one bounded record per frame. Never trust nb_frames
        # as a substitute for actually limiting stdout/stderr while decoding.
        limit = min(MAX_FRAME_PROBE_BYTES, MAX_METADATA_BYTES + 512 * expected_count)
    result = runner(cmd + ["-of", "json=compact=1", str(path)], timeout=timeout,
                    cancel_event=cancel_event, max_capture_bytes=limit)
    if result.returncode or result.stderr.strip():
        raise ValueError("video probe/decode failed: " + result.stderr[-500:])
    # The injected runner contract is also checked; reject oversize output
    # instead of parsing it. Bound object count to avoid JSON amplification.
    if len(result.stdout.encode("utf-8")) + len(result.stderr.encode("utf-8")) > limit:
        raise ValueError("video probe capture limit exceeded")
    objects = 0
    def bounded_object(value):
        nonlocal objects
        objects += 1
        if objects % 1024 == 0:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            if time.monotonic() >= deadline:
                raise TimeoutError("video probe parse deadline expired")
        if objects > (expected_count or 0) + 128:
            raise ValueError("video probe object budget exceeded")
        return value
    data = json.loads(result.stdout, object_hook=bounded_object)
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    if time.monotonic() >= deadline:
        raise TimeoutError("video probe parse deadline expired")
    if len(data.get("streams", [])) != 1:
        raise ValueError("missing selected video")
    return data["streams"][0], data.get("frames", [])


class _FrameStream:
    """Check all display timestamps in order. Retain seek anchors only."""
    def __init__(self, stream, count, step):
        self.stream, self.count, self.step = stream, count, step
        self.pending = b""
        self.seen = self.total = 0
        self.keys = []

    def __call__(self, chunk):
        self.total += len(chunk)
        if self.total > MAX_METADATA_BYTES + 1024 * self.count:
            raise ValueError("frame byte budget exceeded")
        rows = (self.pending + chunk).split(b"\n")
        self.pending = rows.pop()
        if len(self.pending) > 8192:
            raise ValueError("oversized frame record")
        for raw in rows:
            if len(raw) > 8192:
                raise ValueError("oversized frame record")
            if not raw.strip() or raw.startswith(b"side_data|"):
                continue
            if not raw.startswith(b"frame|") or self.seen >= self.count:
                raise ValueError("invalid or extra frame record")
            fields = {}
            for part in raw.rstrip().decode("utf-8").split("|")[1:]:
                if part == "side_data":
                    break
                key, sep, value = part.partition("=")
                if sep:
                    if key in fields:
                        raise ValueError("duplicate frame attribute")
                    fields[key] = value
            # Compact ffprobe may use N/A for fields omitted by JSON.
            if fields.get("sample_aspect_ratio") == "N/A":
                fields.pop("sample_aspect_ratio")
            for key in ("pts", "key_frame", "width", "height", "repeat_pict", "interlaced_frame"):
                fields[key] = int(fields[key])
            if (fields["pts"] != self.seen * self.step or fields["key_frame"] not in (0, 1)
                    or not _frame_format_matches(fields, self.stream)):
                raise ValueError("non-CFR or mismatched decoded frame")
            if fields["key_frame"]:
                self.keys.append(self.seen)
            self.seen += 1

    def finish(self):
        if self.pending.strip() or self.seen != self.count or not self.keys or self.keys[0] != 0:
            raise ValueError("incomplete frame stream or missing seek anchor")
        return tuple(self.keys)


def _stream_frames(ffprobe, path, stream, count, step, deadline, cancel_event, runner):
    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("frame validation deadline expired")
        return seconds

    checker = _FrameStream(stream, count, step)
    fields = "pts,key_frame,interlaced_frame,repeat_pict,width,height,pix_fmt,sample_aspect_ratio,"
    cmd = [ffprobe, "-v", "error", "-err_detect", "explode", "-select_streams", "V:0",
           "-show_frames", "-show_entries", "frame=" + fields + ",".join(COLOR_FIELDS),
           "-of", "compact=p=1:nk=0", str(path)]
    result = runner(cmd, timeout=remaining(), cancel_event=cancel_event,
                    max_capture_bytes=MAX_METADATA_BYTES, consume_stdout=checker)
    if result.returncode or result.stderr.strip():
        raise ValueError("streaming frame probe failed")
    keys = checker.finish()
    after, _ = _probe(ffprobe, path, frames=False, timeout=remaining(),
                      cancel_event=cancel_event, runner=runner)
    if stream != after:
        raise ValueError("metadata changed during frame validation")
    return keys


def probe_index(ffprobe, path, *, timeout=180, cancel_event=None, runner=run_subprocess):
    try:
        deadline = time.monotonic() + timeout
        stream, _ = _probe(ffprobe, path, frames=False, timeout=timeout,
                           cancel_event=cancel_event, runner=runner)
        rate, tb, step, count = _source_header(stream)
        if count > 8192:
            keys = _stream_frames(ffprobe, path, stream, count, step, deadline, cancel_event, runner)
            return VideoIndex(int(stream["index"]), rate, tb, step, count, keys,
                              int(stream["width"]), int(stream["height"]),
                              tuple((k, _color(stream.get(k))) for k in COLOR_FIELDS))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("source frame probe deadline expired")
        full, frames = _probe(ffprobe, path, frames=True, timeout=remaining,
                              cancel_event=cancel_event, runner=runner, expected_count=count)
        if stream != full:
            raise ValueError("source metadata changed during probe")
        return frame_index(full, frames)
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise UnsupportedTimeline(str(exc)) from exc


def render_command(ffmpeg, source, output, script, index, runs, encoder_args):
    if not runs or any(r.count <= 0 or r.step not in (0, 1)
                       or r.source_start < 0
                       or r.source_start + (r.count if r.step else 1) > index.count
                       for r in runs):
        raise ValueError("invalid render runs")
    first = min(r.source_start for r in runs)
    key = index.keys[bisect_right(index.keys, first) - 1]
    us = int(key * index.step * index.time_base * 1000000)
    seek = f"{us // 1000000}.{us % 1000000:06d}"
    lines, labels = [], []
    for i, run in enumerate(runs):
        a = run.source_start * index.step
        b = a + index.step * (run.count if run.step else 1)
        pad = f",tpad=stop_mode=clone:stop={run.count-1}" if not run.step and run.count > 1 else ""
        label = f"[v{i}]"
        labels.append(label)
        lines.append(f"[0:{index.stream_index}]trim=start_pts={a}:end_pts={b},setpts=PTS-STARTPTS,fps={index.rate}{pad}{label}")
    lines.append("".join(labels) + (f"concat=n={len(labels)}:v=1:a=0" if len(labels)>1 else "null") + "[v]")
    lines.append(f"[v]settb=1/{index.rate.numerator},setpts=N*{index.rate.denominator}[out]")
    cmd = [ffmpeg, "-v", "error", "-xerror", "-nostdin", "-y", "-filter_complex_threads", "1",
           "-copyts", "-ss", seek, "-noaccurate_seek", "-err_detect", "explode", "-i", str(source),
           *filter_script_args(ffmpeg, script), "-map", "[out]", "-an", *encoder_args,
           "-r", str(index.rate), "-fps_mode", "cfr", "-video_track_timescale",
           str(index.rate.numerator), "-movie_timescale", str(index.rate.numerator), "-frames:v", str(sum(r.count for r in runs)), str(output)]
    return cmd, ";".join(lines)


def validate_frames(stream, frames, rate, count, expected=None):
    if (count <= 0 or len(frames) != count or stream.get("codec_name") != "h264"
            or stream.get("pix_fmt") != "yuv420p" or not stream.get("extradata_hash")
            or stream.get("sample_aspect_ratio") not in (None, "1:1")
            or Fraction(stream["time_base"]) != Fraction(1, rate.numerator)
            or frames[0].get("key_frame") != 1
            or int(stream.get("start_pts", -1)) != 0
            or int(stream.get("duration_ts", -1)) != count * rate.denominator
            or any(type(f.get("pts")) is not int or f["pts"] != i * rate.denominator
                   or not _frame_format_matches(f, stream) for i, f in enumerate(frames))):
        raise ValueError(f"invalid decoded fragment timeline or stream: count={len(frames)}/{count}, start={stream.get('start_pts')}, duration={stream.get('duration_ts')}/{count*rate.denominator}, timebase={stream.get('time_base')}")
    fingerprint = {key: stream.get(key) for key in FIELDS}
    if expected is not None and fingerprint != expected:
        raise ValueError("incompatible fragment stream fingerprint")
    return fingerprint


def validate_video(ffprobe, path, rate, count, expected=None, *, timeout=180,
                   cancel_event=None, runner=run_subprocess):
    if count > 8192:
        if count > MAX_FRAMES:
            raise ValueError("candidate frame count outside probe budget")
        deadline = time.monotonic() + timeout
        stream, _ = _probe(ffprobe, path, frames=False, timeout=timeout,
                           cancel_event=cancel_event, runner=runner)
        if (stream.get("codec_name") != "h264" or stream.get("pix_fmt") != "yuv420p"
                or stream.get("sample_aspect_ratio") not in (None, "1:1")
                or not stream.get("extradata_hash")
                or Fraction(stream["time_base"]) != Fraction(1, rate.numerator)
                or int(stream["start_pts"]) != 0 or int(stream["duration_ts"]) != count * rate.denominator):
            raise ValueError("invalid candidate stream timing")
        fingerprint = {key: stream.get(key) for key in FIELDS}
        if expected is not None and fingerprint != expected:
            raise ValueError("incompatible fragment stream fingerprint")
        _stream_frames(ffprobe, path, stream, count, rate.denominator, deadline, cancel_event, runner)
        return fingerprint
    stream, frames = _probe(ffprobe, path, frames=True, timeout=timeout,
                            cancel_event=cancel_event, runner=runner, expected_count=count)
    return validate_frames(stream, frames, rate, count, expected)


def concat_manifest(parts, rate):
    """Use differences of cumulative microsecond boundaries, not per-part rounding."""
    if not parts or rate <= 0:
        raise ValueError("empty concat")
    parent = Path(parts[0][0]).parent
    elapsed = previous = 0
    lines = ["ffconcat version 1.0"]
    names = set()
    for path, count in parts:
        path = Path(path)
        if (path.parent != parent or not re.fullmatch(r"[A-Za-z0-9_-]+[.]mp4", path.name)
                or path.name in names or type(count) is not int or count <= 0):
            raise ValueError("unsafe concat part")
        names.add(path.name)
        elapsed += count
        boundary = int(Fraction(elapsed * 1000000, 1) / rate + Fraction(1, 2))
        duration = boundary - previous
        previous = boundary
        lines.extend((f"file '{path.name}'", f"duration {duration//1000000}.{duration%1000000:06d}"))
    return "\n".join(lines) + "\n"
