"""Method owner for VideoTranslator: build_timeline, _mix_in_batches, _amix_batch, _amix_wavs, _mix_numpy, _create_silence."""

from __future__ import annotations

from videotranslator.core.compat_bridge import call_legacy_override

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import hashlib
import traceback
from collections import Counter
from videotranslator.tts.pronunciation import russian_speech
from videotranslator.translation.context import concise_speech
import os
from videotranslator.config import MIN_INSERTED_PAUSE, PAUSE_FINISH_MARGIN, TTS_CACHE_SCHEMA_VERSION, TTS_FINAL_VOICE_REPAIR_MAX_SEGMENTS, TTS_PREPARED_CACHE_SCHEMA_VERSION, TTS_PREPARE_WORKERS
from videotranslator.core.cancel import CancelledError
from videotranslator.core.diagnostics import classify_exception, compact_exception, exception_chain, redact_diagnostic_text
from videotranslator.core.timefmt import fmt_time
from videotranslator.config import voice_artifact_version
from videotranslator.media.audio import calc_audio_work_timeout, master_neutral_voice_audio, master_voice_audio as _legacy_master_voice_audio, sample_voice_audio_metrics
from videotranslator.media.process import run_subprocess as _legacy_run_subprocess
from videotranslator.network.http import progressive_retry_delay
from videotranslator.pipeline.tts_generate import EdgeTTSDeferred, SelectedEdgeRecoveryBudget
from videotranslator.sync.pause import calc_quality_slot, merge_nearby_pause_plan, normalize_tts_text, sanitize_pause_plan, distribute_long_pause


def master_voice_audio(*args, **kwargs):
    return call_legacy_override('master_voice_audio', _legacy_master_voice_audio, *args, **kwargs)

def run_subprocess(*args, **kwargs):
    return call_legacy_override('run_subprocess', _legacy_run_subprocess, *args, **kwargs)

class TimelineBuildMixin:
    """Focused behavior-preserving mixin extracted for AI-local navigation."""

    def build_timeline(self, segments: list, video_dur: float, voice: str) -> tuple[str, list, float]:
        total = len(segments or [])
        if total == 0:
            raise RuntimeError("Нет сегментов для озвучки.")

        # Сортировка важна для расчёта следующей реплики и использования естественных пауз.
        segments = sorted((dict(seg) for seg in segments), key=lambda seg: float(seg.get("start", 0.0)))

        self.log(f"   ⚙️ PAUSE SYNC Quality: обработка {total} сегментов...")
        automatic = self.audio_settings.get("auto_ru") is True and self.target_info.get("code") == "ru"
        if automatic:
            density = [len(str(seg.get("translated") or ""))/max(.5, seg["end"]-seg["start"])
                       for seg in segments if not seg.get("skip_tts")]
            dense = sum(value > 17 for value in density)
            self.speech_speed_limit = 1.20 if density and dense * 3 >= len(density) else 1.15
            self.log(f"   Плотных реплик {dense} из {len(density)}. "
                     f"Автоматический предел темпа ×{self.speech_speed_limit:.2f}")
        self.log(
            f"   🎧 Лимит ускорения голоса: максимум x{self.speech_speed_limit:.2f}; "
            "выше — стоп-кадр видео, без обрезки слов"
        )
        ready_segments = []
        pause_plan = []
        accumulated_pause = 0.0
        self._tts_allow_gtts_fallback = False
        self._tts_fallback_reason = ""

        with self.tts_stats_lock:
            self.tts_gtts_segments = set()
            self.tts_stats = {
                "requested": total,
                "created": 0,
                "skipped": 0,
                "failed": 0,
                "cache_hits": 0,
                "edge_cache_hits": 0,
                "prepared_cache_hits": 0,
                "edge_created": 0,
                "edge_bypassed": 0,
                "edge_deferred": 0,
                "gtts_fallback": 0,
                "gtts_retries": 0,
                "gtts_prepared_cache_hits": 0,
                "recovered_on_second_pass": 0,
            }

# CODEX-PHASE TL1 PLAN_JOBS — derive per-segment timing slots
        is_russian = self.target_info.get("code") == "ru"
        self._voice_mode = self.audio_settings.get("voice_mode", "auto") if is_russian else "auto"
        self._selected_edge_recovery_budget = SelectedEdgeRecoveryBudget(
            defer_enabled=self.__dict__.get("_edge_queue_defer", False),
            initial_round=self.__dict__.get("_edge_retry_round", 0),
        )
        self._locked_piper = ""
        if self._voice_mode == "piper":
            self._locked_piper = self.audio_settings.get("preferred_piper_voice") or "piper-dmitri-ru"
            self.hybrid_translation_settings["local_piper_fallback"] = True
        jobs = []
        for zero_index, seg in enumerate(segments):
            i = zero_index + 1
            if seg.get("skip_tts") is True:
                self._increment_tts_stat("skipped")
                continue
            start = float(seg.get("start", 0.0))
            end = float(seg.get("end", 0.0))
            spoken_slot, target_slot, hard_slot = calc_quality_slot(segments, zero_index, video_dur)
            raw = seg.get("translated") or ""
            if is_russian:
                if getattr(self, "course_topic", "") and not seg.get("manual"):
                    raw = concise_speech(raw, hard_slot)
                raw = russian_speech(raw, self.audio_settings.get("pronunciation", ""))
            text = normalize_tts_text(raw)
            if not text:
                self.log(f"      ⏭️ [{i}] пропуск: пустой перевод")
                self._increment_tts_stat("skipped")
                continue
            jobs.append((zero_index, i, seg, text, start, end, spoken_slot, target_slot, hard_slot))

        if not jobs:
            raise RuntimeError("Нужна хотя бы одна фраза для озвучки.")
        jobs_by_index = {job[1]: job for job in jobs}
        self._tts_total_jobs = len(jobs)
        budget = self._selected_edge_recovery_budget

        ready_indices = set()
        previous_ready = set()
        scope = self.__dict__.get("_edge_granted_scope")
        if scope and scope == self.__dict__.get("_edge_resume_consent"):
            previous_ready = {i for i in self.__dict__.get("_edge_previous_ready_indices", [])
                              if type(i) is int and i in jobs_by_index}

        def ready_count():
            return len(ready_indices)

        def check_selected_edge():
            if self._voice_mode != "edge":
                return
            deferred = budget.deferral()
            if deferred:
                deferred["retry_after_sec"] = max(deferred["retry_after_sec"], self.edge_network_guard.seconds_until_probe())
                known_ready = sorted(ready_indices | previous_ready)
                deferred.update(ready=len(known_ready), ready_indices=known_ready,
                                checked_ready=ready_count(), total=len(jobs))
                raise EdgeTTSDeferred(deferred)
            if budget.permanent_error:
                raise RuntimeError(f"Ошибка онлайн-озвучки Edge TTS: {budget.permanent_error}. Готовые реплики сохранены; голос не заменён.")

        def report_prepared():
            count = ready_count()
            label = f"Озвучено {count}/{len(jobs)} реплик"
            if self._voice_mode == "edge" and budget.recovering():
                delay = max(budget.seconds_until_retry(), self.edge_network_guard.seconds_until_probe())
                label = f"Ожидание Edge TTS: {count}/{len(jobs)} реплик. Повтор через {int(delay + .999)} с"
            self.set_progress(55 + int(count / max(1, len(jobs)) * 28), label)

        self._problem(
            "tts_parallel_preparation_started",
            message="Начата параллельная подготовка сегментов озвучки.",
            segments=len(jobs),
            workers=TTS_PREPARE_WORKERS,
            cache_dir=str(self.tts_cache.directory),
            speed_limit=self.speech_speed_limit,
        )

# CODEX-PHASE TL2 PARALLEL_TTS — bounded parallel preparation
        prepared = {}
        preparation_failures = []
        # Establish the fallback before starting thousands of concurrent requests.
        if (is_russian and jobs and voice.startswith("ru-") and self._voice_mode in {"auto", "piper", "edge"}):
            _, i, _, text, _, _, _, slot, hard = jobs[0]
            # For unattended jobs prefer an installed Russian voice. A failing
            # local preflight must not prevent the normal online fallback path.
            prefer_local = (automatic and self._voice_mode == "auto"
                            and self.hybrid_translation_settings.get("local_piper_fallback", True))
            self._edge_preflight_active = self._voice_mode == "edge"
            try:
                if prefer_local:
                    self._voice_mode = "piper"
                first = self._prepare_tts_segment(text, voice, i, slot, hard)
                if prefer_local and not first[0]:
                    self._voice_mode = "auto"
                    first = self._prepare_tts_segment(text, voice, i, slot, hard)
            except CancelledError:
                raise
            except Exception as exc:
                self.log(f"      Не удалось подготовить первую фразу ({type(exc).__name__})")
                self._problem("tts_first_segment_failed", level="warning", tts_segment_index=i,
                              voice=voice, exception={"type": type(exc).__name__,
                              "category": classify_exception(exc), "message": compact_exception(exc, max_len=1000),
                              "chain": exception_chain(exc),
                              "traceback": redact_diagnostic_text(traceback.format_exc())})
                if prefer_local:
                    self._voice_mode = "auto"
                first = (None, 0.0, {})
            finally:
                self._edge_preflight_active = False
            prepared[i] = first
            if first[0]:
                ready_indices.add(i)
            report_prepared()
            if not first[0]:
                budget.close_voice_switch_window()
                check_selected_edge()
            if first[0]:
                provider = first[2].get("source_provider")
                if provider == "piper":
                    self._voice_mode = "piper"
                    self._locked_piper = first[2].get("actual_voice", "")
                    self.log(f"   Диктор для всего видео — {self._locked_piper}")
                    self.set_progress(55, f"Озвучка всего видео — {self._locked_piper}")
            elif self._voice_mode == "edge":
                raise RuntimeError("Не удалось подготовить первую реплику Edge TTS. Причина записана в журнале; голос не заменён.")
            elif self._voice_mode != "auto":
                raise RuntimeError("Закреплённый голос недоступен. Проверьте голос во вкладке «Модели».")
            else:
                preparation_failures.append(i)
        # Keep only a bounded window of futures. When the service is deferred,
        # finish in-flight requests and never mark unsubmitted segments as failed.
        with ThreadPoolExecutor(max_workers=TTS_PREPARE_WORKERS, thread_name_prefix="tts-prepare") as executor:
            remaining = iter(job for job in jobs if job[1] not in prepared)
            pending = {}

            def submit_next():
                if self._voice_mode == "edge" and budget.is_stopped():
                    return
                job = next(remaining, None)
                if job is not None:
                    _zero_index, i, _seg, text, _start, _end, _spoken_slot, target_slot, hard_slot = job
                    pending[executor.submit(self._prepare_tts_segment, text, voice, i, target_slot, hard_slot)] = job

            for _ in range(TTS_PREPARE_WORKERS):
                submit_next()
            while pending:
                self._check_cancel()
                done, _ = wait(pending, timeout=1.0, return_when=FIRST_COMPLETED)
                if not done:
                    if self._voice_mode == "edge" and budget.recovering():
                        report_prepared()
                    continue
                for future in sorted(done, key=lambda item: pending[item][1]):
                    job = pending.pop(future)
                    _zero_index, i, _seg, text, _start, _end, _spoken_slot, _target_slot, _hard_slot = job
                    try:
                        final_path, tts_dur, stats = future.result()
                        prepared[i] = (final_path, tts_dur, stats)
                        if final_path:
                            ready_indices.add(i)
                        if not final_path and not (self._voice_mode == "edge" and budget.is_stopped()):
                            preparation_failures.append(i)
                    except CancelledError:
                        raise
                    except Exception as exc:
                        preparation_failures.append(i)
                        prepared[i] = (None, 0.0, {})
                        self.log(f"      TTS-сегмент {i} не подготовлен: {compact_exception(exc)}")
                        self._problem(
                            "tts_segment_failed", level="warning",
                            message="Первый проход подготовки TTS-сегмента завершился исключением.",
                            tts_segment_index=i, voice=voice, text_length=len(text),
                            text_sha256=hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest(),
                            exception={"type": type(exc).__name__, "category": classify_exception(exc),
                                       "message": compact_exception(exc, max_len=1000),
                                       "chain": exception_chain(exc),
                                       "traceback": redact_diagnostic_text(traceback.format_exc())},
                        )
                    report_prepared()
                    self._problem("tts_preparation_progress", completed=ready_count(), total=len(jobs))
                    submit_next()
        budget.close_voice_switch_window()
        check_selected_edge()
        preparation_failures.sort()

# CODEX-PHASE TL3 RECOVERY — sequential retry and controlled gTTS fallback
# CODEX-PHASE TL3A EDGE_RECOVERY — sequential selected-voice recovery for first-pass failures
        if preparation_failures and self._voice_mode == "edge":
            raise RuntimeError(f"Edge TTS: не удалось подготовить реплики {', '.join(map(str, preparation_failures[:10]))}. "
                               "Подробная причина в журнале; готовые реплики сохранены, голос не заменён.")
        if preparation_failures and self._voice_mode == "piper":
            raise RuntimeError(f"Голос {self._locked_piper or voice} недоступен для фразы {preparation_failures[0]}. "
                               "Готовые реплики сохранены, другой голос не подставлен.")
        if preparation_failures:
            first_pass_failures = list(dict.fromkeys(preparation_failures))
            first_failed_job = jobs_by_index[first_pass_failures[0]]
            decision = self._await_selected_voice_or_fallback(
                first_failed_job[3],
                voice,
                first_failed_job[1],
            )
            fallback_allowed = decision == "gtts_allowed"
            self.log(
                f"   🔁 TTS-восстановление: повторяю {len(first_pass_failures)} сегментов "
                + (
                    "по одному через резервный gTTS..."
                    if fallback_allowed
                    else "по одному выбранным голосом Edge TTS..."
                )
            )
            self._problem(
                "tts_recovery_pass_started",
                level="warning",
                message="Начат последовательный второй проход по TTS-сегментам после сетевых сбоев.",
                failed_indices=first_pass_failures,
                edge_storm_active=self.edge_network_guard.is_active(),
                gtts_storm_active=self.gtts_network_guard.is_active(),
                fallback_allowed=fallback_allowed,
                decision=decision,
            )
            remaining_failures = []
            consecutive_recovery_failures = 0
            for recovery_no, index in enumerate(first_pass_failures, 1):
                self._check_cancel()
                job = jobs_by_index[index]
                _zero_index, i, _seg, text, _start, _end, _spoken_slot, target_slot, hard_slot = job
                self.set_progress(
                    82,
                    f"Восстановление озвучки {recovery_no}/{len(first_pass_failures)} (сегмент {i})...",
                )
                failed_this_attempt = False
                try:
                    final_path, tts_dur, stats = self._prepare_tts_segment(
                        text, voice, i, target_slot, hard_slot
                    )
                    if final_path:
                        prepared[i] = (final_path, tts_dur, stats)
                        self._increment_tts_stat("recovered_on_second_pass")
                        consecutive_recovery_failures = 0
                    else:
                        remaining_failures.append(i)
                        failed_this_attempt = True
                except CancelledError:
                    raise
                except Exception as exc:
                    remaining_failures.append(i)
                    failed_this_attempt = True
                    self._problem(
                        "tts_recovery_segment_failed",
                        level="warning",
                        message="Повторная подготовка TTS-сегмента завершилась исключением.",
                        tts_segment_index=i,
                        recovery_attempt=recovery_no,
                        exception={
                            "type": type(exc).__name__,
                            "category": classify_exception(exc),
                            "message": compact_exception(exc, max_len=1000),
                            "chain": exception_chain(exc),
                            "traceback": redact_diagnostic_text(traceback.format_exc()),
                        },
                    )
                if failed_this_attempt:
                    consecutive_recovery_failures += 1
                    # NetworkStormGuard сам выполняет длительную передышку и контрольные
                    # запросы. Здесь нужна лишь короткая пауза после текущего реального
                    # сбоя, а не после каждого следующего успешного сегмента.
                    if (
                        recovery_no < len(first_pass_failures)
                        and not self.edge_network_guard.is_active()
                    ):
                        self._sleep_or_cancel(
                            progressive_retry_delay(
                                consecutive_recovery_failures,
                                base=0.5,
                                maximum=4.0,
                            )
                        )

            preparation_failures = remaining_failures

            # Edge мог ответить на контрольный запрос, но снова сорваться на следующих
            # фразах. Не запускаем ещё один многоминутный цикл: после уже выполненного
            # защитного ожидания разрешаем gTTS только для оставшихся сегментов.
# CODEX-PHASE TL3B CONTROLLED_GTTS_FALLBACK — bounded fallback only after Edge preservation/recovery
            if preparation_failures and not self._tts_allow_gtts_fallback:
                self._enable_gtts_fallback("edge_failed_after_successful_probe")
                fallback_indices = list(preparation_failures)
                remaining_failures = []
                with self.tts_stats_lock:
                    gtts_before_fallback_pass = int(self.tts_stats.get("gtts_fallback", 0))
                self.log(
                    f"   ↩️ Финальный восстановительный проход Edge-кэш/gTTS: "
                    f"{len(fallback_indices)} оставшихся сегментов..."
                )
                self._problem(
                    "tts_final_fallback_pass_started",
                    level="warning",
                    message=(
                        "После защитного ожидания Edge снова нестабилен; запущен ограниченный "
                        "проход через готовый Edge-кэш и, только при необходимости, gTTS."
                    ),
                    failed_indices=fallback_indices,
                    voice=voice,
                    fallback_reason=self._tts_fallback_reason,
                    recovery_sources=["prepared_edge_cache", "edge_cache", "gtts"],
                    voice_may_differ_possible=True,
                )
                for fallback_no, index in enumerate(fallback_indices, 1):
                    self._check_cancel()
                    job = jobs_by_index[index]
                    _zero_index, i, _seg, text, _start, _end, _spoken_slot, target_slot, hard_slot = job
                    self.set_progress(
                        83,
                        f"Резервная озвучка {fallback_no}/{len(fallback_indices)} (сегмент {i})...",
                    )
                    try:
                        final_path, tts_dur, stats = self._prepare_tts_segment(
                            text, voice, i, target_slot, hard_slot
                        )
                        if final_path:
                            prepared[i] = (final_path, tts_dur, stats)
                            self._increment_tts_stat("recovered_on_second_pass")
                        else:
                            remaining_failures.append(i)
                    except CancelledError:
                        raise
                    except Exception as exc:
                        remaining_failures.append(i)
                        self._problem(
                            "tts_final_fallback_segment_failed",
                            level="warning",
                            message="Не удалось восстановить сегмент ни из Edge-кэша, ни через резервный gTTS.",
                            tts_segment_index=i,
                            fallback_attempt=fallback_no,
                            exception={
                                "type": type(exc).__name__,
                                "category": classify_exception(exc),
                                "message": compact_exception(exc, max_len=1000),
                                "chain": exception_chain(exc),
                            },
                        )
                preparation_failures = remaining_failures
                with self.tts_stats_lock:
                    gtts_after_fallback_pass = int(self.tts_stats.get("gtts_fallback", 0))
                gtts_used_in_pass = max(0, gtts_after_fallback_pass - gtts_before_fallback_pass)
                self._problem(
                    "tts_final_fallback_pass_finished",
                    level="error" if preparation_failures else "info",
                    message="Финальный восстановительный проход Edge-кэш/gTTS завершён.",
                    requested=len(fallback_indices),
                    recovered=len(fallback_indices) - len(preparation_failures),
                    remaining_failed=len(preparation_failures),
                    failed_indices=preparation_failures,
                    gtts_segments_used=gtts_used_in_pass,
                    voice_may_differ=bool(gtts_used_in_pass),
                )

            self._problem(
                "tts_recovery_pass_finished",
                level="error" if preparation_failures else "info",
                message="Последовательный второй проход TTS завершён.",
                requested=len(first_pass_failures),
                recovered=len(first_pass_failures) - len(preparation_failures),
                remaining_failed=len(preparation_failures),
                failed_indices=preparation_failures,
            )

# CODEX-PHASE TL3C VOICE_CONSISTENCY_REPAIR — best-effort replacement of final gTTS audio
        with self.tts_stats_lock:
            final_gtts_indices = sorted(self.tts_gtts_segments)
        if final_gtts_indices and not preparation_failures:
            repair_candidates = final_gtts_indices[:TTS_FINAL_VOICE_REPAIR_MAX_SEGMENTS]
            first_index = repair_candidates[0]
            first_job = jobs_by_index.get(first_index)
            probe_ok = False
            if first_job is not None:
                self.log(
                    f"   🎙️ Проверяю Edge TTS перед выравниванием тембра "
                    f"({len(final_gtts_indices)} резервных gTTS-фраз)..."
                )
                probe_ok = self._probe_edge_voice_once(first_job[3], voice, first_index)

            repaired_to_edge = 0
            attempted_repairs = 0
            repair_stopped_reason = "probe_failed" if not probe_ok else ""
            if probe_ok:
                previous_fallback_allowed = self._tts_allow_gtts_fallback
                self._tts_allow_gtts_fallback = False
                self._problem(
                    "tts_voice_consistency_repair_started",
                    message="Edge TTS восстановился; начата финальная замена резервных gTTS-фраз выбранным голосом.",
                    candidates_total=len(final_gtts_indices),
                    candidates_limited=len(repair_candidates),
                    voice=voice,
                )
                try:
                    for repair_no, index in enumerate(repair_candidates, 1):
                        self._check_cancel()
                        job = jobs_by_index.get(index)
                        if job is None:
                            continue
                        _zero_index, i, _seg, text, _start, _end, _spoken_slot, target_slot, hard_slot = job
                        attempted_repairs += 1
                        self.set_progress(84, f"Выравнивание голоса {repair_no}/{len(repair_candidates)} (сегмент {i})...")
                        try:
                            final_path, tts_dur, stats = self._prepare_tts_segment(
                                text, voice, i, target_slot, hard_slot
                            )
                        except CancelledError:
                            raise
                        except Exception as exc:
                            repair_stopped_reason = "segment_exception"
                            self._problem(
                                "tts_voice_consistency_repair_segment_failed",
                                level="warning",
                                message="Финальная замена gTTS-фразы выбранным голосом завершилась исключением; дальнейший repair-pass остановлен.",
                                tts_segment_index=i,
                                repair_attempt=repair_no,
                                exception={
                                    "type": type(exc).__name__,
                                    "category": classify_exception(exc),
                                    "message": compact_exception(exc, max_len=1000),
                                    "chain": exception_chain(exc),
                                },
                            )
                            break
                        if final_path and stats.get("source_provider") == "edge_tts":
                            prepared[i] = (final_path, tts_dur, stats)
                            repaired_to_edge += 1
                            self._increment_tts_stat("gtts_repaired_to_edge")
                            continue
                        repair_stopped_reason = "edge_unavailable_during_repair"
                        break
                finally:
                    self._tts_allow_gtts_fallback = previous_fallback_allowed
                    self._finish_edge_voice_preservation(reason="final_voice_repair_finished")

            with self.tts_stats_lock:
                remaining_gtts = len(self.tts_gtts_segments)
                self.tts_stats["voice_repair_probe_success"] = bool(probe_ok)
                self.tts_stats["voice_repair_attempted"] = attempted_repairs
                self.tts_stats["voice_repair_remaining_gtts"] = remaining_gtts
            if repaired_to_edge:
                self.log(
                    f"   ✅ Тембр выровнен: {repaired_to_edge} резервных фраз заменено "
                    f"на {voice}; осталось gTTS: {remaining_gtts}."
                )
            elif not probe_ok:
                self.log("   ℹ️ Edge TTS всё ещё нестабилен; дополнительное ожидание не добавляю, сохраняю готовую озвучку.")
            self._problem(
                "tts_voice_consistency_repair_finished",
                level="warning" if remaining_gtts else "info",
                message="Финальная проверка однородности голоса завершена.",
                probe_success=bool(probe_ok),
                candidates_total=len(final_gtts_indices),
                attempted=attempted_repairs,
                repaired_to_edge=repaired_to_edge,
                remaining_gtts=remaining_gtts,
                stopped_reason=repair_stopped_reason,
                voice=voice,
            )

# CODEX-PHASE TL3D READY_TIMELINE — place prepared speech on timeline and derive pause deficits
        previous_end = 0.0
        voice_counts = Counter()
        tempo_counts = Counter()
        max_speed = 1.0
        voice_metrics_count = spectral_changes = 0
        previous_metrics = {}
        speech_ends = []
        last_speech_end = 0.0
        for segment in segments:
            last_speech_end = max(last_speech_end, float(segment["end"]))
            speech_ends.append(last_speech_end)
        for job in jobs:
            zero_index, i, seg, _text, start, end, spoken_slot, _target_slot, hard_slot = job
            final_path, tts_dur, stats = prepared.get(i, (None, 0.0, {}))
            if not final_path:
                self._problem("tts_phrase_missing", level="warning", stage="tts", tts_segment_index=i,
                              original_start_sec=round(start, 3), original_end_sec=round(end, 3))
                self._increment_tts_stat("failed")
                continue

            self._increment_tts_stat("created")
            provider = stats.get("source_provider") or "unknown"
            voice_counts[(provider, stats.get("actual_voice") or provider)] += 1
            shifted_start = start + accumulated_pause
            if is_russian and zero_index and previous_end and getattr(self, "course_topic", ""):
                # A continuous explanation can borrow a small amount of free time
                # from the previous sentence. Never move a word over earlier speech.
                previous = segments[zero_index-1]
                if start - previous["end"] <= 0.35:
                    available = max(0.0, shifted_start - previous_end - .09)
                    advance = min(.24, available, max(0., tts_dur + PAUSE_FINISH_MARGIN - hard_slot))
                    shifted_start -= advance
                    hard_slot += advance
            previous_end = shifted_start + tts_dur
            delay_ms = int(max(0.0, shifted_start) * 1000)
            ready_segments.append((delay_ms, final_path))

            # Сначала используется весь естественный промежуток до следующей фразы.
            # Только оставшийся дефицит превращается в стоп-кадр у конца этого промежутка.
            pause_extra = max(0.0, (tts_dur + PAUSE_FINISH_MARGIN) - hard_slot)
            if pause_extra >= MIN_INSERTED_PAUSE:
                freeze_at_original = min(float(video_dur), shifted_start - accumulated_pause + hard_slot)
                distributed = distribute_long_pause(freeze_at_original, pause_extra, i,
                                                    speech_ends[zero_index])
                pause_plan.extend(distributed)
                if len(distributed) > 1:
                    self._problem("pause_long_gap_split", stage="tts", tts_segment_index=i,
                                  original_start_sec=round(start, 3), original_end_sec=round(end, 3),
                                  pause_extra_sec=round(pause_extra, 3), insertions=len(distributed))
                accumulated_pause += pause_extra

            metrics = sample_voice_audio_metrics(final_path)
            if metrics:
                voice_metrics_count += 1
            speed = float(stats.get("total_speed") or 1.0)
            max_speed = max(max_speed, speed)
            if speed > 1.025:
                tempo_counts[stats.get("tempo_method") or "native_rate"] += 1
            actual_voice = stats.get("actual_voice") or provider
            centroid = metrics.get("sampled_spectral_centroid_hz") or 0
            previous_centroid = previous_metrics.get("sampled_spectral_centroid_hz") or 0
            spectral_change = bool(centroid and previous_centroid and previous_metrics.get("voice") == actual_voice
                                   and max(centroid, previous_centroid)/min(centroid, previous_centroid) >= 2.5)
            if spectral_change:
                spectral_changes += 1
            self._problem("tts_phrase_quality", stage="tts", tts_segment_index=i,
                          original_start_sec=round(start,3), original_end_sec=round(end,3),
                          provider=provider, voice=actual_voice, base_duration_sec=stats.get("base_duration_sec"),
                          final_duration_sec=round(tts_dur,3), speed=speed,
                          tempo_method=stats.get("tempo_method"), native_rate=stats.get("native_rate"),
                          effective_speed_limit=stats.get("effective_speed_limit"),
                          pause_extra_sec=round(pause_extra,3), spectral_change_hint=spectral_change,
                          **metrics)
            previous_metrics = dict(metrics, voice=actual_voice)
            details = [f"{provider} · {actual_voice}"]
            natural_gap_used = max(0.0, hard_slot - spoken_slot)
            if natural_gap_used > 0.08:
                details.append(f"естественная пауза +{natural_gap_used:.2f}с")
            if stats.get("native_rate", 0):
                details.append(f"Edge rate +{stats['native_rate']}%")
            if abs(stats.get("tempo", 1.0) - 1.0) > 0.025:
                method = stats.get("tempo_method") or "tempo"
                details.append(f"{method} x{stats['tempo']:.2f}")
            if pause_extra >= MIN_INSERTED_PAUSE:
                details.append(f"⏸ стоп-кадр +{pause_extra:.2f}с в естественном промежутке")

            details_text = " | " + ", ".join(details) if details else ""
            self.log(
                f"      ✅ [{i}/{total}] {fmt_time(start)}→{fmt_time(end)} "
                f"слот={spoken_slot:.2f}с окно={hard_slot:.2f}с tts={tts_dur:.2f}с "
                f"speed≤x{stats.get('total_speed', 1.0):.2f}{details_text}"
            )

# CODEX-PHASE TL3E TTS_SUMMARY — publish provider/cache/recovery outcome and enforce completeness
        with self.tts_stats_lock:
            self.tts_stats["selected_voice"] = voice
            self.tts_stats["gtts_fallback_reason"] = self._tts_fallback_reason
            piper_total = sum(n for (p, _), n in voice_counts.items() if p == "piper")
            self.tts_stats["piper_segments"] = piper_total
            self.tts_stats["actual_voices"] = [{"provider": p, "voice": model, "count": n}
                                               for (p, model), n in voice_counts.items()]
            self.tts_stats["voice_consistency"] = (
                "mixed_gtts_fallback" if self.tts_stats.get("gtts_fallback", 0)
                else "mixed_user_voice_switch" if self.__dict__.get("_voice_switch") and piper_total and len(voice_counts)>1
                else "mixed_piper_fallback" if piper_total and len(voice_counts)>1
                else "piper_only" if piper_total else "selected_voice_only"
            )
            self.tts_stats["cache_schema_version"] = TTS_CACHE_SCHEMA_VERSION
            self.tts_stats["prepared_cache_schema_version"] = TTS_PREPARED_CACHE_SCHEMA_VERSION
            self.tts_stats["tempo_methods"] = dict(tempo_counts)
            self.tts_stats["accelerated_phrases"] = sum(tempo_counts.values())
            self.tts_stats["max_actual_speed"] = round(max_speed, 4)
            self.tts_stats["voice_metrics_phrases"] = voice_metrics_count
            self.tts_stats["spectral_change_hints"] = spectral_changes
            tts_summary = dict(self.tts_stats)
        self.log(
            "   📊 TTS: "
            f"создано {tts_summary.get('created', 0)} / "
            f"пропущено {tts_summary.get('skipped', 0)} / "
            f"ошибок {tts_summary.get('failed', 0)} / "
            f"резервный gTTS {tts_summary.get('gtts_fallback', 0)} / "
            f"из постоянного кэша {tts_summary.get('cache_hits', 0)} / "
            f"восстановлено вторым проходом {tts_summary.get('recovered_on_second_pass', 0)}"
        )
        if piper_total:
            self.log("   Фактические голоса — " + ", ".join(
                f"{model} ({n})" for (_, model), n in voice_counts.items()))
        if tts_summary.get("gtts_fallback", 0):
            self.log(
                "   ⚠️ Часть оставшихся фраз создана резервным gTTS после ожидания Edge; "
                "тембр этих фраз может отличаться от выбранного голоса."
            )
        self._problem(
            "tts_summary",
            level="error" if preparation_failures else "info",
            message="Итог подготовки TTS-сегментов.",
            **tts_summary,
            failed_indices=preparation_failures,
            workers=TTS_PREPARE_WORKERS,
            cache_dir=str(self.tts_cache.directory),
        )
        self._finish_edge_voice_preservation(
            reason="tts_stage_finished",
            notify_action="stage_finished",
        )

        if preparation_failures:
            preview = ", ".join(str(index) for index in preparation_failures[:20])
            raise RuntimeError(
                f"Не удалось создать озвучку для {len(preparation_failures)} сегментов ({preview}). "
                "Уже созданные фразы сохранены в постоянном TTS-кэше; после перезапуска работа продолжится без их повторной загрузки."
            )

        if not ready_segments:
            raise RuntimeError("Нет ни одного успешно обработанного TTS-сегмента.")

# CODEX-PHASE TL4 PAUSE_PLAN — validate/merge stop-frame insertions
        pause_count_before = len(sanitize_pause_plan(pause_plan, video_dur))
        pause_plan = merge_nearby_pause_plan(pause_plan, video_dur, segments)
        total_pause_sec = sum(float(item.get("duration", 0.0)) for item in pause_plan)
        self._problem(
            "pause_plan_optimized",
            message="Близкие стоп-кадры безопасно объединены внутри естественных промежутков.",
            before=pause_count_before,
            after=len(pause_plan),
            merged=max(0, pause_count_before - len(pause_plan)),
            total_pause_sec=round(total_pause_sec, 3),
        )
        severe_pauses = sorted(
            (item for item in pause_plan if float(item.get("duration", 0.0)) >= 2.0),
            key=lambda item: float(item.get("duration", 0.0)),
            reverse=True,
        )
        top_pause_segments = [
            {
                "segments": list(item.get("segments") or []),
                "at_sec": round(float(item.get("at", 0.0)), 3),
                "duration_sec": round(float(item.get("duration", 0.0)), 3),
            }
            for item in severe_pauses[:10]
        ]
        pause_ratio = (total_pause_sec / float(video_dur)) if float(video_dur) > 0 else 0.0
        self._problem(
            "pause_sync_quality_summary",
            message="Сводка качества Pause Sync: объём добавленных стоп-кадров и самые длинные дефициты речи.",
            pause_count=len(pause_plan),
            total_pause_sec=round(total_pause_sec, 3),
            source_video_duration_sec=round(float(video_dur), 3),
            pause_ratio=round(pause_ratio, 5),
            severe_pause_count=len(severe_pauses),
            max_pause_sec=round(max((float(item.get("duration", 0.0)) for item in pause_plan), default=0.0), 3),
            top_pause_segments=top_pause_segments,
            speed_limit=self.speech_speed_limit,
        )
        final_dur = float(video_dur) + total_pause_sec
        if pause_plan:
            self.log(f"   ⏸️ Будет добавлено стоп-кадров: {len(pause_plan)}, новая длительность: {fmt_time(final_dur)}")

        self.log(f"\n   🎛️ Смешивание {len(ready_segments)} сегментов...")
# CODEX-PHASE TL5 MIX_MASTER — mix ordered segments and master voice track
        mixed = self._mix_in_batches(ready_segments, final_dur)
        return self._master_timeline_voice(mixed, final_dur), pause_plan, final_dur

    def _master_timeline_voice(self, mixed, final_dur):
        neutral = voice_artifact_version(self.audio_settings) == 1
        mastered = os.path.join(self.temp_dir, "final_voice_neutral_v1.wav" if neutral else "final_voice_master.wav")
        master_timeout = calc_audio_work_timeout(final_dur, min_timeout=240, factor=0.60, extra=180)
        master = master_neutral_voice_audio if neutral else master_voice_audio
        return master(
            self.ffmpeg,
            mixed,
            mastered,
            self.log,
            cancel_event=self.cancel,
            timeout=master_timeout,
            audio_settings=self.audio_settings,
        )
