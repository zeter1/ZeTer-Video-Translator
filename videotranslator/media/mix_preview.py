"""Task-scoped neutral audio preview and immutable mix review."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import math
import os
import shutil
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


class MixTaskSnapshot:
    """Persist choices in the durable file entry, never in the shared VT5 root."""

    def __init__(self, task_id, file_index, entry, save):
        if not task_id or type(file_index) is not int or file_index < 1:
            raise ValueError("invalid persistent mix owner")
        self.task_id, self.file_index = task_id, file_index
        self.entry, self._save = entry, save

    def _binding(self, plan, proof):
        from videotranslator.recovery.stages import _digest
        timeline = plan.contract()
        for key in ("voice_identity", "keep_original", "original_volume_pct",
                    "voice_volume_pct", "requested_ducking", "effective_ducking"):
            timeline.pop(key)
        # Recovered WAV may have a different path/inode; the verified VT5
        # manifest and content hash bind its bytes instead.
        return _digest([1, self.task_id, self.file_index, timeline, proof])

    def restore(self, plan, proof):
        from videotranslator.recovery.stages import _digest
        try:
            envelope = self.entry["accepted_mix"]
            payload = envelope["payload"]
            if envelope["hash"] != _digest(payload) or payload["binding"] != self._binding(plan, proof):
                return None
            choices = payload["choices"]
            if (set(choices) != {"keep_original", "original_volume_pct", "voice_volume_pct", "requested_ducking"}
                    or type(choices["keep_original"]) is not bool
                    or type(choices["original_volume_pct"]) is not int
                    or not 0 <= choices["original_volume_pct"] <= 100
                    or type(choices["voice_volume_pct"]) is not int
                    or not 50 <= choices["voice_volume_pct"] <= 150
                    or (choices["requested_ducking"] is not None and type(choices["requested_ducking"]) is not bool)
                    or (choices["keep_original"] and plan.audio_stream_index is None)):
                return None
            return dict(choices)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    def commit(self, plan, proof):
        from videotranslator.recovery.stages import _digest
        choices = {key: getattr(plan, key) for key in
                   ("keep_original", "original_volume_pct", "voice_volume_pct", "requested_ducking")}
        payload = {"binding": self._binding(plan, proof), "choices": choices}
        previous = self.entry.get("accepted_mix")
        self.entry["accepted_mix"] = {"payload": payload, "hash": _digest(payload)}
        try:
            if self._save() is not True:
                raise OSError("accepted mix was not durably committed")
        except Exception:
            if previous is None:
                self.entry.pop("accepted_mix", None)
            else:
                self.entry["accepted_mix"] = previous
            raise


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
        self._worker = None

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
            if "keep_original" in changes and type(changes["keep_original"]) is not bool:
                raise ValueError("invalid mix switch")
            if ("requested_ducking" in changes and changes["requested_ducking"] is not None
                    and type(changes["requested_ducking"]) is not bool):
                raise ValueError("invalid ducking switch")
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
            # Monitoring the same choices must preserve the accepted-plan identity;
            # the worker independently cancels and tickets superseded renders.
            if candidate == self._plan:
                return self._generation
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

    def worker(self, task_id):
        with self._lock:
            self._check(task_id)
            if self._worker is None:
                self._worker = LatestOnlyPreviewWorker(self)
            return self._worker

    def close(self):
        with self._lock:
            self._closed = True
            self._cancel.set()
            worker = self._worker
            self._worker = None
        if worker is not None:
            worker.close()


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
    """Render continuous timeline, validate AAC or Tk-compatible PCM, then publish."""
    _check_cancel(cancel_event)
    if mode not in ("mix", "original", "voice") or not isinstance(plan, NeutralMixPlan):
        raise ValueError("invalid preview mode or plan")
    plan.assert_current(source, voice)
    output = Path(output)
    suffix = output.suffix.lower()
    if (suffix not in (".m4a", ".wav") or output.resolve() in
            (Path(source).resolve(), Path(voice).resolve())):
        raise ValueError("invalid audio preview destination")
    render_plan = plan
    if mode == "voice":
        render_plan = replace(plan, keep_original=False, effective_ducking=False)
    elif mode == "original":
        render_plan = _MonitorPlan(replace(
            plan, keep_original=plan.audio_stream_index is not None,
            effective_ducking=False))
    if suffix == ".wav":
        # Windows MCI waveaudio supports RIFF PCM. Bound disk use and reject
        # files beyond the 32-bit RIFF limit instead of creating corrupt audio.
        required = math.ceil(plan.final_duration * SAMPLE_RATE * 4) + 4096
        if required >= 2**31 or shutil.disk_usage(output.parent).free < required + 64 * 1024**2:
            raise OSError("PCM preview exceeds supported size or free disk space")
    fd, candidate = tempfile.mkstemp(prefix=".mix-preview-", suffix=suffix,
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
            codec_args = (["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
                          if suffix == ".m4a" else ["-c:a", "pcm_s16le"])
            cmd = [ffmpeg, "-nostdin", "-v", "error", "-y",
                   "-i", str(source), "-i", str(voice), *graph_args,
                   "-map", "[aout]", "-vn", *codec_args,
                   "-ar", str(SAMPLE_RATE), "-ac", "2",
                   "-t", f"{plan.final_duration:.3f}",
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
        expected_codec = "aac" if suffix == ".m4a" else "pcm_s16le"
        if (stream.get("codec_type") != "audio" or stream.get("codec_name") != expected_codec
                or stream.get("channels") != 2 or int(stream.get("sample_rate", 0)) != SAMPLE_RATE
                or not math.isfinite(duration) or abs(duration - plan.final_duration) > 0.04):
            raise ValueError("invalid audio preview timeline or format")
        plan.assert_current(source, voice)
        _check_cancel(cancel_event)
        os.replace(candidate, output)
        # Cancellation may arrive during the atomic rename itself. This output is
        # owned by the render ticket; never return it as a completed preview.
        try:
            _check_cancel(cancel_event)
        except CancelledError:
            output.unlink(missing_ok=True)
            raise
        return str(output)
    finally:
        if os.path.exists(candidate):
            os.remove(candidate)



@dataclass(frozen=True)
class PreviewResult:
    ticket: int
    generation: int
    mode: str
    path: str | None = None
    error: str | None = None


class LatestOnlyPreviewWorker:
    """One running FFmpeg and at most one replaceable pending request.

    The caller must stop playback and revoke the previous media handle before
    requesting another result. Only the current ticket may be handed to the UI.
    """

    def __init__(self, session, renderer=render_audio_preview):
        if session.render_context is None:
            raise ValueError("preview renderer context unavailable")
        self.session = session
        self.renderer = renderer
        self.ffmpeg, self.ffprobe, self.source, self.voice, temp_dir = session.render_context
        self.directory = Path(tempfile.mkdtemp(prefix="mix-preview-task-", dir=temp_dir))
        self._condition = threading.Condition()
        self._ticket = 0
        self._pending = None
        self._active = None
        self._result = None
        self._closed = False
        self._cleanup_lock = threading.Lock()
        self._thread = threading.Thread(target=self._work_and_cleanup, name="mix-preview", daemon=True)
        self._thread.start()

    def _discard_result(self):
        if self._result is not None and self._result.path is not None:
            Path(self._result.path).unlink(missing_ok=True)
        self._result = None

    def request(self, task_id, mode="mix", *, playback_format="m4a"):
        if playback_format not in ("m4a", "wav"):
            raise ValueError("invalid preview format")
        if mode not in ("mix", "voice", "original"):
            raise ValueError("invalid preview mode")
        generation, plan, parent = self.session.snapshot(task_id)
        with self._condition:
            if self._closed or not self.session.is_current(task_id, generation):
                raise ValueError("inactive preview request")
            self._discard_result()
            if self._active is not None:
                self._active.set()
            if self._pending is not None:
                self._pending[-1].set()
            self._ticket += 1
            self._pending = (self._ticket, generation, plan, mode, playback_format, _RenderCancellation(parent))
            self._condition.notify()
            return self._ticket

    def poll(self, task_id, ticket):
        if task_id != self.session.task_id:
            raise ValueError("invalid preview task")
        with self._condition:
            result = self._result
            if (self._closed or result is None or ticket != self._ticket
                    or result.ticket != ticket
                    or not self.session.is_current(task_id, result.generation)):
                return None
            return result

    def _cleanup_directory(self):
        with self._cleanup_lock:
            if self.directory.exists():
                shutil.rmtree(self.directory)

    def _work_and_cleanup(self):
        try:
            self._work()
        finally:
            # Even a renderer that outlives close's bounded join owns its files
            # until it actually exits. Never delete underneath a live renderer.
            self._cleanup_directory()

    def _work(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._pending is not None)
                if self._closed:
                    return
                ticket, generation, plan, mode, playback_format, stop = self._pending
                self._pending = None
                self._active = stop
            output = self.directory / f"preview-{ticket}.{playback_format}"
            result = None
            try:
                self.renderer(self.ffmpeg, self.ffprobe, self.source, self.voice,
                              str(output), str(self.directory), plan,
                              mode=mode, cancel_event=stop)
                result = PreviewResult(ticket, generation, mode, path=str(output))
            except CancelledError:
                pass
            except Exception as exc:
                result = PreviewResult(ticket, generation, mode,
                                       error=f"{type(exc).__name__}: {exc}")
            with self._condition:
                self._active = None
                current = (not self._closed and not stop.is_set() and ticket == self._ticket
                           and self.session.is_current(self.session.task_id, generation))
                if current and result is not None and result.path is not None:
                    self._result = result
                else:
                    try:
                        output.unlink(missing_ok=True)
                    except OSError as exc:
                        # Keep a visible failure instead of silently publishing stale audio.
                        if current:
                            result = PreviewResult(ticket, generation, mode, error=str(exc))
                    if current and result is not None:
                        self._result = result
                self._condition.notify_all()

    def close(self):
        with self._condition:
            self._closed = True
            if self._active is not None:
                self._active.set()
            if self._pending is not None:
                self._pending[-1].set()
                self._pending = None
            self._condition.notify_all()
        # The renderer uses cancellable subprocesses and a bounded FFmpeg help probe.
        self._thread.join(timeout=45)
        if self._thread.is_alive():
            raise RuntimeError("preview worker did not stop; render directory preserved")
        self._cleanup_directory()
