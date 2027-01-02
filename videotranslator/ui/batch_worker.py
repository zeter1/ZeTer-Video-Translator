"""Method owner for App: _restore_batch_settings, _offer_batch_recovery, start, _worker."""

from __future__ import annotations

from videotranslator.core.compat_bridge import call_legacy_override

from videotranslator.ui import dialogs as messagebox
import os
import time
import traceback
import threading
from videotranslator.core.diagnostics import classify_exception, compact_exception
from videotranslator.core.cancel import CancelledError
from videotranslator.recovery.completion import (publication_hook, checkpoint_cleanup_hook,
    make_receipt, matches_receipt)
from videotranslator.recovery.stages import _identity, _digest
from videotranslator.media.mix_preview import MixTaskSnapshot
from pathlib import Path
from videotranslator.media.process import find_ffmpeg as _legacy_find_ffmpeg, find_ffprobe as _legacy_find_ffprobe
from videotranslator.media.video import output_has_video_and_audio as _legacy_output_has_video_and_audio
from videotranslator.network.translation_circuit import SharedTranslationCircuit
from videotranslator.translation.workflow import WAITING
from videotranslator.recovery.tasks import WAITING_EDGE_TTS, edge_retry_delay
from videotranslator.pipeline.translator import VideoTranslator as _legacy_VideoTranslator
from videotranslator.recovery.batch import get_batch_recovery_state_path as _legacy_get_batch_recovery_state_path, input_file_signature, save_batch_recovery_state, verify_retry_source
from videotranslator.reports.output import make_unique_output_path


def batch_summary(successful, total, waiting, failed, cancelled):
    if cancelled:
        return f"Остановлено. Готово видео: {successful} из {total}. Ожидают перевода: {waiting}."
    if waiting and not failed and successful + waiting == total:
        return (f"Распознавание завершено. Ожидают перевода: {waiting}. Готово видео: {successful}. "
                "Продолжите в разделе «Задачи» → «Перевод с ИИ».")
    if failed or successful < total:
        return (f"Готово видео: {successful} из {total}. Ошибок: {failed}. "
                f"Ожидают перевода: {waiting}.")
    return f"🏁 ИТОГ: {successful}/{total}"


def VideoTranslator(*args, **kwargs):
    return call_legacy_override('VideoTranslator', _legacy_VideoTranslator, *args, **kwargs)

def get_batch_recovery_state_path(*args, **kwargs):
    return call_legacy_override('get_batch_recovery_state_path', _legacy_get_batch_recovery_state_path, *args, **kwargs)

def find_ffmpeg(*args, **kwargs):
    return call_legacy_override('find_ffmpeg', _legacy_find_ffmpeg, *args, **kwargs)

def find_ffprobe(*args, **kwargs):
    return call_legacy_override('find_ffprobe', _legacy_find_ffprobe, *args, **kwargs)

def output_has_video_and_audio(*args, **kwargs):
    return call_legacy_override('output_has_video_and_audio', _legacy_output_has_video_and_audio, *args, **kwargs)

def _confirm_edge(app, translator, filename, voice):
    """One current file, after translation approval. A saved preference grants no network access."""
    from videotranslator.config import get_voice_options
    done = threading.Event()
    accepted = False
    def current():
        return (not app._closing and not app._cancel_event.is_set()
                and app._active_translator is translator)
    scope = getattr(translator, "_edge_consent_scope", "")
    if (isinstance(scope, str) and len(scope) == 64
            and scope == getattr(translator, "_edge_resume_consent", None) and current()):
        translator._edge_granted_scope = scope
        return True
    def ask():
        nonlocal accepted
        try:
            if current():
                label = next(k for k, v in get_voice_options("Русский").items() if v == voice)
                accepted = messagebox.askyesno("Онлайн-озвучка Edge",
                    f"{filename}\nГолос — {label}.\n\nПередать текст перевода этого видео в Microsoft "
                    "для озвучки? Видео и исходный звук останутся на компьютере. "
                    "При временных сбоях разрешён автоматический повтор того же подтверждённого "
                    "текста этим голосом, в том числе после перезапуска. При изменении текста "
                    "или голоса понадобится новое подтверждение. "
                    "При отказе сборка остановится, перевод сохранится.", parent=app.root)
        finally:
            done.set()
    if not current() or not app._safe_after(0, ask):
        return False
    while not done.wait(0.1):
        if not current():
            return False
    granted = accepted is True and current()
    if granted and isinstance(scope, str) and len(scope) == 64:
        translator._edge_granted_scope = scope
    return granted


class UIBatchWorkerMixin:
    """Focused behavior-preserving mixin extracted for AI-local navigation."""

    def _worker(self, batch_state, out_folder, voice, model, keep, volume, target_info, review, audio_settings):
# CODEX-PHASE BW1 BATCH_INIT — restore persisted batch state and counters
        entries = list(batch_state.get("files") or [])
        total = len(entries)
        successful = sum(
            isinstance(entry, dict) and str(entry.get("status") or "") == "succeeded"
            for entry in entries
        )
        cancelled = False
        log_path = self.last_log_path
        session_id = getattr(getattr(self, "problem_logger", None), "session_id", None)
        if isinstance(session_id, str) and session_id:
            batch_state["diagnostic_session_id"] = session_id
        else:
            batch_state.pop("diagnostic_session_id", None)
        owned_file_logger = self.file_logger
        task_id = str(batch_state.get("batch_id") or "")
        # App may be instantiated without its full __init__ by legacy embedders/tests.
        # Queue callbacks exist on the class via the mixin, so method presence alone
        # does not prove that persistent queue state/lock ownership is initialized.
        queue_initialized = bool(
            hasattr(self, "_task_queue_lock")
            and isinstance(getattr(self, "_task_queue_state", None), dict)
        )
        queue_owned = bool(
            queue_initialized and task_id and hasattr(self, "_on_task_batch_finished")
        )
        run_id = batch_state.get("run_id") if queue_owned else None
        progress_scope = (run_id,) if run_id is not None else ()
        def progress_callback(value, status=""):
            if run_id is None:
                self._threadsafe_progress(value, status)
            else:
                self._threadsafe_progress_for_attempt(task_id, run_id, value, status)

        batch_started_at = time.monotonic()
        receipt_settings = _digest([batch_state.get("settings") or {},
            voice, model, keep, volume, target_info, review, audio_settings])
        # Shared across all VideoTranslator instances in this batch.  If Google
        # repair hits a rate limit on one video, following videos keep using
        # local translation instead of reopening a fresh request storm.
        shared_translation_circuit = SharedTranslationCircuit()

        def safe_nonnegative_int(value, fallback=0):
            try:
                return max(0, int(value))
            except (TypeError, ValueError, OverflowError):
                return max(0, int(fallback or 0))

        def input_signature_changed(stored_input: dict, current_input: dict) -> bool:
            if not isinstance(stored_input, dict):
                return True
            if stored_input.get("size") is None:
                return False
            try:
                return (
                    int(stored_input.get("size")) != int(current_input.get("size", -1))
                    or int(stored_input.get("modified_ns", -1)) != int(current_input.get("modified_ns", -2))
                )
            except (TypeError, ValueError, OverflowError):
                # Corrupt persisted signature must never crash the whole batch. Treat
                # it as changed so stale output is not trusted for a different input.
                return True

        def verified_output(path: str) -> bool:
            path = str(path or "")
            if not path or not os.path.isfile(path):
                return False
            try:
                ffmpeg = find_ffmpeg()
                ffprobe = find_ffprobe(ffmpeg)
                return bool(ffprobe and output_has_video_and_audio(ffprobe, path, log=self._log))
            except Exception:
                return False

        def save_state_safely():
            # The primary queue is authoritative. Never treat a legacy mirror
            # write as an acknowledgement from a missing/stale/failed owner.
            if queue_initialized:
                if (not hasattr(self, "_save_task_queue_state_from_worker")
                        or self._save_task_queue_state_from_worker(batch_state) is not True):
                    return False
            legacy_saved = False
            try:
                save_batch_recovery_state(batch_state)
                legacy_saved = True
            except (OSError, TypeError, ValueError) as exc:
                self._problem(
                    "batch_recovery_save_failed",
                    level="warning",
                    message="Не удалось обновить контрольную точку пакетной обработки.",
                    batch_id=batch_state.get("batch_id") or "",
                    exception={
                        "type": type(exc).__name__,
                        "category": classify_exception(exc),
                        "message": compact_exception(exc),
                    },
                )
            return queue_initialized or legacy_saved

        def captions_for(entry):
            return entry.get("subtitle_override", (batch_state.get("settings") or {}).get("subtitles"))

        def requires_srt(entry):
            settings = captions_for(entry)
            return (isinstance(settings, dict) and settings.get("mode") in ("orig", "both")
                    and settings.get("format") == "srt")

        def receipt_for(entry):
            value = receipt_settings
            if "subtitle_override" in entry:
                value = _digest([value, entry["subtitle_override"]])
            if "voice_override" in entry:
                value = _digest([value, "voice_override", entry["voice_override"]])
            return value

        def owned_output(entry, idx):
            if requires_srt(entry) and "srt_proof" not in (entry.get("completion_receipt") or {}):
                return False
            return (matches_receipt(entry, task_id, idx, receipt_for(entry), self._cancel_event)
                    and verified_output(entry.get("output_path")))

        try:
            problem_log_path = str(self.problem_logger.problem_path) if self.problem_logger else "не создан"
            problem_summary_path = str(self.problem_logger.summary_path) if self.problem_logger else "не создан"
            problem_report_path = str(self.problem_logger.report_path) if self.problem_logger else "не создан"
            self._log(
                f"\n{'═' * 56}\n"
                f"📦 Файлов: {total}\n"
                f"🧾 Обычный лог: {log_path or 'не создан'}\n"
                f"🧩 Предупреждения и ошибки для Codex: {problem_log_path}\n"
                f"📌 Машиночитаемая сводка: {problem_summary_path}\n"
                f"📖 Краткий диагностический отчёт: {problem_report_path}\n"
                f"{'═' * 56}"
            )

# CODEX-PHASE BW2 FILE_LOOP — one durable state machine entry per input video
            for position, raw_entry in enumerate(entries, 1):
                if not isinstance(raw_entry, dict):
                    # Keep the batch alive when an old/corrupt checkpoint contains a
                    # malformed file row. Preserve a visible failed placeholder rather
                    # than crashing the worker before later valid files can run.
                    entry = {
                        "file_index": position,
                        "input": {},
                        "status": "missing",
                        "output_path": "",
                        "elapsed_sec": 0.0,
                        "last_error": "Повреждена запись файла в контрольной точке.",
                    }
                    entries[position - 1] = entry
                    batch_state["files"] = entries
                    save_state_safely()
                else:
                    entry = raw_entry

                if queue_owned and entry.get("status") == WAITING_EDGE_TTS and edge_retry_delay(entry) > 0:
                    continue
                if queue_owned and batch_state.get("edge_auto_resume") is True and entry.get("status") in {
                    "failed", "missing", "cancelled", WAITING.value
                }:
                    continue
                edge_meta = entry.get("edge_retry")
                edge_meta = edge_meta if isinstance(edge_meta, dict) else {}
                idx = safe_nonnegative_int(entry.get("file_index"), position) or position
                input_info = entry.get("input") if isinstance(entry.get("input"), dict) else {}
                file_path = str(input_info.get("path") or "")
                if str(entry.get("status") or "") == "succeeded":
                    existing_output = str(entry.get("output_path") or "")
                    source_changed = False
                    if file_path and os.path.isfile(file_path):
                        source_changed = input_signature_changed(input_info, input_file_signature(file_path))
                    try:
                        receipt_ok = (owned_output(entry, idx) if "completion_receipt" in entry or requires_srt(entry)
                                      else verified_output(existing_output))
                    except CancelledError:
                        cancelled = True
                        break
                    if receipt_ok and not source_changed:
                        continue
                    successful = max(0, successful - 1)
                    entry.update({
                        "status": "pending",
                        "last_error": (
                            "Исходник изменился после предыдущего успеха; файл будет обработан заново."
                            if source_changed else
                            "Ранее успешный результат отсутствует или не прошёл повторную проверку; "
                            "файл будет обработан заново."
                        ),
                    })
                    save_state_safely()
                    self._problem(
                        "batch_verified_output_lost",
                        level="warning",
                        message=(
                            "Исходное видео изменилось после предыдущего успешного результата; "
                            "старый MP4 больше не считается результатом текущего входа."
                            if source_changed else
                            "Ранее отмеченный успешным MP4 отсутствует или больше невалиден; "
                            "элемент возвращён в обработку."
                        ),
                        file_index=idx,
                        files_total=total,
                        input_path=os.path.abspath(file_path) if file_path else "",
                        output_path=os.path.abspath(existing_output) if existing_output else "",
                        source_changed=source_changed,
                    )
                if self._cancel_event.is_set():
                    cancelled = True
                    break

                if hasattr(self, "_task_worker_file_started"):
                    self._safe_after(0, self._task_worker_file_started, task_id, idx, total, file_path, *progress_scope)
                self._log(f"\n[{idx}/{total}] ▶ {os.path.basename(file_path)}")
                file_started_at = time.monotonic()
                replacement = entry.pop("requested_source", None)
                if replacement and not batch_state.get("external") and entry.get("status") == "missing":
                    file_path = str(replacement)
                if not file_path or not os.path.isfile(file_path):
                    # A passthrough move can leave only the receipt and destination.
                    try:
                        recovered_output = owned_output(entry, idx)
                    except CancelledError:
                        cancelled = True
                        break
                    if recovered_output:
                        entry.update(status="succeeded", elapsed_sec=0.0, last_error="")
                        if not save_state_safely():
                            entry["status"] = "processing"
                            raise OSError("completion queue commit failed")
                        successful += 1
                        self._problem("batch_file_finished", file_index=idx, files_total=total,
                                      input_path=os.path.abspath(file_path) if file_path else "",
                                      output_path=entry.get("output_path") or "", success=True,
                                      resumed_verified_output=True, file_status="succeeded", elapsed_sec=0.0)
                        continue
                    entry.update({
                        "status": "missing",
                        "elapsed_sec": 0.0,
                        "last_error": "Исходник не найден. Нажмите «Повторить», чтобы проверить путь.",
                    })
                    save_state_safely()
                    self._log(f"⚠️ Входной файл недоступен: {file_path or '<путь не записан>'}")
                    self._problem(
                        "batch_file_finished",
                        level="warning",
                        message="Файл пропущен: входной путь недоступен.",
                        file_index=idx,
                        files_total=total,
                        input_path=os.path.abspath(file_path) if file_path else "",
                        output_path=entry.get("output_path") or "",
                        success=False,
                        missing=True,
                        file_status="missing",
                        elapsed_sec=0.0,
                    )
                    continue

                base = os.path.splitext(os.path.basename(file_path))[0]
                stored_input = dict(input_info)
                verified_identity = None
                if queue_owned or replacement or "source_proof" in entry:
                    try:
                        current_input, proof, verified_identity = verify_retry_source(
                            entry, file_path, self._cancel_event)
                    except CancelledError:
                        cancelled = True
                        break
                    except (OSError, ValueError, TypeError, KeyError):
                        entry.update(status="missing", last_error=(
                            "Не удалось подтвердить исходное видео. Проверьте путь и содержимое файла."))
                        save_state_safely()
                        self._problem("batch_source_unverified", level="warning", file_index=idx)
                        continue
                    entry["source_proof"] = proof
                else:
                    current_input = input_file_signature(file_path)
                input_changed = (bool(replacement) or input_signature_changed(stored_input, current_input))
                output_path = str(entry.get("output_path") or "")
                if input_changed:
                    # Старый результат относится к другой версии входа. Не перезаписываем
                    # его и не считаем завершённым — ниже будет выбрано новое уникальное имя.
                    output_path = ""
                if output_path and os.path.exists(output_path):
                    try:
                        verified_existing = owned_output(entry, idx)
                    except CancelledError:
                        cancelled = True
                        break
                    if verified_existing:
                        successful += 1
                        entry.update({
                            "status": "succeeded",
                            "elapsed_sec": 0.0,
                            "last_error": "",
                        })
                        if not save_state_safely():
                            entry["status"] = "processing"
                            successful -= 1
                            raise OSError("completion queue commit failed")
                        self._problem(
                            "batch_file_recovered_from_verified_output",
                            message="Найден и проверен готовый MP4 прерванной задачи; повторная обработка не нужна.",
                            file_index=idx,
                            files_total=total,
                            input_path=os.path.abspath(file_path),
                            output_path=os.path.abspath(output_path),
                        )
                        self._problem(
                            "batch_file_finished",
                            message="Обработка файла уже была успешно завершена до прерывания.",
                            file_index=idx,
                            files_total=total,
                            input_path=os.path.abspath(file_path),
                            output_path=os.path.abspath(output_path),
                            success=True,
                            resumed_verified_output=True,
                            elapsed_sec=0.0,
                        )
                        continue
                    output_path = ""
                if output_path and requires_srt(entry) and os.path.lexists(Path(output_path).with_suffix(".srt")):
                    output_path = ""
                if not output_path:
                    style = captions_for(entry) or {}
                    suffix = {"orig": "_sub", "both": "_voice_sub"}.get(style.get("mode"), "")
                    output_path = make_unique_output_path(
                        out_folder,
                        base,
                        target_info.get("suffix", "_TR") + suffix,
                        ".mp4",
                        **({"with_srt": True} if requires_srt(entry) else {}),
                    )
                if self._cancel_event.is_set():
                    cancelled = True
                    break
                entry.pop("completion_receipt", None)
                entry.update({
                    "input": current_input,
                    "status": "processing",
                    "output_path": os.path.abspath(output_path),
                    "last_error": "",
                })
                if not save_state_safely() and queue_owned:
                    raise OSError("source verification was not durably committed")
                self._problem(
                    "batch_file_started",
                    message="Пакет перешёл к следующему видео.",
                    file_index=idx,
                    files_total=total,
                    input_path=os.path.abspath(file_path),
                    output_path=os.path.abspath(output_path),
                )

# CODEX-PHASE BW3 RUN_VIDEO — construct pipeline and process current file
                translator = VideoTranslator(
                    self._log,
                    progress_callback,
                    self._cancel_event,
                    review_callback=self.review_translations,
                    problem_cb=self._problem,
                    network_notice_cb=self._threadsafe_network_notice,
                )
                translator.shared_translation_circuit = shared_translation_circuit
                translator._queue_file_index = idx
                translator._queue_task_id = task_id
                file_audio_settings = audio_settings
                override = entry.get("voice_override")
                if isinstance(override, dict):
                    from videotranslator.models.catalog import voice_model
                    if override.get("mode") not in {"remaining", "all"} or not voice_model(override.get("voice", "")):
                        raise ValueError("Invalid local voice override")
                    file_audio_settings = dict(audio_settings or {}, voice_mode="piper",
                                               preferred_piper_voice=override["voice"],
                                               local_piper_fallback=True, auto_ru=False)
                    translator._voice_switch = dict(override)
                    self._problem("tts_user_voice_switch", file_index=idx, old_voice=voice,
                                  new_voice=override["voice"], mode=override["mode"])
                self._active_translator = translator
                if (file_audio_settings or {}).get("voice_mode") == "edge":
                    translator._edge_queue_defer = queue_owned
                    translator._edge_retry_round = min(5, safe_nonnegative_int(edge_meta.get("retry_round"), 0))
                    translator._edge_resume_consent = edge_meta.get("consent_scope", "")
                    prior_indices = edge_meta.get("ready_indices", [])
                    translator._edge_previous_ready_indices = prior_indices if isinstance(prior_indices, list) else []
                    translator.confirm_edge = lambda name, code, owner=translator: _confirm_edge(self, owner, name, code)
                source_identity = _identity(Path(file_path))
                if verified_identity is not None and source_identity != verified_identity:
                    raise OSError("Source changed after verification")

                def record_publication(candidate, destination, kind, *, subtitle_proof=None):
                    if batch_state.get("external") is True and getattr(translator, "external_guard", None):
                        translator.external_guard()
                    receipt = make_receipt(task_id, idx, current_input, receipt_for(entry),
                                           source_identity, candidate, destination, kind, self._cancel_event)
                    if verified_identity is not None and receipt["source_proof"] != entry["source_proof"]:
                        raise OSError("Source content changed during processing")
                    if requires_srt(entry):
                        if not subtitle_proof:
                            raise OSError("Отсутствует контрольная сумма подготовленных субтитров.")
                        receipt["srt_proof"] = subtitle_proof
                    previous_output = entry["output_path"]
                    entry["completion_receipt"] = receipt
                    entry["output_path"] = receipt["output_path"]
                    if not save_state_safely():
                        entry.pop("completion_receipt", None)
                        entry["output_path"] = previous_output
                        raise OSError("publication intent was not durably committed")
                    return receipt["output_proof"]

                cleanups = []
                token = publication_hook.set(record_publication)
                cleanup_token = checkpoint_cleanup_hook.set(cleanups)
                try:
                    mix_kwargs = {}
                    if (queue_owned and total == 1 and isinstance(audio_settings, dict)
                            and audio_settings.get("mix_preview") is True
                            and type(audio_settings.get("voice_artifact_version")) is int
                            and audio_settings["voice_artifact_version"] == 1
                            and audio_settings.get("auto_ru") is not True):
                        mix_kwargs = dict(mix_preview=self.review_mix,
                            mix_preview_state=MixTaskSnapshot(task_id, idx, entry, save_state_safely))
                    if batch_state.get("external") is True:
                        mix_kwargs = {"external": True}
                    if captions_for(entry):
                        mix_kwargs["subtitles"] = captions_for(entry)
                    if batch_state.get("settings", {}).get("reuse_translation") is True:
                        mix_kwargs["reuse_translation"] = True
                    file_ok = translator.process(
                        file_path,
                        output_path,
                        voice,
                        model,
                        keep,
                        volume,
                        target_info=target_info,
                        review_before_tts=review,
                        audio_settings=file_audio_settings,
                        **mix_kwargs,
                    )
                    effective_output_path = str(getattr(translator, "completed_output_path", "") or output_path)
                    deferred = getattr(translator, "last_edge_deferred", None)
                    if queue_owned and isinstance(deferred, dict) and not self._cancel_event.is_set():
                        delay = min(120.0, max(1.0, float(deferred["retry_after_sec"])))
                        scope = getattr(translator, "_edge_granted_scope", "")
                        entry["edge_retry"] = {
                            "retry_at": time.time() + delay,
                            "retry_round": min(5, safe_nonnegative_int(deferred.get("retry_round"), 0)),
                            "ready": safe_nonnegative_int(deferred.get("ready"), 0),
                            "ready_indices": deferred.get("ready_indices", []),
                            "checked_ready": safe_nonnegative_int(deferred.get("checked_ready"), 0),
                            "total": safe_nonnegative_int(deferred.get("total"), 0),
                            "first_failed_segment": deferred.get("first_failed_segment"),
                            "consent_scope": scope if isinstance(scope, str) and len(scope) == 64 else "",
                        }
                        entry.update(status=WAITING_EDGE_TTS, last_error="")
                        if batch_state.get("external") is True and getattr(translator, "external_job_id", None):
                            entry["external_job"] = translator.external_job_id
                    elif file_ok is WAITING:
                        entry.pop("edge_retry", None)
                        entry.update(status=WAITING.value, external_job=translator.external_job_id,
                                     output_path="", last_error="")
                    elif file_ok:
                        entry.pop("edge_retry", None)
                        successful += 1
                        if batch_state.get("external") is True and getattr(translator, "external_job_id", None):
                            entry["external_job"] = translator.external_job_id
                        output_path = effective_output_path
                        entry.update({
                            "status": "succeeded",
                            "output_path": os.path.abspath(output_path),
                            "last_error": "",
                        })
                    else:
                        entry.pop("edge_retry", None)
                        self._log(f"⚠️ Файл не обработан: {file_path}")
                        reason = getattr(translator, "last_file_error", "")
                        entry.update({
                            "status": "cancelled" if self._cancel_event.is_set() else "failed",
                            "last_error": "Обработка отменена." if self._cancel_event.is_set() else (
                                reason if isinstance(reason, str) and reason else "Файл не обработан."),
                        })
                    entry["elapsed_sec"] = round(time.monotonic() - file_started_at, 3)
                    self._problem(
                        "batch_file_finished",
                        level="info" if file_ok or file_ok is WAITING or entry["status"] == WAITING_EDGE_TTS else "warning",
                        message=("Задача ожидает Edge TTS." if entry["status"] == WAITING_EDGE_TTS
                                 else "Обработка файла закончена."),
                        file_index=idx,
                        files_total=total,
                        input_path=os.path.abspath(file_path),
                        output_path=os.path.abspath(output_path),
                        success=file_ok is not WAITING and bool(file_ok),
                        file_status=entry["status"],
                        elapsed_sec=entry["elapsed_sec"],
                    )
                except Exception as exc:
                    # Защита на случай, если ошибка вылетит выше process().
                    self._log(f"\n❌ НЕОЖИДАННАЯ ОШИБКА ФАЙЛА: {file_path}")
                    self._log(f"{type(exc).__name__}: {exc}")
                    self._log(traceback.format_exc())
                    entry.pop("edge_retry", None)
                    entry.update({
                        "status": "failed",
                        "elapsed_sec": round(time.monotonic() - file_started_at, 3),
                        "last_error": compact_exception(exc, max_len=1000),
                    })
                    try:
                        if self.problem_logger:
                            self.problem_logger.write_exception(
                                "unexpected_batch_file_exception",
                                exc,
                                message="Исключение вышло выше защиты обработки одного видео.",
                                file_index=idx,
                                files_total=total,
                                input_path=os.path.abspath(file_path),
                                output_path=os.path.abspath(output_path),
                                elapsed_sec=round(time.monotonic() - file_started_at, 3),
                            )
                    except Exception:
                        pass
                    self._problem(
                        "batch_file_finished",
                        level="error",
                        message="Обработка файла завершилась неожиданным исключением.",
                        file_index=idx,
                        files_total=total,
                        input_path=os.path.abspath(file_path),
                        output_path=os.path.abspath(output_path),
                        success=False,
                        elapsed_sec=entry["elapsed_sec"],
                    )
                finally:
                    publication_hook.reset(token)
                    checkpoint_cleanup_hook.reset(cleanup_token)
                    if self._active_translator is translator:
                        self._active_translator = None
                    self._safe_after(0, self._close_vpn_notice)
                    committed = save_state_safely()
                    receipt = entry.get("completion_receipt")
                    if entry.get("status") == "succeeded" and receipt:
                        if not committed:
                            entry["status"] = "processing"
                            successful = max(0, successful - 1)
                            raise OSError("completion queue commit failed")
                        if queue_owned and cleanups and hasattr(self, "_release_completed_checkpoints"):
                            try:
                                self._release_completed_checkpoints(task_id, idx, receipt, cleanups)
                            except Exception as exc:
                                self._problem("completed_checkpoint_cleanup_failed",
                                              level="warning", exception=compact_exception(exc))

                if queue_owned and isinstance(getattr(translator, "last_edge_deferred", None), dict) and translator.last_edge_deferred.get("voice_switch_requested"):
                    break
                if queue_owned and hasattr(self, "_set_progress_for_task"):
                    self._safe_after(300, self._set_progress_for_task, task_id, 0, "", *progress_scope)
                else:
                    self._safe_after(300, self._set_progress, 0, "")

            if self._cancel_event.is_set():
                cancelled = True

# CODEX-PHASE BW4 FINALIZE_BATCH — persist final status and notify UI
            pending = sum(
                not isinstance(entry, dict) or str(entry.get("status") or "") != "succeeded"
                for entry in entries
            )
            failed = sum(
                not isinstance(entry, dict)
                or str(entry.get("status") or "") in {"failed", "missing"}
                for entry in entries
            )
            waiting = sum(isinstance(e, dict) and e.get("status") == WAITING.value for e in entries)
            edge_waiting = sum(isinstance(e, dict) and e.get("status") == WAITING_EDGE_TTS for e in entries)
            batch_state["status"] = (
                "completed" if successful == total else "cancelled" if cancelled
                else WAITING_EDGE_TTS if edge_waiting else WAITING.value if waiting == pending else "incomplete"
            )
            if not edge_waiting:
                batch_state.pop("edge_auto_resume", None)
            save_state_safely()
            self._resume_batch_state = None if successful == total else batch_state

            summary = batch_summary(successful, total, waiting, failed, cancelled)
            if edge_waiting:
                summary += f"\nОжидают восстановления Edge TTS: {edge_waiting}. Повтор автоматически."
            if failed and batch_state.get("diagnostic_session_id"):
                summary += "\nДля разбора ошибки откройте «Задачи» → «Подробности» → «Диагностика ZIP»."
            self._log(
                f"\n{'═' * 56}\n"
                f"{summary}\n"
                f"📁 Результаты: {out_folder}\n"
                f"🧾 Лог: {log_path or 'не создан'}\n"
                f"{'═' * 56}"
            )
            self._problem(
                "batch_finished",
                level="info" if successful == total or batch_state["status"] in {WAITING.value, WAITING_EDGE_TTS} else "warning",
                message=("Пакет ожидает внешнего перевода." if batch_state["status"] == WAITING.value
                         else "Пакетная обработка завершена."),
                successful=successful,
                total=total,
                failed=failed,
                pending=pending,
                waiting=waiting,
                edge_waiting=edge_waiting,
                batch_status=batch_state["status"],
                cancelled=cancelled,
                elapsed_sec=round(time.monotonic() - batch_started_at, 3),
                output_dir=os.path.abspath(out_folder),
                normal_log=log_path,
            )
            has_errors = successful + waiting + edge_waiting < total and not cancelled
            status_text = "Отменено" if cancelled else ("Завершено с ошибками" if has_errors else "Завершено")
            if batch_state["status"] == WAITING.value:
                status_text = "Ожидает перевода"
            elif batch_state["status"] == WAITING_EDGE_TTS:
                status_text = "Ожидание Edge TTS"
            if queue_owned and hasattr(self, "_set_progress_for_task"):
                self._safe_after(0, self._set_progress_for_task, task_id, 0, status_text, *progress_scope)
            else:
                self._safe_after(0, self._set_progress, 0, status_text)
            if queue_owned:
                self._safe_after(
                    0,
                    self._on_task_batch_finished,
                    task_id,
                    batch_state,
                    successful,
                    total,
                    cancelled,
                )
            else:
                self._safe_after(0, self._set_busy, False)
                dialog_title = "Отменено" if cancelled else ("Есть ошибки" if has_errors else "Готово")
                dialog_message = (
                    f"Прервано. Успешно: {successful}/{total}\n🧾 Лог: {log_path}"
                    if cancelled else
                    f"Обработано: {successful}/{total}\n📁 {out_folder}\n🧾 Лог: {log_path}"
                )
                if batch_state["status"] == WAITING.value:
                    dialog_title = "Ожидает перевода"
                    dialog_message = "Откройте «Перевод с ИИ», чтобы скачать задания."
                elif successful < total:
                    dialog_message += "\n\nНезавершённые файлы сохранены. Их можно продолжить при следующем запуске."
                self._safe_after(0, messagebox.showinfo, dialog_title, dialog_message)
        except Exception as exc:
            self._log("\n❌ КРИТИЧЕСКАЯ ОШИБКА РАБОЧЕГО ПОТОКА")
            self._log(f"{type(exc).__name__}: {exc}")
            self._log(traceback.format_exc())
            batch_state["status"] = "worker_failed"
            save_state_safely()
            self._resume_batch_state = batch_state
            try:
                if self.problem_logger:
                    self.problem_logger.write_exception(
                        "worker_thread_crashed",
                        exc,
                        message="Критическая ошибка пакетного рабочего потока.",
                        elapsed_sec=round(time.monotonic() - batch_started_at, 3),
                        normal_log=log_path,
                    )
            except Exception:
                pass
            if queue_owned and hasattr(self, "_set_progress_for_task"):
                self._safe_after(0, self._set_progress_for_task, task_id, 0, "Ошибка", *progress_scope)
            else:
                self._safe_after(0, self._set_progress, 0, "Ошибка")
            if queue_owned and hasattr(self, "_on_task_worker_crashed"):
                self._safe_after(
                    0,
                    self._on_task_worker_crashed,
                    task_id,
                    batch_state,
                    f"Произошла ошибка. Подробности сохранены в логе:\n{log_path or 'лог не создан'}",
                )
            else:
                self._safe_after(0, self._set_busy, False)
                self._safe_after(
                    0,
                    messagebox.showerror,
                    "Ошибка",
                    f"Произошла ошибка. Подробности сохранены в логе:\n{log_path or 'лог не создан'}",
                )
        finally:
            try:
                if owned_file_logger:
                    owned_file_logger.close()
            except Exception:
                pass
