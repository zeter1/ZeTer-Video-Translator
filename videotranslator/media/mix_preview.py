"""Task-scoped neutral audio preview and immutable mix review."""
from __future__ import annotations

from dataclasses import replace
import json
import math
import os
from pathlib import Path
import tempfile
import threading

from videotranslator.config import SAMPLE_RATE, voice_artifact_version
from videotranslator.core.cancel import CancelledError
from videotranslator.media.mix_plan import NeutralMixPlan, ordinary_audio_graph
from videotranslator.media.process import filter_script_args, run_subprocess
from videotranslator.sync.pause import make_audio_filter_script_for_pauses


def should_review_mix(settings, callback):
    return (voice_artifact_version(settings) == 1 and
            settings.get("auto_ru") is not True and callable(callback))


class _RenderCancellation:
    def __init__(self, parent):
        self._event = threading.Event()
        self._parent = parent

    def set(self):
        self._event.set()

    def is_set(self):
        return self._event.is_set() or (
            self._parent is not None and self._parent.is_set())


class MixPreviewSession:
    """Serialize revisions; accepted plan remains exactly the reviewed object."""

    def __init__(self, task_id, plan, *, cancel_event=None, resolve_ducking=None, render_context=None):
        if not task_id or not isinstance(plan, NeutralMixPlan):
            raise ValueError("invalid preview task or plan")
        self.task_id = task_id
        self._plan = plan
        self._parent_cancel = cancel_event
        self._resolve_ducking = resolve_ducking
        self.render_context = render_context
        self._cancel = _RenderCancellation(cancel_event)
        self._lock = threading.RLock()
        self._generation = 0
        self._closed = False
        self._accepted = None

    def _check(self, task_id):
        if task_id != self.task_id or self._closed or (
                self._parent_cancel is not None and self._parent_cancel.is_set()):
            raise ValueError("inactive preview task")

    def snapshot(self, task_id):
        with self._lock:
            self._check(task_id)
            return self._generation, self._plan, self._cancel

    def revise(self, task_id, **changes):
        with self._lock:
            self._check(task_id)
            if self._accepted is not None:
                raise ValueError("preview plan already accepted")
            allowed = {"keep_original", "original_volume_pct", "voice_volume_pct",
                       "requested_ducking"}
            if not set(changes) <= allowed:
                raise ValueError("only mix controls may be revised")
            for key, low, high in (("original_volume_pct", 0, 100),
                                   ("voice_volume_pct", 50, 150)):
                if key in changes:
                    value = changes[key]
                    if type(value) is not int or not low <= value <= high:
                        raise ValueError("invalid mix volume")
            for key in ("keep_original", "requested_ducking"):
                if key in changes and type(changes[key]) is not bool:
                    raise ValueError("invalid mix switch")
            candidate = replace(self._plan, **changes)
            if candidate.keep_original and candidate.audio_stream_index is None:
                raise ValueError("original audio stream unavailable")
            if not candidate.keep_original or candidate.original_volume_pct == 0 or candidate.requested_ducking is False:
                effective = False
            elif self._resolve_ducking is not None:
                effective = bool(self._resolve_ducking(candidate))
            elif candidate.requested_ducking == self._plan.requested_ducking:
                effective = self._plan.effective_ducking
            else:
                raise ValueError("ducking capability has not been resolved")
            candidate = replace(candidate, effective_ducking=effective)
            self._cancel.set()
            self._generation += 1
            self._cancel = _RenderCancellation(self._parent_cancel)
            self._plan = candidate
            return self._generation

    def accept(self, task_id, generation):
        with self._lock:
            self._check(task_id)
            if generation != self._generation:
                raise ValueError("stale preview generation")
            self._accepted = self._plan
            return self._accepted

    def accepted(self, task_id, plan):
        with self._lock:
            self._check(task_id)
            return plan is not None and plan is self._accepted

    def is_current(self, task_id, generation):
        with self._lock:
            return (task_id == self.task_id and not self._closed and
                    generation == self._generation and not self._cancel.is_set())

    def close(self):
        with self._lock:
            self._closed = True
            self._cancel.set()


class _MonitorPlan:
    """Read-only view: mute voice without changing the saved gain or timeline."""
    def __init__(self, plan):
        self._plan = plan

    def __getattr__(self, name):
        return getattr(self._plan, name)

    def voice_filter(self):
        return self._plan.voice_filter() + ",volume=0"


def _check_cancel(event):
    if event is not None and event.is_set():
        raise CancelledError()


def render_audio_preview(ffmpeg, ffprobe, source, voice, output, temp_dir, plan,
                         *, mode="mix", cancel_event=None):
    """Render continuous timeline, validate AAC, then atomically publish."""
    _check_cancel(cancel_event)
    if mode not in ("mix", "original", "voice") or not isinstance(plan, NeutralMixPlan):
        raise ValueError("invalid preview mode or plan")
    plan.assert_current(source, voice)
    output = Path(output)
    if (output.suffix.lower() != ".m4a" or output.resolve() in
            (Path(source).resolve(), Path(voice).resolve())):
        raise ValueError("invalid audio preview destination")
    render_plan = plan
    if mode == "voice":
        render_plan = replace(plan, keep_original=False, effective_ducking=False)
    elif mode == "original":
        render_plan = _MonitorPlan(replace(
            plan, keep_original=plan.audio_stream_index is not None,
            effective_ducking=False))
    fd, candidate = tempfile.mkstemp(prefix=".mix-preview-", suffix=".m4a",
                                     dir=output.parent)
    os.close(fd)
    try:
        with tempfile.TemporaryDirectory(prefix="mix-graph-", dir=temp_dir) as graph_dir:
            if plan.pauses:
                script = make_audio_filter_script_for_pauses(
                    graph_dir, plan.pause_plan(), plan.video_duration,
                    plan.final_duration, render_plan.keep_original,
                    plan.original_volume_pct, mix_plan=render_plan)
                graph_args = filter_script_args(ffmpeg, script)
            else:
                audio = (f"[0:{plan.audio_stream_index}]"
                         if plan.audio_stream_index is not None else "[0:a:0]")
                graph_args = ["-filter_complex", ordinary_audio_graph(
                    audio, render_plan.keep_original, render_plan.original_volume_pct,
                    render_plan.voice_filter(), render_plan.effective_ducking)]
            cmd = [ffmpeg, "-nostdin", "-v", "error", "-y",
                   "-i", str(source), "-i", str(voice), *graph_args,
                   "-map", "[aout]", "-vn", "-c:a", "aac", "-b:a", "192k",
                   "-ar", str(SAMPLE_RATE), "-ac", "2",
                   "-t", f"{plan.final_duration:.3f}", "-movflags", "+faststart",
                   candidate]
            result = run_subprocess(cmd, timeout=max(120, min(28800, int(plan.final_duration * 2 + 120))),
                                    cancel_event=cancel_event)
            if result.returncode:
                raise RuntimeError("audio preview FFmpeg failed: " + (result.stderr or "")[-1000:])
        _check_cancel(cancel_event)
        result = run_subprocess(
            [ffprobe, "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,channels,sample_rate,duration",
             "-of", "json", candidate], timeout=30, cancel_event=cancel_event)
        if result.returncode:
            raise ValueError("audio preview probe failed")
        streams = json.loads(result.stdout).get("streams", [])
        if len(streams) != 1:
            raise ValueError("invalid preview stream count")
        stream = streams[0]
        duration = float(stream.get("duration", 0))
        if (stream.get("codec_type") != "audio" or stream.get("codec_name") != "aac"
                or stream.get("channels") != 2 or int(stream.get("sample_rate", 0)) != SAMPLE_RATE
                or not math.isfinite(duration) or abs(duration - plan.final_duration) > 0.04):
            raise ValueError("invalid audio preview timeline or format")
        plan.assert_current(source, voice)
        _check_cancel(cancel_event)
        os.replace(candidate, output)
        return str(output)
    finally:
        if os.path.exists(candidate):
            os.remove(candidate)
