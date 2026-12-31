"""Method owner for ProblemLogger: _manifest_payload_locked, _write_manifest_locked, _write_latest_index_locked, _markdown_cell, _render_report_locked, _update_summary_locked, _sync_stored_sample_locked, _write_summary_locked."""

from __future__ import annotations

from datetime import datetime
import os
from .assembly import assembly_report
from .runs import run_report, OUTCOMES
from videotranslator.config import APP_DIAGNOSTIC_VERSION, PROBLEM_INDEX_SCHEMA_VERSION, PROBLEM_LOG_MAX_FILES, PROBLEM_LOG_RETENTION_DAYS, PROBLEM_LOG_SCHEMA_VERSION, PROBLEM_MANIFEST_SCHEMA_VERSION
from videotranslator.core.io import atomic_write_json
from videotranslator.diagnostics.files import problem_log_relative_path

class ProblemReportRenderMixin:
    """Focused behavior-preserving mixin extracted for AI-local navigation."""

    def _manifest_payload_locked(self) -> dict:
        return {
            "schema_version": PROBLEM_MANIFEST_SCHEMA_VERSION,
            "artifact_type": "video_translator_problem_session",
            "diagnostic_schema_version": PROBLEM_LOG_SCHEMA_VERSION,
            "app_version": APP_DIAGNOSTIC_VERSION,
            "session_id": self.session_id,
            "status": self._summary.get("session_status") or self._summary.get("status"),
            "created_from_process": os.getpid(),
            "updated_at": self._summary.get("updated_at") or datetime.now().astimezone().isoformat(timespec="seconds"),
            "encoding": "UTF-8",
            "files": {
                "report.md": "Краткий читаемый отчёт и порядок анализа.",
                "diagnostic_health.json": "При сбое записи журнала сохраняется код ошибки и номер события.",
                "summary.json": "Машиночитаемое текущее состояние, группы проблем и подсказки.",
                "files_summary.json": "Состояние видео за сеанс, отдельные попытки и итоги.",
                "incidents.jsonl": "История проблемы и её исход по run_id, signature, first_sequence.",
                "quality.jsonl": "Метки времени исходника и проверки дорожек без реплик.",
                "problems.jsonl": "Warning/error; первые примеры и контрольные повторы, одна JSON-запись на строку.",
                "events.jsonl": "Информационная временная шкала без дублирования warning/error; объединяется с problems.jsonl по sequence.",
                "manifest.json": "Описание этой папки и схемы артефактов.",
                "build_info.json": "Версия и известная Git-ревизия сборки.",
                "system.json": "Снимок ОС, процессора, памяти и диска.",
                "observer.jsonl": "Независимые снимки ресурсов и отклика GUI; при отсутствии наблюдателя файл не создаётся.",
                "fatal_python.log": "Нативные фатальные исключения, если CPython успел записать стек.",
                "lifecycle.json": "Последнее состояние наблюдателя; не доказывает конкретную причину завершения.",
                "tasks_state.json": "Последний ограниченный снимок очереди, если доступна её блокировка.",
            },
            "repeat_compaction": {
                "exact_totals_in": "summary.json -> recent_problems[].occurrences_total",
                "stored_samples_in": "summary.json -> recent_problems[].stored_samples",
                "policy": "Первые 3, затем 5/10/20/50/100, каждый 250-й и последний итог в summary/report.",
                "loss_boundary": "Промежуточные одинаковые повторы не имеют отдельных JSONL-строк; первый/последний контекст и точный счётчик сохранены в summary.json.",
            },
            "retention": {
                "days": PROBLEM_LOG_RETENTION_DAYS,
                "max_expired_sessions_per_cleanup": PROBLEM_LOG_MAX_FILES,
                "scope": "Закрытые сессии старше 120 суток с проверенным манифестом и без посторонних файлов.",
            },
            "validation_boundaries": [
                "Отчёт не доказывает визуальную корректность GUI.",
                "Успешный subprocess не доказывает качество итогового перевода или озвучки без проверки медиа.",
                "Строковый ответ сервиса перевода не считается успешным, пока не пройдёт проверку на HTTP/HTML/error/block payload.",
                "Сетевые причины являются подтверждёнными только при наличии соответствующей ошибки в событии.",
            ],
        }

    def _write_manifest_locked(self):
        atomic_write_json(self.manifest_path, self._manifest_payload_locked())

    def _write_latest_index_locked(self):
        files = {
            "report": problem_log_relative_path(self.root_dir, self.report_path),
            "summary": problem_log_relative_path(self.root_dir, self.summary_path),
            "problems": problem_log_relative_path(self.root_dir, self.problem_path),
            "events": problem_log_relative_path(self.root_dir, self.path),
            "manifest": problem_log_relative_path(self.root_dir, self.manifest_path),
            **{name: problem_log_relative_path(self.root_dir, self.session_dir / filename)
               for name, filename in self._summary["artifacts"].items()
               if name in ("files_summary", "incidents", "quality")},
        }
        index = {
            "schema_version": PROBLEM_INDEX_SCHEMA_VERSION,
            "artifact_type": "video_translator_latest_session_pointer",
            "updated_at": self._summary.get("updated_at") or "",
            "session_id": self.session_id,
            "status": self._summary.get("session_status") or self._summary.get("status"),
            "session_dir": problem_log_relative_path(self.root_dir, self.session_dir),
            "files": files,
            "start_here": files["report"] if self.report_path.is_file() else files["summary"],
        }
        atomic_write_json(self.latest_index_path, index)
        for kind, anchor in list(self._pending_indexes.items()):
            name = f"latest_{kind}_session.json"
            try:
                atomic_write_json(self.root_dir / name, {**index, "kind": kind, **anchor})
                del self._pending_indexes[kind]
            except OSError as exc:
                self._record_artifact_error_locked(name, exc)

    @staticmethod
    def _markdown_cell(value) -> str:
        return str(value if value is not None else "").replace("|", "\\|").replace("\r", " ").replace("\n", " ")

    def _render_report_locked(self) -> str:
        summary = self._summary
        counters = summary.get("counters") or {}
        batch = summary.get("batch") or {}
        current = summary.get("current_file") or {}
        analysis = summary.get("codex_analysis") or {}
        quality = summary.get("diagnostics_quality") or {}
        lines = [
            "# Диагностический отчёт сессии",
            "",
            f"- Сессия: `{self.session_id}`",
            f"- Версия: `{(summary.get('build_info') or {}).get('version') or APP_DIAGNOSTIC_VERSION}`; Git SHA: `{(summary.get('build_info') or {}).get('git_sha') or 'не установлен'}`",
            f"- Статус: `{summary.get('session_status') or summary.get('status')}`",
            f"- Обновлено: `{summary.get('updated_at') or 'ещё нет событий'}`",
            f"- События: {sum(int(value or 0) for value in counters.values())}; предупреждения: {int(counters.get('warning') or 0)}; ошибки: {int(counters.get('error') or 0)}",
            f"- Строк сохранено: {int(quality.get('records_stored_total') or 0)}; компактно объединено повторов: {int(quality.get('repeat_events_compacted') or 0)}; приблизительно сэкономлено: {int(quality.get('estimated_bytes_saved') or 0)} байт",
            f"- Текущий этап: `{summary.get('current_stage') or 'не указан'}`",
            f"- Текущий файл: `{summary.get('current_input_path') or 'не выбран'}`",
            "",
            "## Быстрый вывод",
            "",
        ]
        lines.extend(f"- {item}" for item in analysis.get("confirmed_observations") or [])
        if quality.get("artifact_write_errors"):
            lines.append("- Часть журнала записать не удалось. См. diagnostic_health.json и diagnostics_quality.")
        if analysis.get("diagnostic_gaps"):
            lines.append("- Пробелы в диагностике — " + ", ".join(
                f"{key} = {value}" for key, value in analysis["diagnostic_gaps"].items()))
        lines.extend(run_report(summary))
        lines.extend(assembly_report(summary))
        lines.extend([
            "",
            "## Пакет и текущий файл",
            "",
            f"- Пакет: статус `{batch.get('status') or 'idle'}`, всего {int(batch.get('total') or 0)}, успешно {int(batch.get('successful') or 0)}, ошибок {int(batch.get('failed') or 0)}, ожидают {int(batch.get('pending') or 0)}.",
            f"- Файл: статус `{current.get('status') or 'idle'}`, этап `{current.get('stage') or 'не указан'}`, результат `{current.get('output_path') or 'не создан'}`.",
        ])

        model = summary.get("whisper_model") or {}
        if model:
            lines.extend(["", "## Whisper: подготовка модели", "",
                          f"- Последнее событие: {self._markdown_cell(model.get('last_event'))}; модель: {self._markdown_cell(model.get('model'))}; устройство: {self._markdown_cell(model.get('device'))}.",
                          f"- Получено: {model.get('bytes_received')} / {model.get('bytes_total')} байт; скорость: {model.get('bytes_per_sec')} байт/с; попытка: {model.get('attempt')}.",
                          f"- Проверка: {self._markdown_cell(model.get('integrity'))}; код ошибки: {self._markdown_cell(model.get('failure_kind'))}; поток ещё активен: {model.get('worker_still_running')}.",
                          f"- Последнее обновление: {model.get('updated_at')}; sequence: {model.get('sequence')}."])
        if (summary.get("whisper_asr") or {}).get("status") == "no_recognized_speech":
            lines.extend(["", "- Whisper не вернул распознанную речь; это не доказательство отсутствия звука."])
        asr = summary.get("asr_quality") or {}
        if asr:
            lines.extend(["", "## Качество распознавания", "",
                f"- Движок: {self._markdown_cell(asr.get('engine'))}; модель: {self._markdown_cell(asr.get('model'))}; язык: {self._markdown_cell(asr.get('language'))}.",
                f"- Фрагменты: {asr.get('chunks_processed', asr.get('chunks_seen', 0))}; контекст с каждой стороны: {asr.get('boundary_context_sec')}с; смещённые к тихой границе: {asr.get('quiet_boundaries')}.",
                f"- Контекстных слов исключено: {asr.get('context_words_removed')}; дублей на стыках: {asr.get('seam_duplicates_removed')}; повторов без перекрытия: {asr.get('word_time_fallback_chunks')}.",
                f"- Низкая уверенность: {asr.get('low_logprob_segments')}; высокая вероятность отсутствия речи: {asr.get('high_no_speech_segments')}.",
                "- Метрики уверенности не доказывают точность каждого слова."])
        tts = summary.get("tts_quality") or {}
        if tts:
            lines.extend(["", "## Качество озвучивания", "",
                f"- Ускорено реплик: {tts.get('accelerated_phrases')}; максимальный измеренный темп: {tts.get('max_actual_speed')}; методы: {self._markdown_cell(tts.get('tempo_methods'))}.",
                f"- Измерено реплик: {tts.get('voice_metrics_phrases')}; резких спектральных различий: {tts.get('spectral_change_hints')}.",
                "- Спектральная метрика зависит от фонем и не является доказательством смены тембра; нужна проверка на слух.",
                f"- Фактические голоса: {self._markdown_cell(tts.get('actual_voices'))}."])
        pause_sync = summary.get("pause_sync") or {}
        if pause_sync:
            pause_count = int(pause_sync.get("pause_count") or 0)
            total_pause_sec = float(pause_sync.get("total_pause_sec") or 0.0)
            pause_ratio = float(pause_sync.get("pause_ratio") or 0.0)
            severe_pause_count = int(pause_sync.get("severe_pause_count") or 0)
            max_pause_sec = float(pause_sync.get("max_pause_sec") or 0.0)
            lines.extend([
                "",
                "## Качество Pause Sync",
                "",
                f"- Стоп-кадров: {pause_count}; добавлено {total_pause_sec:.2f}с ({pause_ratio * 100:.1f}% длительности исходного видео).",
                f"- Длинных пауз ≥2с: {severe_pause_count}; максимум: {max_pause_sec:.2f}с.",
            ])
            top_pauses = pause_sync.get("top_pause_segments") or []
            if top_pauses:
                preview = []
                for item in top_pauses[:5]:
                    segments = ",".join(str(value) for value in (item.get("segments") or [])) or "?"
                    preview.append(f"seg {segments}: +{float(item.get('duration_sec') or 0.0):.2f}с")
                lines.append(f"- Самые длинные: {', '.join(preview)}.")

        lines.extend([
            "",
            "## Сгруппированные проблемы",
            "",
        ])
        problems = summary.get("recent_problems") or []
        if problems:
            lines.extend([
                "| Уровень | Событие | Категория | Всего | Строк | Этап | Сообщение |",
                "|---|---|---|---:|---:|---|---|",
            ])
            for item in problems:
                lines.append(
                    "| {level} | {event} | {category} | {count} | {stored} | {stage} | {message} |".format(
                        level=self._markdown_cell(item.get("level")),
                        event=self._markdown_cell(item.get("event")),
                        category=self._markdown_cell(item.get("category") or item.get("family")),
                        count=int(item.get("occurrences_total") or item.get("count") or 1),
                        stored=int(item.get("stored_samples", 0)),
                        stage=self._markdown_cell(item.get("stage")),
                        message=self._markdown_cell(item.get("message")),
                    )
                )
        else:
            lines.append("Пока предупреждений и ошибок нет.")

        lines.extend(["", "## Карточки исправления проблем", ""])
        issue_cards = analysis.get("issue_cards") or []
        if issue_cards:
            playbooks = analysis.get("remediation_playbooks") or {}
            for index, card in enumerate(issue_cards, 1):
                evidence = card.get("confirmed_evidence") or {}
                playbook_name = card.get("playbook") or "application_exception"
                playbook = playbooks.get(playbook_name) or {}
                context = evidence.get("context") if isinstance(evidence.get("context"), dict) else {}
                tech_parts = []
                for key in ("run_id", "video_id", "segment_index", "tts_segment_index"):
                    if context.get(key) is not None:
                        tech_parts.append(f"{key}={context[key]}")
                origin = context.get("source_location") or {}
                if card.get("outcome_segment") is not None:
                    tech_parts.append(f"фраза итогового события {card['outcome_segment']}")
                frames = (evidence.get("exception") or {}).get("source_frames") or []
                if frames:
                    failure = frames[-1]
                    tech_parts.append(f"исключение {failure['file']}:{failure.get('line')} {failure.get('function')}")
                if origin.get("file"):
                    tech_parts.append(f"{origin['file']}:{origin.get('line')} {origin.get('function')}")
                if context.get("return_code") is not None or context.get("returncode") is not None:
                    tech_parts.append(f"return_code={context.get('return_code', context.get('returncode'))}")
                if context.get("ffmpeg_completed_ok") is not None:
                    tech_parts.append(f"ffmpeg_completed_ok={context.get('ffmpeg_completed_ok')}")
                if context.get("expected_video_duration_sec") is not None:
                    tech_parts.append(f"expected_video={context.get('expected_video_duration_sec')}с")
                if context.get("expected_audio_duration_sec") is not None:
                    tech_parts.append(f"expected_audio={context.get('expected_audio_duration_sec')}с")
                if context.get("source_video_fps") is not None:
                    tech_parts.append(f"source_fps={context.get('source_video_fps')}")
                if context.get("pause_count") is not None:
                    tech_parts.append(f"pause_count={context.get('pause_count')}")
                if context.get("raw_pause_total_sec") is not None:
                    tech_parts.append(f"raw_pause={context.get('raw_pause_total_sec')}с")
                if context.get("effective_video_pause_sec") is not None:
                    tech_parts.append(f"video_pause={context.get('effective_video_pause_sec')}с")
                if context.get("pause_frame_quantization_delta_sec") is not None:
                    tech_parts.append(f"pause_quant_delta={float(context.get('pause_frame_quantization_delta_sec')):+.3f}с")
                validation = context.get("validation") if isinstance(context.get("validation"), dict) else {}
                if validation.get("reason"):
                    tech_parts.append(f"validation_reason={validation.get('reason')}")
                response_validation = context.get("response_validation") if isinstance(context.get("response_validation"), dict) else {}
                if response_validation.get("reason"):
                    tech_parts.append(f"translation_response={response_validation.get('reason')}")
                if context.get("failure_kind"):
                    tech_parts.append(f"failure_kind={context.get('failure_kind')}")
                if context.get("recovery_action"):
                    tech_parts.append(f"recovery={context.get('recovery_action')}")
                for check in (validation.get("checks") or [])[:2]:
                    if not isinstance(check, dict):
                        continue
                    stream = check.get("stream") or "stream"
                    if check.get("end_delta_sec") is not None:
                        tech_parts.append(
                            f"{stream}_delta={float(check.get('end_delta_sec')):+.3f}с "
                            f"(tol={float(check.get('tolerance') or 0):.3f}с)"
                        )
                lines.extend([
                    f"### {index}. {card.get('event', 'unknown')} — {card.get('priority', 'medium')}",
                    "",
                    f"- Исход — {OUTCOMES.get(card.get('outcome'), 'не установлен')}. Первое событие №{evidence.get('first_sequence')}, последнее №{evidence.get('last_sequence')}, итог №{card.get('outcome_sequence', '—')}.",
                    f"- Сигнатура: `{card.get('signature') or 'нет'}`; всего: {int(card.get('occurrences_total') or 0)}; сохранено строк: {int(card.get('stored_samples') or 0)}.",
                    f"- Подтверждено логом: {evidence.get('message') or 'сообщение отсутствует'} Этап: `{evidence.get('stage') or 'не указан'}`.",
                    *( [f"- Технический контекст: `{' | '.join(tech_parts)}`."] if tech_parts else [] ),
                    f"- Сценарий исправления: `{playbook_name}`.",
                    f"- Гипотеза для проверки — {playbook.get('likely_cause') or 'требует анализа'}",
                    f"- Где искать в коде: `{', '.join(playbook.get('code_search') or [])}`.",
                    f"- Как исправлять: {playbook.get('recommended_fix') or ''}",
                    f"- Как проверить: {playbook.get('verification') or ''}",
                    f"- Ограничение вывода: {card.get('do_not_assume') or ''}",
                    "",
                ])
        else:
            lines.append("Карточек нет: в сессии не зарегистрированы warning/error.")
        omitted_cards = int(analysis.get("issue_cards_omitted") or 0)
        if omitted_cards:
            lines.append(
                f"\nЕщё карточек вне компактного отчёта: {omitted_cards}. Их счётчики доступны в "
                "`problem_counts_by_event`/`problem_counts_by_category`, а примеры — в `problems.jsonl`."
            )

        lines.extend(["", "## Контракт анализа для ChatGPT / Codex", ""])
        contract = analysis.get("ai_debug_contract") or {}
        lines.extend([
            f"- Цель: {contract.get('goal') or 'найти первопричину по структурированным доказательствам'}",
            f"- Правило: {contract.get('rule') or 'сначала evidence, затем гипотеза'}",
            "- Для каждой карточки сначала смотрите `event/signature/stage`, затем `confirmed_evidence.context`, потом playbook и только после этого код.",
            "- Если есть `response_validation`, `validation`, `stderr_tail`, `return_code` или traceback — это первичные технические доказательства, их нельзя заменять догадкой.",
        ])

        lines.extend(["", "## Что можно улучшить в программе", ""])
        for item in analysis.get("program_improvement_candidates") or []:
            lines.append(f"- **{item.get('priority', 'medium')} / {item.get('area', 'general')}** — {item.get('proposal', '')} Основание: {item.get('basis', '')}")
        lines.extend(["", "## Что можно улучшить в логах", ""])
        for item in analysis.get("logging_improvement_candidates") or []:
            lines.append(f"- **{item.get('priority', 'medium')}** — {item.get('proposal', '')} Основание: {item.get('basis', '')}")
        lines.extend(["", "## Самые частые события", ""])
        event_counts = sorted(
            (summary.get("event_counts_by_event") or {}).items(),
            key=lambda pair: (-int(pair[1] or 0), pair[0]),
        )[:12]
        if event_counts:
            lines.extend(f"- `{event}` — {int(count or 0)}" for event, count in event_counts)
        else:
            lines.append("События ещё не зарегистрированы.")
        lines.extend([
            "",
            "## Порядок дальнейшего анализа",
            "",
        ])
        lines.extend(f"{index}. {item}" for index, item in enumerate(analysis.get("next_checks") or [], 1))
        lines.extend([
            "",
            "## Файлы этой сессии",
            "",
            "- `summary.json` — полная компактная сводка.",
            "- `problems.jsonl` — выборка предупреждений/ошибок; точные итоги повторов находятся в `summary.json`.",
            "- `events.jsonl` — информационная временная шкала без дублей warning/error; обе JSONL объединяются по `sequence`.",
            "- `manifest.json` — схема и границы достоверности.",
            "",
            "> Автоматические предложения — кандидаты для проверки, а не доказанная первопричина.",
            "",
        ])
        return "\n".join(lines)
