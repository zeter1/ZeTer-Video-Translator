"""Per-file assembly evidence. No paths, transcript, command lines or translated text."""
from __future__ import annotations

import math


def _numbers(source, *keys):
    return {k: source[k] for k in keys if isinstance(source.get(k), (int, float))
            and math.isfinite(source[k])}


def _timing(timing):
    result = _numbers(timing, "format_duration", "format_start_time")
    for kind in ("audio", "video"):
        stream = timing.get(kind) or {}
        info = _numbers(stream, "index", "start_time", "duration", "fps", "width", "height")
        if "start_time" in info and "duration" in info:
            info["end_sec"] = round(info["start_time"] + info["duration"], 6)
        result[kind] = info
    if all("end_sec" in result[k] for k in ("audio", "video")):
        result["audio_minus_video_end_sec"] = round(result["audio"]["end_sec"] - result["video"]["end_sec"], 6)
    return result


_PHASES = {
    "stage_started": "stage", "tts_phrase_quality": "tts", "final_video_timing_expectation": "prepare",
    "video_encoder_attempt_started": "encode", "video_encode_progress": "encode",
    "video_output_validation_started": "validate", "video_output_validation_passed": "validated",
    "video_output_validation_failed": "validate", "video_reports_started": "reports",
    "fragment_probe_started": "probe_frames", "fragment_path_selected": "fragments",
    "fragment_finalizing": "finalize_fragments", "fragment_fallback": "fallback",
}
_TERMINAL = {"file_pipeline_finished": "finished", "file_pipeline_failed": "failed",
             "file_pipeline_cancelled": "cancelled", "file_pipeline_waiting": "waiting"}
_PUBLISH = {"preparing", "track", "srt", "publish", "verify_saved", "saved"}


def update_assembly(summary, record):
    """Called under the logger lock, including for events omitted by JSONL sampling."""
    event, d = record["event"], record["details"]
    seq, now = record["sequence"], record["timestamp"]
    if event == "file_pipeline_started":
        history = summary.setdefault("assemblies", [])
        settings = d.get("settings") or {}
        item = {"start_sequence": seq, "started": now, "phase": "start", "status": "running",
                "run_id": record.get("run_id"), "video_id": d.get("video_id"),
                "file_index": (summary.get("batch") or {}).get("current_index"),
                "attempts": [], "stages_sec": {}, "reuse_translation": bool(settings.get("reuse_translation"))}
        for key, choices in (("result_mode", ("orig", "dub", "both")), ("subtitle_format", ("burn", "track", "srt"))):
            if settings.get(key) in choices:
                item[key] = settings[key]
        item.update(_numbers(settings.get("audio") or {}, "speech_speed_limit"))
        history.append(item)
        del history[:-8]
        return
    history = summary.get("assemblies")
    if not history or history[-1]["status"] != "running":
        return
    item = history[-1]
    if event not in _TERMINAL and not event.startswith(("stage_", "video_", "fragment_", "tts_phrase_",
                                                         "tts_summary", "final_video_", "source_video_", "voice_checkpoint_restored")):
        return
    item.update(last_sequence=seq, updated=now, last_event=event)
    item.update(_numbers(d, "stage_number", "temp_free_bytes", "destination_free_bytes"))
    if event in _PHASES:
        item["phase"] = _PHASES[event]
    if event in _TERMINAL:
        item.update(status=_TERMINAL[event], **_numbers(d, "elapsed_sec"))
        if event == "file_pipeline_failed":
            item["exception_type"] = (d.get("exception") or {}).get("type")
            summary["last_failed_assembly"] = item
        return
    if event == "voice_checkpoint_restored":
        item["voice_restored"] = True
    if event == "stage_finished":
        item["stages_sec"][str(d.get("stage_number"))] = d.get("elapsed_sec")
        item["last_completed_stage"] = d.get("stage_number")
        if d.get("stage_number") == 1:
            item.update(_numbers(d, "media_duration_sec", "audio_stream_index"))
        if d.get("stage_number") == 4:
            item["voice_timeline"] = _numbers(d, "final_duration_sec", "pause_count")
            if not item.get("max_speech_speed"):
                item["max_speech_speed"] = (d.get("tts") or {}).get("max_actual_speed")
    if event == "tts_phrase_quality":
        item["last_phrase"] = _numbers(d, "tts_segment_index", "speed", "effective_speed_limit",
                                       "base_duration_sec", "final_duration_sec", "pause_extra_sec")
        if "speed" in item["last_phrase"] and d["speed"] > item.get("max_speech_speed", 0):
            item["max_speech_speed"] = d["speed"]
            item["fastest_phrase"] = d.get("tts_segment_index")
    if event == "tts_summary":
        item["speech"] = _numbers(d, "created", "failed", "accelerated_phrases", "max_actual_speed", "cache_hits")
    if event == "final_video_timing_expectation":
        item["source_streams"] = _timing(d.get("source_timing") or {})
        item["expected"] = _numbers(d, "source_media_duration_sec", "expected_video_duration_sec",
                                    "expected_audio_duration_sec", "effective_video_pause_sec", "pause_count",
                                    "pause_total_sec", "pause_frame_quantization_delta_sec", "output_duration_limit_sec")
    if event.startswith("fragment_"):
        item.setdefault("fragments", {}).update(event=event, phase=d.get("phase"),
                                               **_numbers(d, "index", "fragments", "reused", "frames"))
    attempts = item["attempts"]
    if event in ("video_encoder_attempt_started", "fragment_path_selected"):
        attempts.append({"sequence": seq, "encoder": d.get("encoder_name") or d.get("encoder"),
                         **_numbers(d, "attempt", "attempts_total", "timeout_sec")})
        del attempts[:-6]
    if event.startswith(("video_encode", "video_output_validation")):
        if not attempts:
            attempts.append({"sequence": seq})
        attempt = attempts[-1]
        attempt.update(last_event=event, **_numbers(d, "return_code", "elapsed_sec", "timeout_sec"))
        if event == "video_encode_timeout":
            attempt["timeout"] = dict(failure_kind=d.get("failure_kind"), **_numbers(
                d, "elapsed_sec", "stalled_sec", "near_end", "frame", "encoded_seconds", "output_size", "fragment_index"))
        if event == "video_encode_progress":
            progress = _numbers(d, "encoded_seconds", "frame", "output_size", "processing_percent", "encode_percent")
            prev = attempt.get("progress", {})
            if any(progress.get(k, 0) > prev.get(k, 0) for k in ("encoded_seconds", "frame", "output_size")):
                attempt["advanced_at"] = now
            try:
                speed = float(str(d.get("speed")).strip().rstrip("x"))
                if math.isfinite(speed) and speed >= 0:
                    progress["encode_speed_x"] = speed
            except ValueError:
                pass
            attempt["progress"] = {**prev, **progress}
        if event in ("video_output_validation_failed", "video_output_validation_passed"):
            check = d.get("validation") or {}
            attempt["validation"] = {
                "passed": event.endswith("_passed"), "reason": check.get("reason"),
                "measured": _timing(check.get("timing") or {}),
                "checks": [{"stream": c.get("stream"), **_numbers(c, "expected_start", "expected_duration",
                            "actual_start", "actual_duration", "end_delta_sec", "tolerance", "start_tolerance")}
                           for c in (check.get("checks") or [])[:2] if isinstance(c, dict)],
            }
    if event in ("video_publication", "video_publication_failed") and d.get("phase") in _PUBLISH:
        item["phase"] = d["phase"]
        item["publication"] = {"phase": d["phase"], "error_type": d.get("error_type"),
                               "candidate_retained": d.get("candidate_retained"),
                               **_numbers(d, "errno", "winerror", "candidate_bytes")}
    if event in ("video_output_validation_passed", "video_encoder_selected", "stage_finished") or (
            event == "video_publication" and d.get("phase") == "saved"):
        item["last_success"] = d.get("phase") or event
    if event.endswith(("_failed", "_timeout")) or record["level"] == "error":
        item["last_incident"] = {"event": event, "sequence": seq, "phase": item["phase"]}


_TITLES = {
    "start": "подготовка", "stage": "обработка", "tts": "озвучка", "prepare": "расчёт длительности",
    "encode": "запись видео", "validate": "проверка дорожек", "validated": "дорожки проверены",
    "probe_frames": "проверка кадров", "fragments": "сборка по частям", "finalize_fragments": "объединение частей",
    "fallback": "смена способа сборки", "preparing": "подготовка папки результата", "track": "добавление субтитров",
    "srt": "запись SRT", "publish": "сохранение файла", "verify_saved": "проверка сохранённого файла",
    "saved": "файл сохранён", "reports": "запись отчётов", "waiting": "ожидание перевода",
    "failed": "ошибка", "finished": "готово", "cancelled": "отменено", "running": "в работе",
    "video_output_validation_passed": "проверены дорожки", "video_encoder_selected": "кодирование завершено",
    "stage_finished": "этап завершён",
}


def assembly_report(summary):
    history = summary.get("assemblies") or []
    failed = summary.get("last_failed_assembly")
    lines = []
    for title, item in (("Последняя обработка", history[-1] if history else None), ("Последний сбой", failed)):
        if not item or (title == "Последняя обработка" and item == failed):
            continue
        last_step = item.get("last_success")
        lines += ["", "## " + title, "",
                  f"- Файл №{item.get('file_index') or '—'}, события {item['start_sequence']}–{item.get('last_sequence', '…')}. "
                  f"Статус — {_TITLES[item['status']]}. Этап {item.get('stage_number', '—')} — {_TITLES.get(item['phase'], item['phase'])}. "
                  f"Последний успешный шаг — {_TITLES.get(last_step, '—')}."]
        if item.get("exception_type"):
            lines.append(f"- Тип ошибки — {item['exception_type']}.")
        if item.get("voice_restored"):
            lines.append("- Озвучка восстановлена из контрольной точки.")
        expected = item.get("expected")
        if expected:
            lines.append(f"- Расчёт: видео {expected.get('expected_video_duration_sec')} с, звук "
                         f"{expected.get('expected_audio_duration_sec')} с. Пауз {expected.get('pause_count')}, "
                         f"добавлено к видео {expected.get('effective_video_pause_sec')} с.")
        if item.get("max_speech_speed"):
            lines.append(f"- Максимальное ускорение речи {item['max_speech_speed']}×, "
                         f"реплика {item.get('fastest_phrase')}. Лимит {item.get('speech_speed_limit', '—')}×.")
        for a in item["attempts"]:
            p = a.get("progress", {})
            lines.append(f"- Запись видео ({a.get('encoder') or 'FFmpeg'}): {p.get('encoded_seconds', '—')} с, "
                         f"кадр {p.get('frame', '—')}, скорость записи {p.get('encode_speed_x', '—')}×. "
                         f"Код выхода {a.get('return_code', '—')}. Последнее продвижение {a.get('advanced_at', '—')}.")
            if timeout := a.get("timeout"):
                lines.append(f"  - Истёк лимит {a.get('timeout_sec')} с. Причина — {timeout.get('failure_kind')}. "
                             f"Без продвижения {timeout.get('stalled_sec')} с.")
            if v := a.get("validation"):
                m = v["measured"]
                lines.append(f"  - Проверка {v['reason']}. Конец видео {m['video'].get('end_sec', '—')} с, "
                             f"звука {m['audio'].get('end_sec', '—')} с. Звук минус видео "
                             f"{m.get('audio_minus_video_end_sec', '—')} с.")
        if pub := item.get("publication"):
            lines.append(f"- Сохранение {pub['phase']}. Размер {pub.get('candidate_bytes', '—')} байт, "
                         f"свободно {item.get('destination_free_bytes', '—')} байт. "
                         f"Ошибка {pub.get('error_type') or '—'}, код {pub.get('winerror', pub.get('errno', '—'))}.")
        if last := item.get("last_incident"):
            lines.append(f"- Последний инцидент {last['event']} на шаге {last['phase']}, событие №{last['sequence']}. "
                         "Подробности ищите по номеру события в problems.jsonl.")
    return lines
