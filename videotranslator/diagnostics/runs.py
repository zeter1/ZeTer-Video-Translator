"""One serialized worker, many files and attempts. No media or UI dependencies."""
from __future__ import annotations

from collections import Counter, deque
import os

from .quality import quality_rows

TERMINAL = {"file_pipeline_finished": "succeeded", "file_pipeline_failed": "failed",
            "file_pipeline_cancelled": "cancelled", "file_pipeline_waiting": "waiting"}
OUTCOMES = {"failed": "Обработка остановлена", "impact": "Повлияло на результат",
            "recovered": "Восстановлено", "warning": "Предупреждение",
            "unknown": "Итог не установлен", "cancelled": "Отмена", "waiting": "Ожидание"}
STATUSES = {"succeeded": "Готово", "failed": "Ошибка", "waiting": "Ожидает перевода",
            "running": "В работе", "cancelled": "Отменено", "missing": "Нет исходника",
            "interrupted": "Прервано", "unknown": "Итог не установлен"}
MAX_RUNS = 2000
MAX_OPEN = 128
ENCODE = {"video_encoder_attempt_failed", "video_encode_timeout", "fragment_timeout",
          "fragment_fallback", "video_output_validation_failed"}
TRANSLATE = {"translation_retry", "translation_provider_response_rejected", "translation_segment_deferred"}
SPEECH = {"tts_segment_failed", "tts_retry", "tts_gtts_retry", "tts_recovery_segment_failed"}


def segment(d):
    return d.get("tts_segment_index", d.get("segment_index"))


def transition(problem, event, d, run):
    """Match positive recovery evidence, not just another success in the same file."""
    kind = problem["event"]
    same_segment = problem["segment_index"] is not None and problem["segment_index"] == segment(d)
    if kind in TRANSLATE and event in ("translation_retry_recovered", "translation_deferred_recovered") and same_segment:
        return "recovered"
    if kind in SPEECH and event == "tts_phrase_quality" and same_segment:
        if d.get("provider") in ("piper", "gtts"):
            return "impact" if kind in ("tts_retry", "tts_gtts_retry") else "unknown"
        return "recovered" if d.get("provider") == "edge_tts" else None
    if kind == "network_storm_started" and event == "network_storm_finished" and (
            problem.get("service") and problem["service"] == d.get("service")):
        return "recovered"
    if kind == "tts_voice_preservation_started" and event == "tts_voice_preservation_recovered":
        return "recovered"
    if kind == "tts_gtts_fallback_enabled" and event == "tts_summary":
        if d.get("gtts_fallback"):
            return "impact"
        if d.get("voice_consistency") == "selected_voice_only":
            return "recovered"
    if event not in TERMINAL and event != "batch_file_finished":
        return None
    if kind in ENCODE and run["status"] == "succeeded" and run.get("validated") and run.get("saved"):
        return "recovered"
    if problem["outcome"] == "unknown" and run["status"] == "failed" and problem["level"] == "error":
        return "failed"
    return problem["outcome"]


def _path_key(value):
    return os.path.normcase(os.path.normpath(str(value))) if value else ""


class RunJournal:
    """Bounded indexes. Only the logger lock owner mutates these values."""
    def __init__(self):
        self.runs = []
        self.latest = {}
        self.current = None
        self.input_key = ""
        self.batch = {}
        self.open = {}
        self.outcomes = {}
        self.resolved = {}
        self.incomplete = set()
        self.trends = {}
        self.slowest = {}
        self.history = deque(maxlen=6)
        self.previous_voice = None
        self.dirty = False
        self.omitted = 0

    def _begin(self, d, sid, seq, stamp):
        key = _path_key(d.get("input_path")) or f"anonymous:{seq}"
        old = self.latest.get(key, {})
        run = dict(run_id=f"{sid}:{seq}", video_id=old.get("video_id") or f"VIDEO_{len(self.latest)+1:03d}",
                   file_index=d.get("file_index"), attempt=old.get("attempt", 0)+1,
                   start_sequence=seq, started_at=stamp, status="running",
                   warnings=0, errors=0, recovered=0, impact=0, quality_flags=0, **self.batch)
        self.runs.append(run)
        if len(self.runs) > MAX_RUNS:
            self.runs.pop(0)
            self.omitted += 1
        self.current, self.input_key = run, key
        self.latest[key] = run
        self.open.clear()
        self.history.clear()
        self.previous_voice = None
        self.dirty = True

    def bind(self, event, d, sid, seq, stamp):
        if event == "batch_started":
            self.batch = {k: d[k] for k in ("task_id", "batch_id") if d.get(k)}
        if event in ("batch_started", "batch_finished", "app_session_finished"):
            if self.current and self.current["status"] == "running":
                self.current.update(status="unknown", last_sequence=seq)
                self.dirty = True
            self.current = None
            if event == "batch_finished":
                self.batch = {}
            return
        if event.startswith(("app_", "desktop_", "ui_", "external_ai_", "previous_session_")):
            return
        run = self.current
        path = _path_key(d.get("input_path"))
        conflict = bool(run and ((path and path != self.input_key) or any(
            d.get(k) and run.get(k) and d[k] != run[k] for k in ("task_id", "batch_id", "file_index"))))
        start = (event == "batch_file_started" or
                 (event == "file_pipeline_started" and (not run or conflict or "pipeline_sequence" in run)) or
                 (event == "batch_file_finished" and (not run or conflict)))
        if start:
            if run and run["status"] == "running":
                run.update(status="unknown", last_sequence=seq-1)
            self._begin(d, sid, seq, stamp)
            run = self.current
        elif not run or conflict or (run["status"] != "running" and event != "batch_file_finished"):
            return
        if event == "file_pipeline_started":
            run["pipeline_sequence"] = seq
        for key in ("run_id", "video_id", "file_index", "task_id", "batch_id"):
            if run.get(key) is not None:
                d.setdefault(key, run[key])

    def observe(self, record, sampled, append, quality):
        event, d = record["event"], record["details"]
        run = self.current if record.get("run_id") else None
        base = {k: record[k] for k in ("schema_version", "session_id", "timestamp", "sequence")}
        if run:
            base.update(run_id=run["run_id"], video_id=run["video_id"])
            if event in TERMINAL or event == "batch_file_finished":
                status = TERMINAL.get(event)
                if event == "batch_file_finished":
                    status = "succeeded" if d.get("success") else {
                        "WAITING_EXTERNAL_TRANSLATION": "waiting", "cancelled": "cancelled",
                        "missing": "missing"}.get(d.get("file_status"), "failed")
                run.update(status=status, last_sequence=record["sequence"], ended_at=record["timestamp"])
                if d.get("elapsed_sec") is not None:
                    run["elapsed_sec"] = d["elapsed_sec"]
                if d.get("resumed_verified_output"):
                    run["resumed_verified"] = True
                self.dirty = True
            elif event in ("video_encoder_attempt_started", "video_output_validation_failed"):
                run["validated"] = False
            elif event == "video_output_validation_passed":
                run["validated"] = True
            elif event == "video_publication" and d.get("phase") == "saved":
                run["saved"] = True
            elif event == "stage_finished":
                stage = str(d.get("stage_number"))
                duration = d.get("elapsed_sec")
                if type(duration) in (float, int) and duration >= 0:
                    run.setdefault("stage_seconds", {})[stage] = duration
                    if duration > self.slowest.get(stage, {}).get("seconds", 0):
                        self.slowest[stage] = dict(seconds=duration, stage=stage, video_id=run["video_id"],
                                                   sequence=record["sequence"], run_id=run["run_id"])
            if event == "tts_summary":
                run["fallback_phrases"] = d.get("gtts_fallback", 0)
            for item in quality_rows(event, d, self.previous_voice):
                if item["kind"] not in ("merged_pause", "review_limit") and not item.get("passed"):
                    run["quality_flags"] += 1
                append("quality.jsonl", {**base, **item})
            if event == "tts_phrase_quality":
                self.previous_voice = d.get("voice")
        step = dict(event=event, sequence=record["sequence"], timestamp=record["timestamp"])
        for k in ("attempt", "stage_number", "segment_index", "tts_segment_index", "phase"):
            if k in d:
                step[k] = d[k]
        if run and self.open and event in TERMINAL.keys() | {
                "translation_retry_recovered", "translation_deferred_recovered", "tts_phrase_quality", "network_storm_finished",
                "tts_voice_preservation_recovered", "tts_summary", "batch_file_finished"}:
            for key, problem in list(self.open.items()):
                outcome = transition(problem, event, d, run)
                if outcome:
                    if outcome in ("recovered", "impact"):
                        run[outcome] += 1
                    sig = problem["signature"]
                    previous = self.resolved.get(sig, {})
                    rank = {"failed": 5, "impact": 4, "unknown": 3, "warning": 2, "recovered": 1}
                    if rank.get(outcome, 0) >= rank.get(previous.get("outcome"), 0):
                        self.resolved[sig] = dict(outcome=outcome, outcome_sequence=record["sequence"],
                                                  outcome_segment=problem["segment_index"])
                    append("incidents.jsonl", {**base, **problem, "outcome": outcome,
                           "resolution_event": event, "file_status": run["status"],
                           "history": list(self.history) + [step]})
                    del self.open[key]
                    if not any(k[0] == sig for k in self.open):
                        result = self.resolved[sig]
                        if sig in self.incomplete and result["outcome"] == "recovered":
                            result = dict(outcome="unknown", outcome_sequence=record["sequence"])
                        self.outcomes[sig] = result
        if record["level"] in ("warning", "error"):
            if run:
                run["errors" if record["level"] == "error" else "warnings"] += 1
            if event == "file_pipeline_cancelled" or d.get("file_status") == "cancelled":
                outcome = "cancelled"
            elif event in ("file_pipeline_failed", "worker_thread_crashed", "application_startup_failed") or (
                    event == "batch_file_finished" and run and run["status"] in ("failed", "missing")):
                outcome = "failed"
            elif event == "tts_voice_consistency_repair_finished" and d.get("remaining_gtts"):
                outcome = "impact"
                if run:
                    run["impact"] += 1
            else:
                outcome = "unknown" if record["level"] == "error" or event in TRANSLATE | SPEECH | ENCODE else "warning"
            sig = record["diagnostic"]["signature"]
            fingerprint = record["diagnostic"]["fingerprint"]
            if fingerprint in self.trends or len(self.trends) < 500:
                trend = self.trends.setdefault(fingerprint, dict(fingerprint=fingerprint, event=event,
                    first_sequence=record["sequence"], count=0, attempts=0, last_run_id=None))
                trend["count"] += 1
                trend["last_sequence"] = record["sequence"]
                if run and trend["last_run_id"] != run["run_id"]:
                    trend["attempts"] += 1
                    trend["last_run_id"] = run["run_id"]
            if run:
                frames = (d.get("exception") or {}).get("source_frames") or []
                point = dict(event=event, sequence=record["sequence"], stage=d.get("stage"),
                             fingerprint=fingerprint, source=frames[-1] if frames else d.get("source_location"),
                             exception_type=(d.get("exception") or {}).get("type"),
                             error_code=d.get("winerror") or d.get("errno") or d.get("return_code"))
                if record["level"] == "error":
                    run.setdefault("first_error", point)
                run.setdefault("first_problem", point)
                self.dirty = True
            self.outcomes[sig] = dict(outcome=outcome, outcome_sequence=record["sequence"])
            index = segment(d)
            key = (sig, str(index))
            problem = dict(signature=sig, fingerprint=fingerprint, event=event, level=record["level"], segment_index=index,
                           first_sequence=record["sequence"], outcome=outcome, service=d.get("service"))
            if run and run["status"] == "running" and outcome in ("unknown", "warning"):
                if key not in self.open and len(self.open) >= MAX_OPEN:
                    omitted = next(iter(self.open))
                    self.incomplete.add(omitted[0])
                    del self.open[omitted]
                    quality["incident_tracking_overflow"] = quality.get("incident_tracking_overflow", 0)+1
                    quality["integrity"] = "degraded"
                problem = self.open.setdefault(key, problem)
            if sampled or (run and problem["first_sequence"] == record["sequence"]):
                append("incidents.jsonl", {**base, **problem, "history": list(self.history) + [step] if run else [step]})
        if run and (record["level"] != "info" or event in TERMINAL or
                    event.startswith(("stage_", "file_pipeline_", "batch_file_", "video_encoder_", "video_output_",
                                      "network_storm_", "translation_retry", "tts_recovery_", "video_publication"))):
            self.history.append(step)
        if event == "batch_file_finished" or (event in TERMINAL and run and "file_index" not in d and not self.batch):
            self.current = None

    def snapshot(self):
        return {"runs": self.runs, "omitted_runs": self.omitted, "attempts": len(self.runs) + self.omitted,
                "repeated": sorted((t for t in self.trends.values() if t["count"] > 1),
                                   key=lambda t: -t["count"])[:10],
                "slowest": sorted(self.slowest.values(), key=lambda t: -t["seconds"])[:5],
                "videos": len(self.latest), "totals": dict(Counter(r["status"] for r in self.latest.values()))}


def run_report(summary):
    files = summary.get("file_results")
    if not files:
        return []
    totals = files["totals"]
    lines = ["", "## Итоги за сеанс", "",
             f"Видео — {files['videos']}. Попыток — {files['attempts']}. " +
             " · ".join(f"{STATUSES.get(k, k)} — {v}" for k, v in totals.items()),
             "", "| Видео | Попытка | Результат | Ошибок | Предупреждений | Восстановлено | Изменён результат | Проверить участков | События |",
             "|---|---:|---|---:|---:|---:|---:|---:|---|"]
    for row in files["recent"]:
        lines.append(f"| {row['video_id']} | {row['attempt']} | {STATUSES[row['status']]} | {row['errors']} | "
                     f"{row['warnings']} | {row['recovered']} | {row['impact']} | {row['quality_flags']} | "
                     f"{row['start_sequence']}–{row.get('last_sequence', '…')} |")
    lines += ["", "Итог учитывает последнюю попытку каждого видео. В таблице показаны до 25 последних попыток.",
              "См. `files_summary.json`, историю в `incidents.jsonl` и метки времени исходника в `quality.jsonl`."]
    for row in files["recent"]:
        if row["status"] not in ("failed", "missing", "unknown"):
            continue
        point = row.get("first_error") or row.get("first_problem")
        if point:
            src = point.get("source") or {}
            lines += [f"- {row['video_id']}, попытка {row['attempt']}. Первое событие уровня ошибки или предупреждения "
                      f"№{point['sequence']} — {point['event']}. Место записи или кадр исключения "
                      f"{src.get('file', 'не определено')} {src.get('function', '')} {src.get('line', '')}. "
                      "Причину проверьте по цепочке исключений и событиям этой попытки."]
    if files["repeated"]:
        lines += ["", "### Повторяющиеся проблемы", ""]
        for item in files["repeated"]:
            lines.append(f"- {item['event']} — {item['count']} раз, в попытках обработки — {item['attempts']}. "
                         f"События №{item['first_sequence']} и №{item['last_sequence']}.")
    if files["slowest"]:
        lines += ["", "### Где ушло время", "", "Максимальное измеренное время каждого этапа за сеанс."]
        for item in files["slowest"]:
            lines.append(f"- Этап {item['stage']} — {item['seconds']} с. {item['video_id']}, событие №{item['sequence']}.")
    return lines
