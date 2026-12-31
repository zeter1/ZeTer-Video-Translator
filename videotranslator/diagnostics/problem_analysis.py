"""Method owner for ProblemLogger: _problem_family, _event_signature, _record_artifact_error_locked, _compact_exception_evidence, _compact_problem_context, _remediation_playbooks, _compact_repeat_record, _issue_card, _build_codex_analysis_locked."""

from __future__ import annotations

import hashlib
import json
import re
from videotranslator.core.io import atomic_write_json
from videotranslator.core.diagnostics import compact_exception, diagnostic_signature_value, redact_diagnostic_text


class ProblemAnalysisMixin:
    """Behavior-preserving methods extracted from the legacy monolith."""

    @staticmethod
    def _problem_family(event: str, details: dict) -> str:
        exception = details.get("exception") if isinstance(details.get("exception"), dict) else {}
        category = str(exception.get("category") or "")
        event_lower = event.lower()
        if event_lower in {"video_encode_timeout", "fragment_timeout"} or (
                details.get("stage") == "final_video_assembly" and category == "timeout"):
            return "external_process"
        if category:
            return category
        command = details.get("command")
        if isinstance(command, dict):
            command = command.get("items") or []
        command_text = " ".join(str(item) for item in command) if isinstance(command, list) else str(command or "")
        if event_lower.startswith("external_ai_"):
            return "external_ai_exchange"
        if event_lower.startswith("whisper_"):
            return str(details.get("failure_kind") or "whisper_model")
        if event_lower.startswith(("fragment_", "video_encode", "ffmpeg_", "ffprobe_")):
            return "external_process"
        if event_lower.startswith("video_publication"):
            return "file_pipeline"
        if any(word in event_lower for word in ("network", "timeout", "connection", "http")):
            return "network"
        if "validation" in event_lower and any(word in event_lower for word in ("video", "media", "output")):
            return "media_validation"
        if (
            any(word in event_lower for word in ("ffmpeg", "ffprobe", "subprocess", "encoder", "mux"))
            or re.search(r"(?i)(^|[\\/ ])ff(?:mpeg|probe)(?:\.exe)?(?:$| )", command_text)
        ):
            return "external_process"
        if "translation" in event_lower or "translator" in event_lower:
            return "translation"
        if "tts" in event_lower or "voice" in event_lower or "audio" in event_lower:
            return "text_to_speech"
        if "cache" in event_lower or "checkpoint" in event_lower or "recovery" in event_lower:
            return "recovery_and_cache"
        if any(word in event_lower for word in ("file", "path", "batch", "input", "output")):
            return "file_pipeline"
        if any(word in event_lower for word in ("worker", "application", "app_", "session")):
            return "application"
        return "runtime"


    @staticmethod
    def _event_signature(event: str, level: str, family: str, message: str, details: dict) -> str:
        exception = details.get("exception") if isinstance(details.get("exception"), dict) else {}
        basis = {
            "event": event,
            "level": level,
            "family": family,
            "message": diagnostic_signature_value(message),
            "stage": details.get("stage") or "",
            "service": details.get("service") or details.get("component") or "",
            "provider": details.get("provider") or "",
            "exception": diagnostic_signature_value({
                "type": exception.get("type") or "",
                "category": exception.get("category") or "",
                "message": exception.get("message") or "",
            }),
            "command": diagnostic_signature_value(details.get("command") or []),
            "returncode": details.get("returncode", details.get("return_code")),
            "validation_reason": ((details.get("validation") or {}).get("reason")
                                  if isinstance(details.get("validation"), dict) else ""),
        }
        encoded = json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8", errors="replace")).hexdigest()[:20]

    @staticmethod
    def _scoped_signature(fingerprint, details):
        key = details.get("run_id") or [details.get(k) for k in (
            "task_id", "batch_id", "job_id", "file_index", "input_path")]
        return hashlib.sha256(json.dumps([fingerprint, key], ensure_ascii=False).encode(
            "utf-8", errors="replace")).hexdigest()[:20]


    def _record_artifact_error_locked(self, artifact: str, exc: Exception):
        quality = self._summary["diagnostics_quality"]
        errors = quality["artifact_write_errors"]
        item = {"artifact": artifact, "error": type(exc).__name__,
                "errno": getattr(exc, "errno", None), "winerror": getattr(exc, "winerror", None)}
        quality["write_failures"] = int(quality.get("write_failures", 0)) + 1
        quality["integrity"] = "degraded"
        quality["last_write_failure_sequence"] = self.sequence
        # A failed summary cannot record its own failure. Write one bounded,
        # independent marker without the exception message or any file paths.
        if not errors or errors[-1] != item or quality["write_failures"] % 100 == 0:
            try:
                atomic_write_json(self.session_dir / "diagnostic_health.json", {
                    "session_id": self.session_id, "sequence": self.sequence, "incomplete": True,
                    "write_failures_at_snapshot": quality["write_failures"], **item})
            except Exception:
                quality["health_marker_failed"] = True
        if not errors or errors[-1] != item:
            errors.append(item)
            del errors[:-10]


    @staticmethod
    def _compact_exception_evidence(exception) -> dict:
        if not isinstance(exception, dict):
            return {}
        chain = exception.get("chain") if isinstance(exception.get("chain"), list) else []
        return {
            "type": exception.get("type") or "",
            "category": exception.get("category") or "",
            "message": redact_diagnostic_text(exception.get("message") or "", max_len=1000),
            "chain": [
                {
                    "type": item.get("type") or "",
                    "category": item.get("category") or "",
                    "message": redact_diagnostic_text(item.get("message") or "", max_len=500),
                }
                for item in chain[:5]
                if isinstance(item, dict)
            ],
            "traceback_available_in_problems_jsonl": bool(exception.get("traceback")),
            "source_frames": exception.get("source_frames") or [],
        }


    @staticmethod
    def _compact_problem_context(details: dict) -> dict:
        context = {
            key: details.get(key)
            for key in (
                "service", "operation", "provider", "provider_from", "provider_to", "primary_backend", "fallback_backend", "endpoint", "returncode", "return_code", "file_index", "files_total",
                "segment_index", "tts_segment_index", "attempt", "attempts_total", "max_attempts",
                "failure_kind", "impact", "recovery_action", "checkpoint_path",
                "model", "device", "host", "bytes_received", "bytes_total", "bytes_per_sec", "integrity",
                "http_status", "errno", "exception_type", "root_exception_type", "retry_delay_sec",
                "will_retry", "worker_still_running", "socket_timeout_sec", "error", "expected_sha256",
                "observed_sha256", "progress_verified", "action",
                "source_length", "source_sha256", "source_preview", "source_location",
                "task_id", "job_id", "batch_id", "operation_id", "run_id", "video_id",
                "invalid_count", "rejected_checkpoint_entries", "new_segments", "repeated", "partial", "conflicts", "missing_segments", "jobs",
                "elapsed_sec", "timeout_sec", "ffmpeg_completed_ok", "phase", "winerror", "error_type",
                "candidate_retained", "candidate_bytes", "temp_free_bytes", "destination_free_bytes",
                "speed", "effective_speed_limit", "pause_extra_sec", "processing_percent", "encode_percent",
                "near_end", "stalled_sec", "output_size", "encoded_seconds", "frame", "fragment_index",
                "expected_video_duration_sec", "expected_audio_duration_sec",
                "source_video_fps", "pause_count", "raw_pause_total_sec",
                "effective_video_pause_sec", "pause_frame_quantization_delta_sec",
            )
            if details.get(key) not in (None, "", [], {})
        }
        command = details.get("command")
        if isinstance(command, list) and command:
            context["command_preview"] = command[:16]
            context["command_items_total"] = len(command)
        stderr = details.get("stderr_tail") or details.get("stderr")
        if stderr:
            context["stderr_tail"] = redact_diagnostic_text(str(stderr)[-1000:], max_len=1000)
        validation = details.get("validation") if isinstance(details.get("validation"), dict) else {}
        if validation:
            context["validation"] = {
                "reason": validation.get("reason") or "",
                "valid": validation.get("valid"),
                "checks": validation.get("checks") or [],
                "timing": validation.get("timing") or {},
            }
        response_validation = details.get("response_validation") if isinstance(details.get("response_validation"), dict) else {}
        if response_validation:
            context["response_validation"] = {
                "valid": response_validation.get("valid"),
                "reason": response_validation.get("reason") or "",
                "signals": response_validation.get("signals") or [],
                "response_length": response_validation.get("response_length"),
                "response_sha256": response_validation.get("response_sha256") or "",
                "preview": redact_diagnostic_text(response_validation.get("preview") or "", max_len=500),
            }
        invalid_samples = details.get("invalid_samples")
        if isinstance(invalid_samples, list) and invalid_samples:
            context["invalid_samples"] = invalid_samples[:5]
        return context


    @staticmethod
    def _remediation_playbooks() -> dict:
        return {
            "external_ai_exchange": {
                "likely_cause": "Проверить операцию обмена, исключение и счётчики отклонённых/конфликтных сегментов; неполный импорт сам по себе не сбой.",
                "code_search": ["ui/qwen.py", "translation/exchange.py", "translation/external_contract.py", "translation/external_store.py"],
                "recommended_fix": "Воспроизвести на синтетическом ZIP/JSON с тем же типом ошибки, не ослаблять проверку ID и generation.",
                "verification": "Проверить валидный, частичный, дублирующий и повреждённый архив; ранее сохранённые реплики должны сохраниться.",
            },
            "whisper_model": {
                "likely_cause": "Сопоставить этап (кэш / сеть / инициализация), failure_kind, байты, HTTP/errno и цепочку исключений; heartbeat не доказывает прогресс.",
                "code_search": ["speech/whisper.py", "_ensure_model_checkpoint", "get_whisper_model", "pipeline/process.py"],
                "recommended_fix": "Проверить официальный SHA-256, доступ к кэшу, сетевые тайм-ауты и состояние единственного рабочего потока; не отключать TLS и проверку целостности.",
                "verification": "Чистый кэш без консоли; прерванная загрузка; неверная контрольная сумма; отмена ожидания и повторный запуск.",
            },
            "whisper_no_speech": {
                "likely_cause": "Распознавание вернуло пустой текст/сегменты. Это не доказывает отсутствие речи.",
                "code_search": ["transcribe_video", "whisper_no_speech_detected"],
                "recommended_fix": "Проверить выбранный аудиопоток, наличие речи и параметры модели; сохранить исходник.",
                "verification": "Сравнить ролик с речью и без речи на одинаковых настройках.",
            },
            "network_retry": {
                "likely_cause": "Нестабильный сетевой маршрут/VPN, тайм-аут или ограничение внешнего сервиса.",
                "code_search": ["NetworkStormGuard", "VideoTranslator.translate_segment", "VideoTranslator.generate_tts"],
                "recommended_fix": "Проверить ограниченные повторы, тайм-ауты, паузу шторма и продолжение из контрольной точки; не ослаблять проверку успешного ответа.",
                "verification": "Повторить тот же файл: серия должна либо восстановиться, либо завершиться одной ясной terminal error с сохранённым прогрессом.",
            },
            "translation_rate_limit": {
                "likely_cause": "Google Translate временно ограничил IP/маршрут (429/TooManyRequests) либо endpoint стал недоступен; это внешняя квота/антибот, а не ошибка TTS.",
                "code_search": ["TranslationMixin.translate_records_batch", "translation_provider_circuit_opened", "translation_provider_probe_failed", "ReusableGoogleTranslator"],
                "recommended_fix": "Сначала переключить Google endpoint (JSON GTX ↔ mobile/deep-translator) и продолжить на здоровом маршруте. Только если оба endpoint недоступны: не делать поштучный fan-out, использовать pacer, cooldown, один probe, checkpoint и раннее безопасное завершение.",
                "verification": "Подменить основной endpoint TooManyRequests и убедиться, что тот же сегмент завершается через резервный endpoint без 60-секундного cooldown. Затем отключить оба endpoint: число реальных запросов остаётся ограниченным, остальные сегменты откладываются без fan-out.",
            },
            "video_publication": {
                "likely_cause": "Сбой при сохранении проверенного видео. Причину уточняют этап и код ошибки системы.",
                "code_search": ["move_checked_result", "publish_video_candidate", "record_publication", "file_proof"],
                "recommended_fix": "Сверить phase, winerror, errno, размер и свободное место. Проверить, остался ли готовый файл и совпадает ли он с записью в очереди.",
                "verification": "Проверить занятый путь, отказ записи и повторное сохранение без перезаписи чужого результата.",
            },
            "video_assembly_timeout": {
                "likely_cause": "Сработал общий лимит времени или контроль отсутствия продвижения при сборке.",
                "code_search": ["run_subprocess", "calc_final_encode_timeout", "build_fragmented_candidate"],
                "recommended_fix": "Сопоставить failure_kind, время с последнего продвижения, frame, output_size и near_end. Сверить стадию фрагментов, кодер и сообщения FFmpeg.",
                "verification": "Сравнить остановку кадров с финальным переносом метаданных и работающим кодированием.",
            },
            "media_validation": {
                "likely_cause": "FFmpeg мог завершиться успешно, но фактические A/V-потоки не совпали с ожидаемой временной моделью или файл потерял поток.",
                "code_search": ["validate_output_media", "probe_media_timing", "assemble_final_video", "video_output_validation_failed"],
                "recommended_fix": "Сначала сравнить return_code, expected video/audio duration, фактические stream end и tolerance. Для Pause Sync отдельно проверить fps, число пауз и кадровое округление tpad (raw_pause_total против effective_video_pause). Не считать stderr предупреждение причиной, если FFmpeg вернул 0.",
                "verification": "Повторить тот же вход: корректный исходный A/V-разбег должен приниматься, а реальная обрезка видео/аудио — отклоняться с точным reason/delta.",
            },
            "user_cancel": {
                "likely_cause": "Пользователь запросил остановку во время обработки; это не обязательно баг программы.",
                "code_search": ["VideoTranslator.process", "VideoTranslatorApp._on_close", "save_batch_recovery_state"],
                "recommended_fix": "Не исправлять как ошибку без признаков самопроизвольной отмены; проверить контрольную точку и отсутствие принятого неполного результата.",
                "verification": "Отменить обработку вручную и убедиться, что исходник сохранён, а незавершённый пакет предлагается продолжить.",
            },
            "translation_provider_response": {
                "likely_cause": "Провайдер перевода вернул HTTP/HTML страницу ошибки, блокировки или rate-limit как обычный текст; старая версия принимала её за перевод.",
                "code_search": ["inspect_translation_response", "ensure_valid_translation_response", "TranslationMixin.translate_segment", "translation_checkpoint_entry_rejected"],
                "recommended_fix": "Не принимать непроверенный текст провайдера: отклонять error/block pages до checkpoint/TTS, учитывать это как сетевой сбой, повторять ограниченно и очищать старые повреждённые checkpoint-записи.",
                "verification": "Подменить провайдера строкой Error 500/HTML/429: она должна быть отклонена, повторена и никогда не попасть в translated/checkpoint/TTS; обычный перевод должен пройти.",
            },
            "translation_tts": {
                "likely_cause": "Сбой внешнего сервиса перевода/озвучки либо некорректный ответ для конкретного сегмента.",
                "code_search": ["VideoTranslator.translate_segment", "VideoTranslator.generate_tts", "translation_segments_failed", "tts_summary"],
                "recommended_fix": "Сопоставить сегмент, провайдера и последнюю exception; сохранять готовые сегменты и не собирать неполное видео.",
                "verification": "Проверить повторный запуск, восстановление кэша/контрольной точки и полный итоговый счётчик сегментов.",
            },
            "ffmpeg_process": {
                "likely_cause": "FFmpeg/ffprobe завершился ошибкой, не поддержал параметр или создал неполный результат.",
                "code_search": ["run_subprocess", "run_subprocess_streaming", "output_has_video_and_audio", "file_pipeline_failed"],
                "recommended_fix": "Воспроизвести command, проверить returncode и конец stderr, затем сохранить строгую проверку видео+аудио.",
                "verification": "Запустить команду на проблемном входе и проверить ffprobe итогового MP4; исходник не удалять.",
            },
            "files_paths": {
                "likely_cause": "Файл отсутствует, занят, изменился, недоступен или путь не поддержан внешней программой.",
                "code_search": ["VideoTranslator.process", "VideoTranslatorApp._worker", "make_unique_output_path", "input_file_signature"],
                "recommended_fix": "Проверить существование/доступ/длину пути и конфликт результата; не удалять исходник при сбое.",
                "verification": "Повторить с тем же путём, с кириллицей и пробелами; подтвердить сохранность исходника и проверенный выход.",
            },
            "recovery_cache": {
                "likely_cause": "Контрольная точка или кэш не записались, устарели либо не соответствуют текущему входу.",
                "code_search": ["save_batch_recovery_state", "load_batch_recovery_state", "TTSCache", "input_file_signature"],
                "recommended_fix": "Проверить атомарную запись, сигнатуру входа и очистку только собственных записей.",
                "verification": "Имитировать прерывание и убедиться, что продолжились только незавершённые элементы без перезаписи готовых.",
            },
            "application_exception": {
                "likely_cause": "Причина определяется по первой exception/traceback и предшествующему этапу.",
                "code_search": ["ProblemLogger.write_exception", "VideoTranslator.process", "VideoTranslatorApp._worker"],
                "recommended_fix": "Найти первое место возникновения исключения, исправить первопричину и не заменять её пустым try/except.",
                "verification": "Добавить минимальный воспроизводящий тест и повторить исходный пользовательский сценарий.",
            },
        }


    @staticmethod
    def _compact_repeat_record(record: dict) -> dict:
        """Оставляет в контрольном повторе только изменяемый и поисковый контекст."""
        details = record.get("details") if isinstance(record.get("details"), dict) else {}
        compact_details = ProblemAnalysisMixin._compact_problem_context(details)
        if details.get("stage"):
            compact_details["stage"] = details.get("stage")
        if details.get("input_path"):
            compact_details["input_path"] = details.get("input_path")
        exception = ProblemAnalysisMixin._compact_exception_evidence(details.get("exception"))
        if exception:
            exception.pop("chain", None)
            compact_details["exception"] = exception
        result = dict(record)
        result["details"] = compact_details
        result["diagnostic"] = dict(record.get("diagnostic") or {})
        result["diagnostic"]["sample_kind"] = "repeat_checkpoint"
        return result


    @staticmethod
    def _issue_card(problem: dict) -> dict:
        event = str(problem.get("event") or "unknown")
        family = str(problem.get("category") or problem.get("family") or "runtime")
        level = str(problem.get("level") or "warning")
        occurrences = int(problem.get("occurrences_total") or problem.get("count") or 1)
        context = problem.get("last_context") or problem.get("context") or {}
        attempt_only = level != "error" and event in {"video_encoder_attempt_failed", "video_output_validation_failed"}
        is_terminal = not attempt_only and not context.get("will_retry") and (level == "error" or event.endswith(("_failed", "_crashed")))
        priority = "critical" if event in {"worker_thread_crashed", "application_startup_failed"} else (
            "high" if is_terminal else ("medium" if occurrences >= 3 else "low")
        )
        card = {
            "signature": problem.get("signature") or "",
            "fingerprint": problem.get("fingerprint") or "",
            "priority": priority,
            "event": event,
            "family": family,
            "state": "terminal_failure" if is_terminal else "retry_or_warning",
            "occurrences_total": occurrences,
            "stored_samples": int(problem.get("stored_samples", 0)),
            "confirmed_evidence": {
                "message": problem.get("message") or "",
                "stage": problem.get("stage") or "",
                "input_path": problem.get("input_path") or "",
                "exception": ProblemAnalysisMixin._compact_exception_evidence(problem.get("exception")),
                "context": problem.get("last_context") or problem.get("context") or {},
                "first_sequence": problem.get("first_sequence"),
                "last_sequence": problem.get("last_sequence"),
                "first_timestamp": problem.get("first_timestamp") or "",
                "last_timestamp": problem.get("last_timestamp") or "",
            },
            "cause_status": "likely_not_proven",
            "do_not_assume": "Предположение становится подтверждённой причиной только после проверки evidence и соседних событий.",
        }
        if event == "video_publication_failed":
            card["playbook"] = "video_publication"
        elif event in {"video_encode_timeout", "fragment_timeout"}:
            card["playbook"] = "video_assembly_timeout"
        elif event.startswith("external_ai_"):
            card["playbook"] = "external_ai_exchange"
        elif event.startswith("whisper_model_") or family.startswith("whisper_model"):
            card["playbook"] = "whisper_model"
            card["cause_status"] = "confirmed_model_preparation_event"
        elif event == "whisper_no_speech_detected":
            card["playbook"] = "whisper_no_speech"
            card["cause_status"] = "confirmed_empty_asr_output_not_proof_of_silence"
        elif event in {"translation_provider_response_rejected", "translation_checkpoint_entry_rejected", "translation_integrity_invalid_provider_response"} or family == "translation_provider_response":
            card["playbook"] = "translation_provider_response"
            card["cause_status"] = "confirmed_invalid_provider_payload"
        elif event in {
            "translation_rate_limit_detected",
            "translation_batch_deferred_provider_unavailable",
            "translation_provider_circuit_opened",
            "translation_provider_probe_failed",
        } or (family == "rate_limit" and str(problem.get("stage") or "") == "translation"):
            card["playbook"] = "translation_rate_limit"
            if event == "translation_provider_probe_failed":
                card["cause_status"] = "confirmed_provider_unavailable_after_cooldown"
        elif family in {"network", "network_timeout", "network_connection", "rate_limit", "timeout"}:
            card["playbook"] = "network_retry"
        elif event == "file_pipeline_cancelled":
            card["playbook"] = "user_cancel"
            card["cause_status"] = "confirmed_user_action_if_app_close_requested_precedes"
        elif family in {"text_to_speech", "translation"}:
            card["playbook"] = "translation_tts"
        elif family == "media_validation":
            card["playbook"] = "media_validation"
        elif family in {"external_process", "subprocess_failed", "ffmpeg"}:
            card["playbook"] = "ffmpeg_process"
        elif family in {"file_pipeline", "file_not_found", "permission_denied", "file_access", "path"}:
            card["playbook"] = "files_paths"
        elif family in {"recovery_and_cache", "cache"}:
            card["playbook"] = "recovery_cache"
        else:
            card["playbook"] = "application_exception"
        return card


    def _build_codex_analysis_locked(self) -> dict:
        counters = self._summary.get("counters") or {}
        warnings = int(counters.get("warning") or 0)
        errors = int(counters.get("error") or 0)
        categories = {
            key for key, count in (self._summary.get("problem_counts_by_category") or {}).items()
            if int(count or 0) > 0
        }
        unique = dict(self._pinned)
        unique.update((p["signature"], p) for p in self._summary.get("recent_problems") or [])
        problems = list(unique.values())
        repeated = sum(
            max(0, int(item.get("occurrences_total") or item.get("count") or 1) - 1)
            for item in problems
        )
        quality = self._summary.get("diagnostics_quality") or {}
        cards = [self._issue_card(item) for item in problems]
        for card in cards:
            outcome = self.journal.outcomes.get(card["signature"])
            if outcome:
                card.update(outcome)
                if outcome["outcome"] in ("recovered", "cancelled", "waiting"):
                    card.update(priority="low", state="resolved_or_expected")
                elif outcome["outcome"] == "impact":
                    card.update(priority="medium", state="impact")
                elif outcome["outcome"] == "unknown":
                    card.update(state="unresolved")
                elif outcome["outcome"] == "failed":
                    card.update(state="terminal_failure", priority="critical" if card["priority"] == "critical" else "high")
                elif outcome["outcome"] == "warning":
                    card.update(priority="medium" if card["occurrences_total"] >= 3 else "low",
                                state="retry_or_warning")
        all_issue_cards = sorted(
            cards,
            key=lambda item: (
                {"critical": 0, "high": 1, "medium": 2, "low": 3}.get(item.get("priority"), 4),
                item["signature"] not in self._pinned,
                item["confirmed_evidence"].get("first_sequence") or 0,
            ),
        )
        issue_cards = all_issue_cards[:10]
        # Correlation is deliberately conservative: only same explicit task or same input, never global ordering alone.
        for card in issue_cards:
            evidence = card["confirmed_evidence"]
            context = evidence.get("context") or {}
            sequence = evidence.get("first_sequence") or 0
            task = context.get("task_id") or context.get("job_id") or context.get("batch_id")
            candidates = []
            for previous in all_issue_cards:
                prior = previous["confirmed_evidence"]
                prior_context = prior.get("context") or {}
                prior_task = prior_context.get("task_id") or prior_context.get("job_id") or prior_context.get("batch_id")
                same_file = bool(context.get("explicit_input_path") and context.get("explicit_input_path") == prior_context.get("explicit_input_path"))
                file_conflict = bool(context.get("explicit_input_path") and prior_context.get("explicit_input_path") and not same_file)
                run, prior_run = context.get("run_id"), prior_context.get("run_id")
                same_scope = (run == prior_run if run or prior_run else not file_conflict and (
                    bool(task and task == prior_task) or (not task and not prior_task and same_file)))
                if same_scope and 0 < (prior.get("first_sequence") or 0) < sequence and previous["state"] == "terminal_failure" and (prior.get("exception") or prior_context.get("returncode") is not None):
                    candidates.append({"signature": previous["signature"], "event": previous["event"], "sequence": prior["first_sequence"]})
            card["preceding_failure_candidates"] = sorted(candidates, key=lambda x: x["sequence"])[-3:]
            card["causal_confidence"] = "unverified_correlation" if candidates else "unknown"
            card["reproduction_steps"] = [step for step in (self._summary.get("reproduction_steps") or [])
                                          if (step.get("sequence") or 0) <= sequence
                                          and step.get("run_id") == context.get("run_id")][-12:]

        observations = []
        if errors:
            observations.append(f"Записано ошибок уровня error: {errors}.")
        if warnings:
            observations.append(f"Записано предупреждений: {warnings}.")
        if repeated:
            observations.append(
                f"Повторных срабатываний уже известных сигнатур: {repeated}; "
                f"компактно не записано строк: {int(quality.get('repeat_events_compacted') or 0)}."
            )
        previous = self._summary.get("previous_session") or {}
        if previous.get("status") == "interrupted":
            observations.append("Подтверждено незавершённое закрытие предыдущей сессии.")
        tts_voice = self._summary.get("tts_voice") or {}
        final_gtts_segments = int(tts_voice.get("gtts_segments") or 0)
        pause_sync = self._summary.get("pause_sync") or {}
        pause_ratio = float(pause_sync.get("pause_ratio") or 0.0)
        if final_gtts_segments:
            observations.append(
                f"Финальная озвучка содержит {final_gtts_segments} сегм. резервного gTTS; "
                "тембр части фраз может отличаться от выбранного голоса."
            )
        if pause_ratio >= 0.05:
            observations.append(
                f"Pause Sync добавил {float(pause_sync.get('total_pause_sec') or 0.0):.1f}с "
                f"({pause_ratio * 100:.1f}% длительности исходного видео); длинных пауз ≥2с: "
                f"{int(pause_sync.get('severe_pause_count') or 0)}."
            )
        if not observations:
            observations.append("На текущем этапе предупреждения и ошибки не зарегистрированы.")

        program_improvements = []
        if categories & {"translation_provider_response"} or any(
            item.get("event") in {"translation_provider_response_rejected", "translation_checkpoint_entry_rejected", "translation_integrity_invalid_provider_response"}
            for item in problems
        ):
            program_improvements.append({
                "priority": "high",
                "area": "translation_response_validation",
                "proposal": "Сохранять строгий барьер provider response → checkpoint → TTS: error/HTML/block page не является переводом, должна повторяться как ошибка и очищаться из старого кэша.",
                "basis": "Лог содержит подтверждённый отклонённый ответ провайдера перевода или повреждённую checkpoint-запись.",
            })
        if pause_ratio >= 0.05:
            program_improvements.append({
                "priority": "medium",
                "area": "pause_sync_quality",
                "proposal": "Проверить самые длинные Pause Sync-дефициты: для них полезнее сокращать формулировку перевода/ручную коррекцию или осознанно поднять лимит скорости, чем ускорять все фразы подряд.",
                "basis": (
                    f"Стоп-кадры добавили {float(pause_sync.get('total_pause_sec') or 0.0):.1f}с "
                    f"({pause_ratio * 100:.1f}% исходной длительности); "
                    f"пауз ≥2с: {int(pause_sync.get('severe_pause_count') or 0)}."
                ),
            })
        if final_gtts_segments:
            program_improvements.append({
                "priority": "medium",
                "area": "tts_voice_consistency",
                "proposal": "После восстановления Edge TTS выполнить ограниченный финальный repair-pass и заменить резервные gTTS-фразы выбранным голосом; если probe не прошёл — не задерживать готовый результат.",
                "basis": f"В финальной озвучке осталось {final_gtts_segments} сегм. gTTS по tts_summary.",
            })
        if categories & {"network", "network_timeout", "connection", "text_to_speech"}:
            program_improvements.append({
                "priority": "high" if errors else "medium",
                "area": "network_and_tts",
                "proposal": "Проверить тайм-ауты, ограничение повторов, восстановление после сети и сохранение выбранного голоса.",
                "basis": "В сессии есть сетевые или TTS-события; точную причину подтвердить по problems.jsonl.",
            })
        if categories & {"media_validation"}:
            program_improvements.append({
                "priority": "high",
                "area": "media_validation",
                "proposal": "Сопоставить отдельные ожидаемые и фактические длительности video/audio, код FFmpeg и точную причину validation failure.",
                "basis": "Зарегистрирована ошибка проверки уже созданного медиафайла; это не равнозначно падению FFmpeg.",
            })
        if categories & {"external_process", "subprocess", "ffmpeg"}:
            program_improvements.append({
                "priority": "high",
                "area": "ffmpeg_pipeline",
                "proposal": "Проверить команду, код завершения, stderr и валидацию созданного медиафайла до принятия результата.",
                "basis": "Зарегистрирована проблема внешнего процесса или кодека.",
            })
        if categories & {"file_pipeline", "file_access", "permission", "path"}:
            program_improvements.append({
                "priority": "high" if errors else "medium",
                "area": "files_and_paths",
                "proposal": "Проверить существование, доступ, занятость, длинные пути и запрет удаления исходника при сбое.",
                "basis": "Есть проблема файлового конвейера или доступа к пути.",
            })
        if categories & {"recovery_and_cache", "cache"} or previous.get("status") == "interrupted":
            program_improvements.append({
                "priority": "medium",
                "area": "recovery",
                "proposal": "Проверить атомарность контрольных точек и безопасное продолжение только незавершённых элементов.",
                "basis": "Есть событие восстановления/кэша или прерванная прошлая сессия.",
            })
        if categories & {"application", "runtime", "unknown"} and errors:
            program_improvements.append({
                "priority": "high",
                "area": "application_code",
                "proposal": "Начать исправление с первого traceback и его цепочки exception; не подавлять исключение.",
                "basis": "Есть ошибка приложения, не отнесённая к более узкой подсистеме.",
            })
        if not program_improvements:
            program_improvements.append({
                "priority": "low",
                "area": "no_confirmed_change",
                "proposal": "Не менять рабочее поведение без подтверждённой проблемы; дождаться полного сценария или изучить events.jsonl.",
                "basis": "Текущая сессия пока не содержит диагностических оснований для исправления программы.",
            })

        logging_improvements = []
        missing_context = int(quality.get("problems_missing_stage_and_input") or 0)
        if missing_context:
            logging_improvements.append({
                "priority": "high",
                "proposal": "Добавить stage и input_path в события, где сейчас отсутствуют оба поля.",
                "basis": f"Проблем без этапа и входного объекта: {missing_context}.",
            })
        errors_without_traceback = int(quality.get("errors_without_traceback") or 0)
        if errors_without_traceback:
            logging_improvements.append({
                "priority": "high",
                "proposal": "Для исключений использовать write_exception, чтобы сохранялась цепочка и traceback.",
                "basis": f"Error-событий без traceback: {errors_without_traceback}.",
            })
        artifact_errors = quality.get("artifact_write_errors") or []
        if artifact_errors:
            logging_improvements.append({
                "priority": "high",
                "proposal": "Проверить доступ и свободное место для дополнительных диагностических артефактов.",
                "basis": f"Сбоев записи артефактов: {len(artifact_errors)}.",
            })
        if not logging_improvements:
            logging_improvements.append({
                "priority": "low",
                "proposal": "Сохранять текущую структуру; расширять поля только для нового подтверждённого класса проблем.",
                "basis": "Обязательный контекст присутствует, явных пробелов самопроверка не нашла.",
            })

        return {
            "generated_at": self._summary.get("updated_at") or "",
            "nature": "Автоматические подтверждённые счётчики и эвристические кандидаты; предложения требуют проверки по исходному коду и полной хронологии.",
            "result": ("errors_detected" if errors else "incomplete_diagnostics" if quality.get("integrity") == "degraded"
                       else "warnings_detected" if warnings else "no_problems_detected_yet"),
            "diagnostic_gaps": {key: quality[key] for key in ("errors_without_traceback", "write_failures",
                                "problems_missing_stage_and_input", "incident_tracking_overflow", "dropped_by_stream",
                                "health_marker_failed", "truncated_records") if quality.get(key)},
            "confirmed_observations": observations,
            "problem_categories": sorted(categories),
            "primary_issue_signature": issue_cards[0]["signature"] if issue_cards else "",
            "issue_cards": issue_cards,
            "evidence_coverage": {
                "problem_events": int(quality.get("problem_events_total") or warnings + errors),
                "with_code_location": int(quality.get("problems_with_code_location") or 0),
                "with_stage": int(quality.get("problems_with_stage") or 0),
                "exceptions_with_traceback": int(quality.get("exceptions_with_traceback") or 0),
                "git_sha_known": bool((self._summary.get("build_info") or {}).get("git_sha")),
                "artifact_write_errors": quality.get("artifact_write_errors") or [],
            },
            "issue_cards_omitted": max(0, len(self._problem_signatures_seen) - len(issue_cards)),
            "remediation_playbooks": self._remediation_playbooks(),
            "program_improvement_candidates": program_improvements,
            "logging_improvement_candidates": logging_improvements,
            "ai_debug_contract": {
                "goal": "Определить подтверждённый симптом, первую первопричину, влияние, автоматическое восстановление, место исправления и регрессионную проверку без чтения всего проекта.",
                "problem_identity_fields": ["event", "diagnostic.signature", "diagnostic.family", "details.stage", "details.input_path"],
                "root_cause_evidence_fields": ["details.exception", "details.response_validation", "details.validation", "details.stderr_tail", "details.return_code"],
                "recovery_fields": ["diagnostic.impact", "diagnostic.recovery_action", "details.attempt", "details.attempts_total", "details.checkpoint_path"],
                "rule": "Не считать текст успешным ответом внешнего сервиса только потому, что вызов вернул строку; сначала проверить semantic response validation.",
            },
            "recommended_reading_order": [
                "report.md", "summary.json -> codex_analysis.issue_cards", "problems.jsonl", "events.jsonl"
            ],
            "next_checks": [
                "Сопоставить первую проблему с предыдущими 10–30 событиями в events.jsonl.",
                "Проверить traceback, команду, returncode и stderr, если эти поля применимы.",
                "Найти место записи event в коде и проверить первопричину, а не подавлять исключение.",
                "После исправления воспроизвести сценарий и сравнить новую отдельную сессию с проблемной.",
            ],
        }
