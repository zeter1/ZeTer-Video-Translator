"""Single writer. Observer reads a detached snapshot without touching Tk or logger locks."""
from __future__ import annotations

import time

from .assembly import _numbers
from .runs import TERMINAL

_ADVANCE = {
    "video_encode_progress": ("frame", "encoded_seconds", "output_size"),
    "translation_progress": ("processed",), "whisper_chunk_quality": ("chunk",),
    "tts_preparation_progress": ("completed",),
    "whisper_model_download_progress": ("bytes_received",), "tts_phrase_quality": ("tts_segment_index",),
}
_BOUNDARY = {"file_pipeline_started", "stage_started", "video_encoder_attempt_started",
             "video_publication", "video_output_validation_started", "video_reports_started",
             "manual_review_wait_started", "manual_review_wait_finished"}


class ProgressProbe:
    def __init__(self):
        self.snapshot = None

    def observe(self, record):
        event, d = record["event"], record["details"]
        if event in TERMINAL or event in ("batch_file_started", "batch_file_finished", "batch_finished", "app_session_finished"):
            self.snapshot = None
            return
        if not record.get("run_id"):
            return
        if event not in _ADVANCE and event not in _BOUNDARY and event not in (
                "stage_finished", "video_output_validation_passed", "activity_heartbeat"):
            return
        now = time.monotonic()
        old = self.snapshot
        reset = not old or old["run_id"] != record["run_id"] or event in _BOUNDARY
        state = (dict(run_id=record["run_id"], since=now, operation=event,
                      operation_sequence=record["sequence"]) if reset else dict(old))
        if old and old["run_id"] == record["run_id"] and old.get("last_success"):
            state["last_success"] = old["last_success"]
        if event in ("stage_finished", "video_output_validation_passed"):
            state.update(last_success=dict(event=event, stage_number=d.get("stage_number"),
                         timestamp=record["timestamp"]), since=now, operation=event)
        if event != "activity_heartbeat":
            state["operation"] = d.get("phase") or event
        elif d.get("operation"):
            state["waiting_for"] = str(d["operation"])[:100]
        if d.get("stage"):
            state["stage"] = d["stage"]
        if event in _ADVANCE:
            for k, v in _numbers(d, *_ADVANCE[event]).items():
                if v > state.get(k, 0):
                    state.update(since=now, advanced_at=record["timestamp"])
                state[k] = max(state.get(k, 0), v)
        if event.startswith("video_encode"):
            state["process"] = "ffmpeg"
        state.update(sequence=record["sequence"], observed_at=record["timestamp"])
        self.snapshot = state

    def sample(self):
        state = self.snapshot
        if not state:
            return None
        row = dict(state)
        age = max(0, time.monotonic()-row.pop("since"))
        row["seconds_without_observed_progress"] = round(age, 2)
        if age >= 30:
            row["interpretation"] = ("waiting_for_user" if row.get("operation") == "manual_review_wait_started"
                                     else "no_observed_advance_cause_unknown")
        return row
