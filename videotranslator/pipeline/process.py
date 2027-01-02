"""VideoTranslator orchestration and full per-video process workflow."""

from __future__ import annotations

from videotranslator.core.compat_bridge import call_legacy_override

import errno
import hashlib
import math
import os
from pathlib import Path
import shutil
import tempfile
import time
import traceback
import secrets
from videotranslator.config import DEFAULT_TARGET_LANGUAGE, EDGE_TTS_MAX_TIMEOUT_SEC, EDGE_TTS_MIN_TIMEOUT_SEC, EDGE_VOICE_PRESERVE_SEC, EDGE_VOICE_PROBE_INTERVAL_SEC, NETWORK_CONNECT_TIMEOUT_SEC, NETWORK_READ_TIMEOUT_SEC, TOTAL_MAX_SPEECH_SPEED, TRANSLATION_BATCH_MAX_CHARS, TRANSLATION_BATCH_MAX_SEGMENTS, TRANSLATION_CHECKPOINT_EVERY, TRANSLATION_PROGRESS_EVERY, TRANSLATION_PROVIDER_FAILURE_STREAK_LIMIT, TRANSLATION_PROVIDER_RETRY_COOLDOWN_SEC, TRANSLATION_RATE_LIMIT_COOLDOWN_SEC, TTS_CACHE_MAX_BYTES, TTS_CACHE_ORPHAN_RETENTION_HOURS, TTS_CACHE_PREPARED_RETENTION_HOURS, TTS_CACHE_RECOVERY_RETENTION_DAYS, TTS_CACHE_SCHEMA_VERSION, TTS_CACHE_TARGET_BYTES, TTS_PREPARED_CACHE_SCHEMA_VERSION, get_target_language, normalize_audio_settings
from videotranslator.core.cancel import CancelledError
from videotranslator.pipeline.tts_generate import EdgeTTSDeferred
from videotranslator.diagnostics.evidence import exception_locations
from videotranslator.diagnostics.quality import translation_flags
from videotranslator.translation.workflow import Job, WAITING, Outcome
from videotranslator.core.diagnostics import classify_exception, compact_exception, exception_chain, redact_diagnostic_text
from videotranslator.core.timefmt import fmt_time
from videotranslator.core.paths import get_translation_glossary_path, get_translation_checkpoints_dir, work_directory
from videotranslator.config import voice_artifact_version
from videotranslator.recovery.stages import StageRecovery, build_audio_recovery_settings
from videotranslator.recovery.completion import prepare_publication, register_checkpoint_cleanup
from videotranslator.diagnostics.heartbeat import ActivityHeartbeat
from videotranslator.media.audio import calc_audio_work_timeout
from videotranslator.media.probe import select_audio_stream
from videotranslator.media.final_video import FinalVideoSaveError, resolve_preview_plan, resolve_mix_ducking
from videotranslator.media.mix_preview import MixPreviewSession, should_review_mix
from dataclasses import replace
from videotranslator.media.process import find_ffmpeg as _legacy_find_ffmpeg, find_ffprobe as _legacy_find_ffprobe
from videotranslator.media.video import assemble_final_video as _legacy_assemble_final_video, extract_audio_for_whisper as _legacy_extract_audio_for_whisper, get_media_duration as _legacy_get_media_duration
from videotranslator.recovery.translation import load_translation_checkpoint, translation_checkpoint_path as _legacy_translation_checkpoint_path, translation_segment_key
from videotranslator.reports.output import write_subtitle_files as _legacy_write_subtitle_files, write_translated_text_file as _legacy_write_translated_text_file, write_translation_report as _legacy_write_translation_report
from videotranslator.speech.whisper import get_whisper_model as _legacy_get_whisper_model, is_cuda_available, looks_like_russian_text, summarize_transcription_quality, transcribe_video
from videotranslator.sync.pause import merge_short_segments
from videotranslator.translation.batching import split_translation_batches, context_window_metadata
from videotranslator.translation.glossary import Glossary
from videotranslator.translation.context import (detect_topic, join_sentences, subtitle_segments, polish_course,
                                                   resolve_topic_profile, legacy_topic_for_profile)
from videotranslator.translation.quality_checker import review_flags
from videotranslator.translation.quality import inspect_translation_response


def find_ffmpeg(*args, **kwargs):
    return call_legacy_override('find_ffmpeg', _legacy_find_ffmpeg, *args, **kwargs)

def find_ffprobe(*args, **kwargs):
    return call_legacy_override('find_ffprobe', _legacy_find_ffprobe, *args, **kwargs)

def get_media_duration(*args, **kwargs):
    return call_legacy_override('get_media_duration', _legacy_get_media_duration, *args, **kwargs)

def extract_audio_for_whisper(*args, **kwargs):
    return call_legacy_override('extract_audio_for_whisper', _legacy_extract_audio_for_whisper, *args, **kwargs)

def get_whisper_model(*args, **kwargs):
    return call_legacy_override('get_whisper_model', _legacy_get_whisper_model, *args, **kwargs)

def translation_checkpoint_path(*args, **kwargs):
    return call_legacy_override('translation_checkpoint_path', _legacy_translation_checkpoint_path, *args, **kwargs)

def write_translated_text_file(*args, **kwargs):
    return call_legacy_override('write_translated_text_file', _legacy_write_translated_text_file, *args, **kwargs)

def assemble_final_video(*args, **kwargs):
    return call_legacy_override('assemble_final_video', _legacy_assemble_final_video, *args, **kwargs)

def _assemble_with_mixer_settings(audio_settings, *args, **kwargs):
    # Legacy facades/extensions need not accept new keywords for old tasks.
    marker = voice_artifact_version(audio_settings)
    if marker == 1:
        kwargs.update(voice_artifact_version=marker,
                      voice_volume_pct=normalize_audio_settings(audio_settings)["voice_volume_pct"])
    requested = audio_settings.get("duck_original")
    if type(requested) is bool:
        kwargs["duck_original"] = requested
    return assemble_final_video(*args, **kwargs)


def write_translation_report(*args, **kwargs):
    return call_legacy_override('write_translation_report', _legacy_write_translation_report, *args, **kwargs)

def write_subtitle_files(*args, **kwargs):
    return call_legacy_override('write_subtitle_files', _legacy_write_subtitle_files, *args, **kwargs)


def _passthrough_output_path(input_path: str, requested_output_path: str) -> str:
    """Preserve the source container when a Russian video needs no translation."""
    source_suffix = Path(input_path).suffix
    requested = Path(requested_output_path)
    candidate = requested if not source_suffix or source_suffix.lower() == requested.suffix.lower() else requested.with_suffix(source_suffix)
    if not candidate.exists():
        return str(candidate)

    index = 2
    while True:
        numbered = candidate.with_name(f"{candidate.stem}_{index}{candidate.suffix}")
        if not numbered.exists():
            return str(numbered)
        index += 1


def _move_source_video(input_path: str, output_path: str, cancel_event=None, *, keep_source=False) -> str:
    """Move without overwrite; a cross-volume copy remains cancellable and fail-safe."""
    source = Path(input_path)
    destination = Path(output_path)
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    if destination.exists():
        raise FileExistsError(f"Файл результата уже существует: {destination}")

    source_size = source.stat().st_size
    destination.parent.mkdir(parents=True, exist_ok=True)
    copy_needed = keep_source
    if not keep_source:
        try:
            os.rename(source, destination)
        except OSError as exc:
            copy_needed = exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17
            if not copy_needed:
                raise
    if copy_needed:
        fd, partial_name = tempfile.mkstemp(
            prefix=f".{destination.stem}.vt-moving-",
            suffix=".partial",
            dir=str(destination.parent),
        )
        os.close(fd)
        partial = Path(partial_name)
        try:
            with source.open("rb") as src, partial.open("wb") as dst:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise CancelledError()
                    block = src.read(8 * 1024 * 1024)
                    if not block:
                        break
                    dst.write(block)
                dst.flush()
                os.fsync(dst.fileno())

            if partial.stat().st_size != source_size:
                raise OSError("Размер временной копии видео не совпадает с исходником.")
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            if destination.exists():
                raise FileExistsError(f"Файл результата уже существует: {destination}")
            try:
                os.link(partial, destination)
                partial.unlink()
            except OSError:
                if destination.exists():
                    raise FileExistsError(f"Файл результата уже существует: {destination}")
                os.rename(partial, destination)

            if not keep_source:
                try:
                    source.unlink()
                except Exception:
                    try:
                        destination.unlink()
                    except Exception:
                        pass
                    raise
        finally:
            try:
                partial.unlink(missing_ok=True)
            except Exception:
                pass

    try:
        moved_size = destination.stat().st_size
    except OSError:
        moved_size = -1
    if moved_size != source_size:
        try:
            if not source.exists() and destination.exists():
                os.rename(destination, source)
        except Exception:
            pass
        raise OSError("Перемещённое видео не прошло проверку размера.")
    return str(destination)


class ProcessMixin:
    """Focused behavior-preserving mixin extracted for AI-local navigation."""

    def process(self, input_path: str, output_path: str, voice: str, model_size: str,
                keep_original: bool, orig_vol_pct: int, target_info: dict | None = None,
                review_before_tts: bool = False, audio_settings: dict | None = None, *,
                mix_preview=None, mix_preview_state=None, external=False, subtitles=None, reuse_translation=False) -> bool | Outcome:
        video = None
        tts_clip = None
        final_audio = None
        output_clip = None
        process_started_at = time.monotonic()
        checkpoint_path = None
        checkpoint_segments = None
        pipeline_succeeded = False
        preserve_temp = False
        stage_recovery = None
        audio_recovery_settings = None

        self.completed_output_path = ""
        self.last_file_error = ""
        self.last_edge_deferred = None
        self._edge_consent_scope = ""
        self._edge_granted_scope = ""
        self._local_translation_route_available = None

        try:
            self.target_info = dict(target_info or get_target_language(DEFAULT_TARGET_LANGUAGE))
            from videotranslator.subtitles import options
            captions = options(subtitles, strict=True)
            original = captions["mode"] == "orig"
            captioned = captions["mode"] != "dub"
            self.audio_settings = normalize_audio_settings(audio_settings)
            job = None
            self.external_guard = None
            if external:
                online = self.audio_settings.get("voice_mode") == "edge"
                self.audio_settings.update(auto_ru=False, voice_mode="edge" if online else "piper",
                                           local_piper_fallback=not online, mix_preview=False)
                mix_preview = mix_preview_state = None
            automatic = self.audio_settings.get("auto_ru") is True and self.target_info.get("code") == "ru"
            auto_asr = external and model_size == "auto"
            explicit_tiny = model_size == "tinyasr"
            prefer_tiny = False
            if auto_asr:
                from videotranslator.speech.local_asr import select_automatic
                prefer_tiny, model_size, reason = select_automatic(is_cuda_available())
                self.log(f"   Автовыбор распознавания · {reason}")
            elif model_size == "auto":
                from videotranslator.speech.whisper import automatic_whisper_model
                model_size = automatic_whisper_model(is_cuda_available())
            if original:
                mix_preview = mix_preview_state = None
            if automatic:
                review_before_tts = False
            translation_quality = self.audio_settings.get("translation_quality", "fast")
            context_online_consent = (translation_quality == "smart"
                                      and self.audio_settings.get("translation_context_online_consent") is True)
            self.hybrid_translation_settings = {
                "quality_mode": translation_quality,
                "local_first": translation_quality != "fast" or bool(self.audio_settings.get("hybrid_local_first", True)),
                "auto_install_argos_pairs": translation_quality != "offline" and bool(self.audio_settings.get("auto_install_argos_pairs", True)),
                "local_piper_fallback": bool(self.audio_settings.get("local_piper_fallback", True)),
                "preferred_piper_voice": str(self.audio_settings.get("preferred_piper_voice") or "piper-dmitri-ru"),
            }
            self.speech_speed_limit = float(self.audio_settings.get("speech_speed_limit", TOTAL_MAX_SPEECH_SPEED))
            self.selected_voice = str(voice or "")
            self.source_language = ""
            glossary = Glossary(get_translation_glossary_path())
            glossary_prompt = glossary.build_whisper_prompt()
            if glossary.items:
                self.log(
                    f"   📚 Терминологический словарь: {len(glossary.items)} записей; "
                    + ("подсказка для Whisper включена" if glossary_prompt else "подсказка для Whisper пуста")
                )
                self._problem(
                    "translation_glossary_loaded",
                    message="Терминологический словарь подключён к распознаванию/переводу.",
                    entries=len(glossary.items),
                    whisper_prompt_chars=len(glossary_prompt),
                )
            with self.edge_voice_lock:
                self.edge_voice_preservation_active = False
                self.edge_voice_deadline = 0.0
                self.edge_voice_probe_requested.clear()
                self.edge_voice_fallback_requested.clear()
                self.edge_voice_fallback_request_reason = ""
                self._tts_allow_gtts_fallback = False
                self._tts_fallback_reason = ""
            self._close_translation_client()
            self.current_input_path = os.path.abspath(input_path)
            self.current_stage = "initialization"
            try:
                input_stat = os.stat(input_path)
                input_details = {"size": input_stat.st_size, "modified_ns": input_stat.st_mtime_ns}
            except OSError:
                input_details = {}
            self._problem(
                "file_pipeline_started",
                message="Начата обработка видео.",
                output_path=os.path.abspath(output_path),
                input=input_details,
                settings={
                    "result_mode": captions["mode"],
                    "subtitle_format": captions["format"] if captioned else None,
                    "reuse_translation": bool(reuse_translation),
                    "voice": voice,
                    "whisper_model": model_size,
                    "target_language": self.target_info.get("code"),
                    "review_before_tts": bool(review_before_tts),
                    "keep_original_audio": bool(keep_original),
                    "original_volume_pct": int(orig_vol_pct),
                    "audio": {k:v for k,v in self.audio_settings.items() if k != "pronunciation"},
                    "network_timeout_sec": {
                        "connect": NETWORK_CONNECT_TIMEOUT_SEC,
                        "read": NETWORK_READ_TIMEOUT_SEC,
                        "edge_tts_min": EDGE_TTS_MIN_TIMEOUT_SEC,
                        "edge_tts_max": EDGE_TTS_MAX_TIMEOUT_SEC,
                    },
                    "vpn_tolerant_tts": {
                        "parallel_edge_requests": 2,
                        "parallel_gtts_requests": 2,
                        "selected_voice_first": True,
                        "edge_voice_preserve_sec": 0,
                        "edge_storm_bypass_to_gtts": True,
                        "gtts_only_after_wait_or_user_confirmation": False,
                        "automatic_provider_failover": True,
                        "user_action_required": False,
                        "edge_probe_interval_sec": EDGE_VOICE_PROBE_INTERVAL_SEC,
                        "edge_recovery_stable_sec": 30,
                        "sequential_recovery_pass": True,
                        "cache_schema_version": TTS_CACHE_SCHEMA_VERSION,
                        "prepared_cache_schema_version": TTS_PREPARED_CACHE_SCHEMA_VERSION,
                    },
                    "tts_cache_cleanup": {
                        "release_after_successful_mp4": True,
                        "keep_compact_mp3_after_failure_or_cancel": True,
                        "recovery_retention_days": TTS_CACHE_RECOVERY_RETENTION_DAYS,
                        "prepared_retention_hours": TTS_CACHE_PREPARED_RETENTION_HOURS,
                        "orphan_retention_hours": TTS_CACHE_ORPHAN_RETENTION_HOURS,
                        "max_bytes": TTS_CACHE_MAX_BYTES,
                        "target_bytes": TTS_CACHE_TARGET_BYTES,
                    },
                },
            )

            try:
                cache_maintenance = self.tts_cache.cleanup_stale_entries()
            except Exception as exc:
                cache_maintenance = {
                    "deleted_entries": 0,
                    "deleted_files": 0,
                    "freed_bytes": 0,
                    "remaining_bytes": None,
                    "errors": [compact_exception(exc, max_len=1000)],
                }
            if cache_maintenance.get("deleted_files") or cache_maintenance.get("errors"):
                freed_mb = cache_maintenance.get("freed_bytes", 0) / (1024 ** 2)
                self.log(
                    "   🧹 Обслуживание TTS-кэша: "
                    f"удалено файлов {cache_maintenance.get('deleted_files', 0)}, "
                    f"освобождено {freed_mb:.1f} МБ"
                )
                self._problem(
                    "tts_cache_maintenance_finished",
                    level="warning" if cache_maintenance.get("errors") else "info",
                    message="Удалены старые, лишние или незавершённые записи TTS-кэша.",
                    retention_days=TTS_CACHE_RECOVERY_RETENTION_DAYS,
                    prepared_retention_hours=TTS_CACHE_PREPARED_RETENTION_HOURS,
                    max_bytes=TTS_CACHE_MAX_BYTES,
                    target_bytes=TTS_CACHE_TARGET_BYTES,
                    **cache_maintenance,
                )

            self.log(f"\n{'─' * 58}")
            self.log(f"🎬 {os.path.basename(input_path)}")
            if original:
                self.log("   Оригинальный звук и субтитры перевода. Озвучка и паузы выключены.")
            else:
                self.log(
                    f"🎙️ {voice}  |  🧠 {model_size}  |  "
                    f"🌐 auto → {self.target_info.get('name', self.target_info.get('code'))}  |  Pause Sync Quality"
                )
                self.log(
                    "   🎚️ Аудио: "
                    f"voice {self.audio_settings['voice_volume_pct']}%, "
                    f"HP {self.audio_settings['highpass_hz']}Hz, "
                    f"LP {self.audio_settings['lowpass_hz'] or 'off'}, "
                    f"noise {'on' if self.audio_settings['noise_reduction'] else 'off'}, "
                    f"loudness {self.audio_settings['master_loudness_i']} LUFS, "
                    f"speed≤x{self.speech_speed_limit:.2f}"
                )
                mode = self.audio_settings.get("voice_mode", "auto")
                if mode != "auto":
                    self.log(f"   Закреплён голос — {mode}. Автоматическая замена выключена.")
                elif automatic and self.hybrid_translation_settings["local_piper_fallback"]:
                    self.log("   Автоматическая озвучка — сначала установленный русский голос, затем сетевой резерв.")
                else:
                    self.log("   Сначала выбранный голос Edge. При ошибке проверим доступный резерв.")

            self.ffmpeg = find_ffmpeg()
            self.ffprobe = find_ffprobe(self.ffmpeg)
            self.log(f"   ffmpeg:  {self.ffmpeg}")
            self.log(f"   ffprobe: {self.ffprobe}")

            if model_size == "medium" and not is_cuda_available():
                self.log("   ⚠️ Модель medium на CPU может работать очень медленно.")

            # Активное приложение хранит рабочий каталог вместе с очередью.
            # Итоговый MP4 появится в выбранной пользователем папке только после успешной проверки video+audio.
            self.temp_dir = tempfile.mkdtemp(prefix="video_translator_", dir=work_directory())
            tmp_wav = os.path.join(self.temp_dir, "original_audio.wav")

# CODEX-PHASE VT1 AUDIO_EXTRACT — duration probe + ffmpeg extraction for Whisper
            # Шаг 1: извлечение аудио
            self.current_stage = "audio_extraction"
            stage_started_at = time.monotonic()
            self._problem("stage_started", message="Извлечение аудиодорожки.", stage_number=1)
            self.set_progress(5, "Извлечение аудио...")
            self.log("\n🔊 Шаг 1/5: Извлечение звука...")

            video_dur = get_media_duration(self.ffprobe, input_path, self.log)
            if video_dur <= 0:
                raise RuntimeError("Не удалось определить длительность видео.")

            target_code = str(self.target_info.get("code") or "ru").lower().split("-")[0]
            extract_timeout = calc_audio_work_timeout(video_dur, min_timeout=600, factor=0.55, extra=300)
            audio_stream_index = select_audio_stream(self.ffprobe, input_path, log=self.log, cancel_event=self.cancel)
            if external:
                job = Job(get_translation_checkpoints_dir(), input_path,
                          self.target_info["code"], audio_stream_index, self.cancel.is_set)
            if reuse_translation and (job is None or not job.snapshot or not job.snapshot.confirmed):
                raise ValueError("Нет подтверждённого перевода для этого видео и аудиодорожки. Откройте «Перевод с ИИ».")
            try:
                stage_recovery = StageRecovery(
                    get_translation_checkpoints_dir() / ("external-stages"/Path(job.sha[7:])
                                                         if job else "stage-recovery-v1"),
                    input_path, {"model": model_size, "target": target_code,
                                 "prompt": glossary_prompt, "audio_stream": audio_stream_index},
                    self.cancel,
                )
                cached_asr = (job.cached() if job else None) or stage_recovery.load_asr()
            except CancelledError:
                raise
            except Exception as exc:
                cached_asr = job.cached() if job else None
                self.log(f"   ⚠️ Контрольная точка распознавания недоступна: {exc}")
            if cached_asr is None:
                if not extract_audio_for_whisper(
                    self.ffmpeg,
                    input_path,
                    tmp_wav,
                    self.log,
                    cancel_event=self.cancel,
                    timeout=extract_timeout,
                    audio_stream_index=audio_stream_index,
                ):
                    raise RuntimeError("Не удалось извлечь аудиодорожку из видео. Проверьте, что в файле есть звук.")
            else:
                self.log("   💾 Распознавание восстановлено; извлечение аудио пропущено.")

            self.log(f"   ✅ {fmt_time(video_dur)} ({video_dur:.1f}с)")
            self._problem(
                "stage_finished",
                message="Распознавание восстановлено; извлечение не требуется." if cached_asr is not None else "Аудиодорожка извлечена.",
                stage_number=1,
                elapsed_sec=round(time.monotonic() - stage_started_at, 3),
                media_duration_sec=round(video_dur, 3),
                audio_stream_index=audio_stream_index,
                timeout_sec=extract_timeout,
            )
            self._check_cancel()

# CODEX-PHASE VT2 WHISPER — model load + transcription + segment merge
            # Шаг 2: Whisper
            self.current_stage = "speech_recognition"
            stage_started_at = time.monotonic()
            self._problem(
                "stage_started",
                message="Загрузка модели и распознавание речи.",
                stage_number=2,
                model=model_size,
                cuda=is_cuda_available(),
            )
            self.set_progress(12, "Подготовка распознавания…")
            self.log(f"\n🧠 Шаг 2/5: Распознавание (модель: {model_size})...")
            if cached_asr is not None:
                result, whisper_features = cached_asr
                self.set_progress(28, "Распознавание восстановлено")
                self._problem("asr_checkpoint_restored", message="Распознавание восстановлено из контрольной точки.")
            else:
                use_cuda = is_cuda_available()
                candidate = None

                def tiny_progress(done, total, elapsed):
                    from videotranslator.speech.local_asr import progress_status
                    percent, message = progress_status(done, total, elapsed)
                    self.set_progress(percent, message)

                if explicit_tiny:
                    from videotranslator.speech.local_asr import available, node_runtime, try_tiny, select_automatic
                    if not available("tiny") or not node_runtime.find():
                        raise ValueError("Установите TinyASR и Node.js в разделе «Модели».")
                    self.set_progress(14, "TinyASR · определение языка по фрагментам…")
                    candidate = try_tiny(tmp_wav, self.cancel, self.log, progress=tiny_progress, event_cb=self._problem)
                    if candidate is None:
                        _, model_size, reason = select_automatic(use_cuda)
                        self.log(f"   TinyASR не дал результат · резерв Whisper {model_size} · {reason}")
                        self._problem("tinyasr_whisper_fallback", level="warning", model=model_size, reason=reason)
                    else:
                        self.log("   Распознавание · TinyASR")
                elif auto_asr and prefer_tiny:
                    from videotranslator.speech.local_asr import try_tiny
                    self.set_progress(14, "Определение языка · TinyASR / Whisper")
                    candidate = try_tiny(tmp_wav, self.cancel, self.log, progress=tiny_progress, event_cb=self._problem)
                if candidate is not None:
                    result, whisper_features = candidate
                    self.set_progress(28, "TinyASR · распознавание завершено, сохранение текста…")
                else:
                    if explicit_tiny or (auto_asr and prefer_tiny):
                        self.set_progress(18, f"TinyASR не дал результат · переход на Whisper {model_size}")
                    self.log(f"   Распознавание · Whisper {model_size}")
                    with ActivityHeartbeat(
                        self.log,
                        "Загрузка модели Whisper",
                        interval=60,
                        event_cb=self._problem,
                        stage_number=2,
                    ):
                        def model_event(event, **details):
                            level = details.pop("level", "info")
                            self._problem(event, level=level, message=event, stage_number=2, **details)
                            if event == "whisper_model_download_progress":
                                received = details.get("bytes_received", 0)
                                total = details.get("bytes_total")
                                speed = details.get("bytes_per_sec", 0)
                                status = f"Whisper: {received/1048576:.1f} MB"
                                if total:
                                    status += f" / {total/1048576:.1f} MB ({received/total:.0%})"
                                status += f", {speed/1048576:.2f} MB/s"
                                self.log("   " + status)
                                self.set_progress(12 + (min(5, int(5*received/total)) if total else 0), status)
                            elif event == "whisper_model_initializing":
                                self.set_progress(17, "Инициализация Whisper…")
                            elif level != "info":
                                self.log(f"   {event}: {details.get('error', '')}")
                        model = get_whisper_model(model_size, cancel_event=self.cancel, event_cb=model_event,
                                                  **({"local_only": True} if external else {}))
                    self._check_cancel()

                    self.set_progress(18, "Распознавание речи...")
                    with ActivityHeartbeat(
                        self.log,
                        "Распознавание речи",
                        interval=60,
                        event_cb=self._problem,
                        stage_number=2,
                    ):
                        result, whisper_features = transcribe_video(
                            model,
                            tmp_wav,
                            use_cuda=use_cuda,
                            initial_prompt=glossary_prompt,
                            cancel_event=self.cancel,
                            stop_after_detected_languages={"ru"} if not external and not captioned and target_code == "ru" else None,
                            event_cb=self._problem,
                        )
                self._check_cancel()
                if stage_recovery is not None:
                    try:
                        if job:
                            from videotranslator.translation.external_store import fingerprint
                            if fingerprint(input_path, self.cancel.is_set) != job.sha:
                                raise RuntimeError("Источник изменился при распознавании")
                        stage_recovery.save_asr(result, whisper_features)
                    except CancelledError:
                        raise
                    except Exception as exc:
                        self.log(f"   ⚠️ Не удалось сохранить распознавание: {exc}")
            self._check_cancel()

            segs_raw = result.get("segments", []) or []
            asr_quality = summarize_transcription_quality(segs_raw)
            if whisper_features.get("compat_disabled"):
                self.log(
                    "   ⚠️ Установленная версия Whisper не поддерживает часть улучшенной синхронизации: "
                    + ", ".join(whisper_features["compat_disabled"])
                    + ". Распознавание продолжено в совместимом режиме."
                )
            if asr_quality.get("longest_repeat_run", 0) >= 3 or asr_quality.get("suspicious_ratio", 0.0) >= 0.25:
                self.log(
                    "   ⚠️ Whisper обнаружил признаки сложного участка: "
                    f"подозрительных сегментов {asr_quality.get('suspicious_ratio', 0.0):.0%}, "
                    f"повтор подряд до {asr_quality.get('longest_repeat_run', 0)}."
                )
            self._problem(
                "whisper_quality_summary",
                message="Сводка качества и таймингов распознавания.",
                stage="asr", model=model_size, engine=whisper_features.get("engine", "whisper"),
                language=result.get("language"),
                boundary_context_sec=whisper_features.get("boundary_context_sec", 0),
                context_words_removed=whisper_features.get("context_words_removed", 0),
                seam_duplicates_removed=whisper_features.get("seam_duplicates_removed", 0),
                word_time_fallback_chunks=whisper_features.get("word_time_fallback_chunks", 0),
                quiet_boundaries=whisper_features.get("quiet_boundaries", 0),
                precision=whisper_features.get("precision"),
                fp16=bool(whisper_features.get("fp16")),
                word_timestamps=bool(whisper_features.get("word_timestamps")),
                hallucination_silence_threshold_sec=whisper_features.get("hallucination_silence_threshold_sec"),
                initial_prompt_used=bool(whisper_features.get("initial_prompt_used")),
                initial_prompt_chars=int(whisper_features.get("initial_prompt_chars") or 0),
                carry_initial_prompt=bool(whisper_features.get("carry_initial_prompt")),
                glossary_entries=len(glossary.items),
                compat_disabled=list(whisper_features.get("compat_disabled") or ()),
                cancellable_chunks=bool(whisper_features.get("cancellable_chunks")),
                chunks_processed=int(whisper_features.get("chunks_processed") or 0),
                early_language_stop=bool(whisper_features.get("early_language_stop")),
                **asr_quality,
            )
            full_text = (result.get("text") or "").strip()
            lang = result.get("language", "?")
            self.source_language = str(lang or "").lower().split("-")[0]

            if not full_text or not segs_raw:
                self._problem("whisper_no_speech_detected", level="warning",
                              message="Whisper не вернул распознанную речь; исходник сохранён.",
                              stage_number=2, raw_segments=len(segs_raw), text_length=len(full_text),
                              action="check_selected_audio_or_use_video_with_speech")
                raise RuntimeError("Whisper не обнаружил распознаваемую речь. Проверьте звуковую дорожку; исходное видео не изменено.")

            self.log(f"   🌐 Язык: {lang} | Сегментов: {len(segs_raw)}")
            if (
                not external and not captioned and self.source_language == "ru"
                and target_code == "ru"
                and looks_like_russian_text(full_text)
                and not result.get("uncertain_language")
                and not any(s.get("_language") not in (None, "", "ru") for s in segs_raw)
            ):
                self._problem(
                    "stage_finished",
                    message="Русская речь подтверждена; полный ASR и перевод не требуются.",
                    stage_number=2,
                    elapsed_sec=round(time.monotonic() - stage_started_at, 3),
                    detected_language=lang,
                    raw_segments=len(segs_raw),
                    merged_segments=len(segs_raw),
                    text_length=len(full_text),
                    early_language_stop=bool(whisper_features.get("early_language_stop")),
                )
                self.current_stage = "russian_source_copy" if automatic else "russian_source_move"
                self.set_progress(95, "Русская речь — сохраняю без переозвучки…")
                passthrough_path = _passthrough_output_path(input_path, output_path)
                prepare_publication(input_path, passthrough_path, "passthrough")
                moved_path = _move_source_video(input_path, passthrough_path, cancel_event=self.cancel,
                                                keep_source=automatic)
                self.completed_output_path = moved_path
                self._problem(
                    "russian_source_copied_without_translation" if automatic else "russian_source_moved_without_translation",
                    message="Видео на русском сохранено в папке результатов без переозвучки.",
                    detected_language=lang,
                    target_language=target_code,
                    final_path=os.path.abspath(moved_path),
                    source_removed=not automatic,
                )
                self.set_progress(100, "Готово: видео уже на русском")
                self.log(f"\n✅ УЖЕ НА РУССКОМ → {moved_path}")
                self.current_stage = "finished"
                self._problem(
                    "file_pipeline_finished",
                    message="Видео уже содержало русскую речь. Сохранено без перевода.",
                    elapsed_sec=round(time.monotonic() - process_started_at, 3),
                    final_path=os.path.abspath(moved_path),
                    bypass_reason="source_language_is_russian",
                )
                pipeline_succeeded = True
                return True

            segs = segs_raw if external else merge_short_segments(segs_raw, min_dur=1.5)
            self.log(f"   🔀 После слияния: {len(segs)} сегментов")
            self._problem(
                "stage_finished",
                message="Распознавание речи завершено.",
                stage_number=2,
                elapsed_sec=round(time.monotonic() - stage_started_at, 3),
                detected_language=lang,
                raw_segments=len(segs_raw),
                merged_segments=len(segs),
                text_length=len(full_text),
            )

            if job:
                snapshot = job.capture(lang, segs, video_dur, translation_checkpoint_path(input_path, job.target))
                self.external_job_id = snapshot.manifest.job_id
                self.external_guard = job.guard
                if not snapshot.confirmed:
                    self._problem("file_pipeline_waiting", elapsed_sec=round(time.monotonic() - process_started_at, 3))
                    self.set_progress(30, "Ожидает перевода")
                    return WAITING
                if not original:
                    job.require_voice(self)
                translated = job.guard()
                subtitle_groups = {}  # external rows use the original ASR windows
            else:
# CODEX-PHASE VT3 TRANSLATION — checkpoint restore + batch translation + retry
                # Шаг 3: перевод
                self.current_stage = "translation"
                stage_started_at = time.monotonic()
                self.set_progress(30, "Перевод...")
                self.log(f"\n🌍 Шаг 3/5: Перевод {len(segs)} сегментов...")
                self._problem(
                    "stage_started",
                    message="Перевод распознанных сегментов.",
                    stage_number=3,
                    segments_total=len(segs),
                    target_language=self.target_info.get("code"),
                )

# CODEX-PHASE VT3A CHECKPOINT_PLAN — restore cached segment translations and build pending plan
                checkpoint_path = translation_checkpoint_path(input_path, self.target_info.get("code") or "target")
                annotations = {}
                try:
                    checkpoint_cache = load_translation_checkpoint(checkpoint_path, annotations=annotations)
                except Exception as exc:
                    checkpoint_cache = {}
                    self.log(f"   ⚠️ Не удалось прочитать контрольную точку перевода: {compact_exception(exc)}")
                    self._problem(
                        "translation_checkpoint_load_failed",
                        level="warning",
                        message="Повреждённая или недоступная контрольная точка проигнорирована.",
                        checkpoint_path=str(checkpoint_path),
                        exception={
                            "type": type(exc).__name__,
                            "category": classify_exception(exc),
                            "message": compact_exception(exc, max_len=1000),
                        },
                    )

                self.course_topic = ""
                self._local_backends = ()
                self._alternate_offered = False
                self.translation_profile = "general"
                if translation_quality != "fast":
                    requested_profile = self.audio_settings.get("translation_profile", "auto")
                    self.translation_profile = resolve_topic_profile(full_text, self.source_language, requested_profile)
                    self.course_topic = legacy_topic_for_profile(self.translation_profile, self.source_language, target_code)
                    self._problem("translation_profile_selected", requested_profile=requested_profile,
                                  resolved_profile=self.translation_profile,
                                  source_language=self.source_language, target_language=target_code)
                if self.source_language == "en" and target_code == "ru":
                    if translation_quality == "fast":
                        self.course_topic = detect_topic(full_text)
                    segs = join_sentences(segs, translation_segment_key, checkpoint_cache)
                    self.log(f"   Смысловых групп {len(segs)}. Тема — {self.course_topic or 'общая'}.")
                subtitle_groups = {(s["start"],s["end"]): s["_pieces"] for s in segs if s.get("_pieces")}
                context_metadata = (context_window_metadata(segs, segs_raw)
                                    if translation_quality in ("smart", "max") else None)
                translated = []
                failed_records = []
                pending_records = []
                cache_hits = 0
                rejected_checkpoint_entries = 0
                new_translations = 0
                total_segments = len(segs)
                for idx, seg in enumerate(segs, 1):
                    self._check_cancel()
                    source_text = (seg.get("text") or "").strip()
                    if not source_text:
                        continue
                    record = {
                        "start": float(seg.get("start", 0.0)),
                        "end": float(seg.get("end", 0.0)),
                        "source": source_text,
                        "translated": "",
                    }
                    key = translation_segment_key(record["start"], record["end"], source_text)
                    cached_text = checkpoint_cache.get(key, "")
                    if not cached_text and target_code == "ru" and seg.get("_language") == "ru" and looks_like_russian_text(source_text):
                        record["translated"] = source_text
                    elif cached_text:
                        cached_inspection = inspect_translation_response(cached_text, source_text=source_text)
                        if cached_inspection.get("valid"):
                            record["translated"] = cached_text
                            record.update(annotations.get(key, {}))
                            cache_hits += 1
                        else:
                            rejected_checkpoint_entries += 1
                            pending_records.append((idx, record))
                            self._problem(
                                "translation_checkpoint_entry_rejected",
                                level="warning",
                                message=(
                                    "Контрольная точка содержит ответ сервиса вместо перевода; "
                                    "сегмент будет переведён заново."
                                ),
                                failure_kind="invalid_cached_translation",
                                impact="cache_entry_ignored_before_tts",
                                recovery_action="retranslate_segment",
                                segment_index=idx,
                                checkpoint_path=str(checkpoint_path),
                                source_length=len(source_text),
                                source_sha256=hashlib.sha256(
                                    source_text.encode("utf-8", errors="replace")
                                ).hexdigest(),
                                source_preview=" ".join(source_text.split())[:320],
                                response_validation=cached_inspection,
                            )
                    else:
                        pending_records.append((idx, record))
                    translated.append(record)

                # Enable interruption saving only after the complete cached plan exists.
                # Cancelling during plan construction must not truncate an old checkpoint.
                checkpoint_segments = translated
                # Keep stable checkpoint IDs and timing. Context windows only change
                # request grouping, never the translated/subtitle row boundaries.
                batches = (split_translation_batches(pending_records, context_segments=context_metadata)
                           if translation_quality in ("smart", "max")
                           else split_translation_batches(pending_records))
                self.log(
                    f"   📦 Новых запросов: {len(pending_records)} сегм. в {len(batches)} пачках "
                    f"по ≤{TRANSLATION_BATCH_MAX_SEGMENTS}; кэш: {cache_hits}; "
                    f"отброшено плохих записей кэша: {rejected_checkpoint_entries}"
                )
                self._problem(
                    "translation_batch_plan",
                    message="Сформирован безопасный план пакетного перевода.",
                    pending_segments=len(pending_records),
                    checkpoint_hits=cache_hits,
                    rejected_checkpoint_entries=rejected_checkpoint_entries,
                    batches=len(batches),
                    max_segments_per_batch=TRANSLATION_BATCH_MAX_SEGMENTS,
                    max_request_chars=TRANSLATION_BATCH_MAX_CHARS,
                )

                # A fully validated checkpoint needs no translation backend or model imports.
                if pending_records and self.hybrid_translation_settings.get("local_first") and self.source_language and self.source_language != target_code:
                    try:
                        manager = self._get_local_translation_manager()
                        has_route = manager.has_local_route(self.source_language, target_code)
                        # A missing route is not permission to download a model.
                        self._local_translation_route_available = bool(has_route)
                        backends = manager.available_backends(self.source_language, target_code) if has_route else []
                        self._local_backends = tuple(backends)
                        if target_code == "ru" and self.source_language == "en" and "marian" not in backends:
                            self._problem("local_model_suggested", message="Есть локальная модель EN→RU.",
                                          model_id="marian-en-ru")
                        elif target_code == "ru" and not has_route:
                            self._problem("local_model_suggested", message="Есть возможность проверить маршрут Argos.",
                                          model_id="argos-route", language=self.source_language)
                        if has_route:
                            self.log(
                                "   Локальный перевод текста; онлайн-перевод запрещён." if translation_quality == "offline"
                                else "   Hybrid AI: сравнение локального и онлайн-перевода." if translation_quality == "max"
                                else "   🧠 Hybrid AI: основной перевод локальный; Google будет вызван только для подозрительных фрагментов."
                            )
                            self._problem(
                                "local_translation_route_ready",
                                message="Локальный маршрут перевода готов.",
                                source_language=self.source_language,
                                target_language=target_code,
                                backends=backends,
                            )
                        else:
                            self.log("   ⚠️ Локальный маршрут не найден." if translation_quality == "offline" else "   ⚠️ Локального маршрута нет; для этого видео используется Google Translate.")
                    except Exception as exc:
                        self._local_translation_route_available = False
                        self.log(f"   ⚠️ Подготовка локального перевода не удалась: {compact_exception(exc)}")
                        self._problem(
                            "local_translation_setup_failed",
                            level="warning",
                            message="Локальный перевод недоступен." if translation_quality == "offline" else "Локальный перевод недоступен; сохранён online fallback.",
                            source_language=self.source_language,
                            target_language=target_code,
                            exception={
                                "type": type(exc).__name__,
                                "category": classify_exception(exc),
                                "message": compact_exception(exc, max_len=1000),
                                "chain": exception_chain(exc),
                            },
                        )

                if (translation_quality == "offline" and pending_records and self.source_language != target_code
                        and not self._local_translation_route_available):
                    raise RuntimeError("Локальный режим: установите модель перевода для выбранной языковой пары. Текст не отправлен онлайн.")

# CODEX-PHASE VT3B BATCH_TRANSLATE — execute bounded translation batches and periodic checkpoints
                processed = cache_hits
                saved_translation_count = 0
                provider_failure_streak = 0
                provider_circuit_opened = False
                for batch_no, batch in enumerate(batches, 1):
                    self._check_cancel()
                    first_index = batch[0][0]
                    last_index = batch[-1][0]
                    self.set_progress(
                        30 + int(processed / max(1, total_segments) * 22),
                        f"Перевод пачки {batch_no}/{len(batches)} (сегменты {first_index}-{last_index})...",
                    )
                    if context_online_consent:
                        results, batch_failures = self.translate_records_batch(batch, attempts=2, context_window=True)
                    else:
                        results, batch_failures = self.translate_records_batch(batch, attempts=2)
                    for idx, record in batch:
                        value = (results.get(idx) or "").strip()
                        if value:
                            record["translated"] = value
                            new_translations += 1
                    for idx, record, exc in batch_failures:
                        failed_records.append((idx, record, exc))
                        source_text = record.get("source") or ""
                        self._problem(
                            "translation_segment_deferred",
                            level="warning",
                            message="Сегмент отложен до второго прохода; остальной перевод продолжается.",
                            segment_index=idx,
                            source_length=len(source_text),
                            source_sha256=hashlib.sha256(source_text.encode("utf-8", errors="replace")).hexdigest(),
                            exception={
                                "type": type(exc).__name__,
                                "category": classify_exception(exc),
                                "message": compact_exception(exc, max_len=1000),
                                "chain": exception_chain(exc),
                            },
                        )

                    provider_categories = {
                        classify_exception(exc) for _idx, _record, exc in batch_failures
                    }
                    provider_unavailable = bool(batch_failures) and not results and provider_categories and provider_categories.issubset(
                        self._TEMPORARY_PROVIDER_CATEGORIES
                    )
                    if provider_unavailable:
                        provider_failure_streak += 1
                    else:
                        provider_failure_streak = 0

                    processed += len(batch)

                    if provider_failure_streak >= TRANSLATION_PROVIDER_FAILURE_STREAK_LIMIT:
                        provider_circuit_opened = True
                        representative_exc = batch_failures[0][2]
                        remaining_batches = batches[batch_no:]
                        skipped_records = [item for remaining_batch in remaining_batches for item in remaining_batch]
                        for idx, record in skipped_records:
                            failed_records.append((idx, record, representative_exc))
                        processed += len(skipped_records)
                        self.log(
                            "   🛑 Google Translate временно недоступен: останавливаю новые запросы "
                            f"после {provider_failure_streak} неудачных пачек; отложено ещё "
                            f"{len(skipped_records)} сегментов без сетевых запросов."
                        )
                        self._problem(
                            "translation_provider_circuit_opened",
                            level="warning",
                            message=(
                                "Защита остановила новые запросы к временно недоступному провайдеру, "
                                "чтобы не растягивать перевод на часы и не усиливать rate-limit."
                            ),
                            service="google_translate",
                            failure_streak=provider_failure_streak,
                            deferred_without_requests=len(skipped_records),
                            failure_categories=sorted(provider_categories),
                            failure_kind="provider_circuit_open",
                            impact="network_requests_paused_checkpoint_preserved",
                            recovery_action="cooldown_then_single_batch_probe",
                        )
                        self._save_checkpoint(checkpoint_path, input_path, lang, translated)
                        break
                    if new_translations - saved_translation_count >= TRANSLATION_CHECKPOINT_EVERY:
                        self._save_checkpoint(checkpoint_path, input_path, lang, translated)
                        saved_translation_count = new_translations

                    if processed % TRANSLATION_PROGRESS_EVERY < len(batch) or batch_no == len(batches):
                        elapsed = max(0.001, time.monotonic() - stage_started_at)
                        eta = int(elapsed / max(1, processed) * max(0, total_segments - processed))
                        self.log(
                            f"   ⏳ Перевод: {processed}/{total_segments} | из контрольной точки: {cache_hits} | "
                            f"отложено: {len(failed_records)} | примерно осталось: {fmt_time(eta)}"
                        )
                        self._problem(
                            "translation_progress",
                            message="Промежуточный прогресс перевода.",
                            processed=processed,
                            total=total_segments,
                            cache_hits=cache_hits,
                            deferred=len(failed_records),
                            elapsed_sec=round(elapsed, 3),
                            eta_sec=eta,
                            checkpoint_path=str(checkpoint_path),
                        )

                self._save_checkpoint(checkpoint_path, input_path, lang, translated)

                if cache_hits:
                    self.log(f"   ♻️ Восстановлено из контрольной точки: {cache_hits} сегментов")

# CODEX-PHASE VT3C DEFERRED_RETRY — second pass for network-deferred translation segments
                if failed_records and translation_quality != "offline":
                    failed_records = list({
                        idx: (idx, record, exc) for idx, record, exc in failed_records
                    }.values())
                    failed_records.sort(key=lambda item: item[0])
                    failed_categories = {classify_exception(exc) for _idx, _record, exc in failed_records}
                    rate_limited = "rate_limit" in failed_categories
                    cooldown_sec = (
                        TRANSLATION_RATE_LIMIT_COOLDOWN_SEC
                        if rate_limited or provider_circuit_opened
                        else TRANSLATION_PROVIDER_RETRY_COOLDOWN_SEC
                    )
                    self.log(
                        f"   🔁 Второй проход: {len(failed_records)} отложенных сегментов. "
                        f"Сначала передышка {cooldown_sec:.0f}с, затем один пакет-проба."
                    )
                    self._problem(
                        "translation_deferred_retry_started",
                        level="warning",
                        message=(
                            "Начат второй проход по отложенным сегментам: после cooldown сначала "
                            "проверяется один пакет, а не сотни отдельных запросов."
                        ),
                        deferred_segments=len(failed_records),
                        cooldown_sec=cooldown_sec,
                        categories=sorted(failed_categories),
                        retry_strategy="batch_probe_then_continue",
                    )
                    self._save_checkpoint(checkpoint_path, input_path, lang, translated)
                    self._sleep_or_cancel(float(cooldown_sec))
                    self._close_translation_client()
                    try:
                        self.translation_network_guard.request_probe_now()
                    except Exception:
                        pass

                    retry_records = [(idx, record) for idx, record, _exc in failed_records]
                    retry_batches = (split_translation_batches(retry_records, context_segments=context_metadata)
                                     if translation_quality in ("smart", "max")
                                     else split_translation_batches(retry_records))
                    still_failed = []
                    retry_provider_failure_streak = 0
                    for retry_batch_no, retry_batch in enumerate(retry_batches, 1):
                        self._check_cancel()
                        first_index = retry_batch[0][0]
                        last_index = retry_batch[-1][0]
                        self.set_progress(
                            51,
                            f"Повтор перевода пачки {retry_batch_no}/{len(retry_batches)} "
                            f"(сегменты {first_index}-{last_index})...",
                        )
                        if context_online_consent:
                            results, retry_failures = self.translate_records_batch(retry_batch, attempts=2, context_window=True)
                        else:
                            results, retry_failures = self.translate_records_batch(retry_batch, attempts=2)
                        for idx, record in retry_batch:
                            value = (results.get(idx) or "").strip()
                            if value:
                                record["translated"] = value
                                self._problem("translation_deferred_recovered", segment_index=idx,
                                              retry_batch=retry_batch_no)
                        retry_categories = {
                            classify_exception(exc) for _idx, _record, exc in retry_failures
                        }
                        retry_provider_unavailable = bool(retry_failures) and not results and retry_categories and retry_categories.issubset(
                            self._TEMPORARY_PROVIDER_CATEGORIES
                        )
                        if retry_provider_unavailable:
                            retry_provider_failure_streak += 1
                        else:
                            retry_provider_failure_streak = 0
                        still_failed.extend(retry_failures)

                        if retry_provider_failure_streak >= 1:
                            # После полноценного cooldown один провалившийся пакет-проба достаточен:
                            # продолжать ещё 60+ запросов бессмысленно. Сохраняем прогресс и завершаем
                            # этап ясной ошибкой, чтобы пользователь мог повторить запуск позже.
                            representative_exc = retry_failures[0][2]
                            remaining_retry_batches = retry_batches[retry_batch_no:]
                            for remaining_batch in remaining_retry_batches:
                                for idx, record in remaining_batch:
                                    still_failed.append((idx, record, representative_exc))
                            self.log(
                                "   ⛔ После передышки Google Translate всё ещё недоступен. "
                                "Останавливаю сетевые запросы; прогресс сохранён для следующего запуска."
                            )
                            self._problem(
                                "translation_provider_probe_failed",
                                level="error",
                                message=(
                                    "Проверочный пакет после cooldown снова получил сетевой/rate-limit сбой; "
                                    "дальнейшие запросы остановлены, checkpoint сохранён."
                                ),
                                service="google_translate",
                                failure_categories=sorted(retry_categories),
                                remaining_segments=sum(len(item) for item in remaining_retry_batches),
                                failure_kind="provider_still_unavailable_after_cooldown",
                                impact="translation_stopped_without_corrupt_output",
                                recovery_action="automatic_routes_exhausted_retry_later",
                            )
                            break

                        if retry_batch_no % 3 == 0 or retry_batch_no == len(retry_batches):
                            self._save_checkpoint(checkpoint_path, input_path, lang, translated)

                    failed_records = still_failed
                    self._save_checkpoint(checkpoint_path, input_path, lang, translated)

# CODEX-PHASE VT3D TRANSLATION_INTEGRITY — reject incomplete translation before TTS
                failed_indices = [idx for idx, _record, _exc in failed_records]
                if failed_indices:
                    self._problem("translation_quality", **translation_flags(translated))
                    preview = ", ".join(str(idx) for idx in failed_indices[:20])
                    if len(failed_indices) > 20:
                        preview += ", ..."
                    self._problem(
                        "translation_segments_failed",
                        level="error",
                        message=("Часть сегментов не переведена локально; неполный текст не будет передан в озвучку." if translation_quality == "offline"
                                 else "Часть сегментов не переведена после двух проходов; неполный текст не будет передан в озвучку."),
                        failed_count=len(failed_indices),
                        allowed_missing=0,
                        failed_indices=failed_indices,
                        checkpoint_path=str(checkpoint_path),
                    )
                    raise RuntimeError(
                        f"Сервис перевода временно недоступен для {len(failed_indices)} сегментов ({preview}). "
                        f"Чтобы не потерять текст, неполное видео не создаётся. Готовый прогресс сохранён: "
                        f"{checkpoint_path}. Повторите запуск позже — уже переведённые сегменты восстановятся автоматически."
                    )

                translated_count = sum(1 for item in translated if (item.get("translated") or "").strip())
                if not translated or translated_count == 0:
                    raise RuntimeError("Не удалось получить ни одного сегмента перевода.")

                self.log(f"   ✅ Переведено: {translated_count}/{len(translated)} сегментов")
                self._problem(
                    "stage_finished",
                    message="Этап перевода завершён.",
                    stage_number=3,
                    elapsed_sec=round(time.monotonic() - stage_started_at, 3),
                    segments_total=len(translated),
                    translated=translated_count,
                    cache_hits=cache_hits,
                    failed=len(failed_indices),
                    checkpoint_path=str(checkpoint_path),
                )
                self._close_translation_client()
                self._check_cancel()

                # Cached rows may have been manually approved in earlier versions.
                # Never silently change those, including a resumed voice master.
                polished = 0
                for row in translated:
                    if translation_segment_key(row["start"], row["end"], row["source"]) not in checkpoint_cache:
                        corrected = polish_course(row["source"], row["translated"], self.course_topic,
                                                  strict=translation_quality != "fast")
                        if corrected != row["translated"]:
                            row["translated"] = corrected
                            polished += 1
                if polished:
                    self._save_checkpoint(checkpoint_path, input_path, lang, translated)
                glossary_replacements = 0
                glossary_segments = 0
                if glossary.items:
                    for segment in translated:
                        if segment.get("manual"):
                            continue
                        source_text = str(segment.get("source") or "")
                        translated_text = str(segment.get("translated") or "")
                        cleaned_text, replacement_count = glossary.apply(
                            translated_text, source_text=source_text, return_count=True
                        )
                        if replacement_count:
                            segment["translated"] = cleaned_text
                            glossary_replacements += replacement_count
                            glossary_segments += 1
                    if glossary_replacements:
                        self._save_checkpoint(checkpoint_path, input_path, lang, translated)
                        self.log(
                            f"   📚 Словарь исправил {glossary_replacements} оставшихся без перевода "
                            f"терминов в {glossary_segments} сегмент(ах)."
                        )
                        self._problem(
                            "translation_glossary_applied",
                            message="Словарь исправил термины, которые переводчик оставил в исходном виде.",
                            replacements=glossary_replacements,
                            segments=glossary_segments,
                        )

                warnings = [i for i, row in enumerate(translated, 1)
                            if review_flags(row["source"], row["translated"], self.source_language, target_code)]
                if warnings:
                    self.log(f"   Проверить перевод — {len(warnings)} фраз. Номера первых: {warnings[:12]}")
                    self._problem("translation_review_suggested", message="Есть фразы для проверки",
                                  count=len(warnings), indices=warnings[:30])
# CODEX-PHASE VT4 MANUAL_REVIEW — optional user correction before TTS
                if review_before_tts and self.review_callback:
                    self.current_stage = "manual_review"
                    review_started_at = time.monotonic()
                    self.set_progress(52, "Проверка перевода...")
                    self.log("   ✍️ Открываю окно ручной проверки перевода перед озвучкой...")
                    self.log("   ⏸️ Обработка ждёт кнопку «Применить и продолжить» в отдельном окне.")
                    self._problem(
                        "manual_review_wait_started",
                        message="Обработка штатно приостановлена и ждёт действия пользователя в окне проверки.",
                        segments=len(translated),
                    )
                    reviewed = self.review_callback(translated, input_path, lang, self.target_info)  # explicit review
                    self._check_cancel()
                    if reviewed is None:
                        raise CancelledError()
                    translated = reviewed
                    checkpoint_segments = translated
                    self.log("   ✅ Правки перевода применены.")
                    self._save_checkpoint(checkpoint_path, input_path, lang, translated)
                    self._problem(
                        "manual_review_wait_finished",
                        message="Пользователь применил правки и продолжил обработку.",
                        elapsed_sec=round(time.monotonic() - review_started_at, 3),
                    )

                invalid_translation_outputs = []
                for index, segment in enumerate(translated, 1):
                    source_text = (segment.get("source") or "").strip()
                    translated_text = (segment.get("translated") or "").strip()
                    if not source_text or not translated_text:
                        continue
                    inspection = inspect_translation_response(translated_text, source_text=source_text)
                    if not inspection.get("valid"):
                        invalid_translation_outputs.append({
                            "segment_index": index,
                            "reason": inspection.get("reason"),
                            "response_length": inspection.get("response_length"),
                            "response_sha256": inspection.get("response_sha256"),
                            "response_preview": inspection.get("preview"),
                            "source_preview": " ".join(source_text.split())[:240],
                        })
                        # Never persist a known provider error as completed progress.
                        segment["translated"] = ""

                if invalid_translation_outputs:
                    self._problem("translation_quality", **translation_flags(translated))
                    self._save_checkpoint(checkpoint_path, input_path, lang, translated)
                    self._problem(
                        "translation_integrity_invalid_provider_response",
                        level="error",
                        message=(
                            "Перед TTS обнаружены ответы сервиса перевода вместо перевода. "
                            "Озвучка заблокирована, плохие записи удалены из контрольной точки."
                        ),
                        failure_kind="invalid_translation_output",
                        impact="tts_blocked_to_prevent_spoken_server_errors",
                        recovery_action="rerun_translation_from_clean_checkpoint",
                        invalid_count=len(invalid_translation_outputs),
                        invalid_samples=invalid_translation_outputs[:20],
                        checkpoint_path=str(checkpoint_path),
                    )
                    raise RuntimeError(
                        f"Обнаружено {len(invalid_translation_outputs)} ответов сервиса вместо перевода. "
                        "Озвучка не запущена; повреждённые записи удалены из контрольной точки и "
                        "будут переведены заново при следующем запуске."
                    )

                missing_translation_indices = [
                    index
                    for index, segment in enumerate(translated, 1)
                    if (segment.get("source") or "").strip() and not (segment.get("translated") or "").strip()
                ]
                if missing_translation_indices:
                    self._problem("translation_quality", **translation_flags(translated))
                    self._save_checkpoint(checkpoint_path, input_path, lang, translated)
                    self._problem(
                        "translation_integrity_failed",
                        level="error",
                        message="Проверка полноты не пройдена: непереведённый текст не будет передан в озвучку.",
                        failed_indices=missing_translation_indices,
                        checkpoint_path=str(checkpoint_path),
                    )
                    raise RuntimeError(
                        f"Проверка полноты нашла {len(missing_translation_indices)} пустых переводов. "
                        "Озвучка не запущена, чтобы не потерять текст. Исправьте их в контрольной точке или повторите перевод."
                    )

                write_translated_text_file(output_path, translated, lang, self.target_info, log=self.log)

# CODEX-PHASE VT5 TTS_TIMELINE — speech generation + Pause Sync timeline
            self._problem("translation_quality", **translation_flags(translated))
            if original:
                self._check_cancel()
                tts_wav, pause_plan, final_dur = None, [], video_dur
                self.set_progress(84, "Подготовка субтитров перевода...")
            else:
                # Шаг 4: TTS + таймлайн
                self.current_stage = "tts_and_timeline"
                stage_started_at = time.monotonic()
                self._problem("stage_started", message="Озвучка и синхронизация сегментов.", stage_number=4)
                self.set_progress(53, "Генерация озвучки...")
                self.log("\n🗣️ Шаг 4/5: Озвучка и синхронизация...")
                audio_recovery_settings = build_audio_recovery_settings(
                    voice, self.target_info, self.audio_settings, video_dur, translated,
                    neutral_version=voice_artifact_version(self.audio_settings),
                )
                if self.__dict__.get("_voice_switch"):
                    audio_recovery_settings["voice_switch"] = dict(self._voice_switch)
                cached_audio = None
                if stage_recovery is not None:
                    try:
                        cached_audio = stage_recovery.load_audio(audio_recovery_settings)
                    except CancelledError:
                        raise
                    except Exception as exc:
                        self.log(f"   ⚠️ Контрольная точка озвучки недоступна: {exc}")
                if cached_audio is not None:
                    tts_wav, pause_plan, final_dur, saved_stats = cached_audio
                    with self.tts_stats_lock:
                        self.tts_stats = saved_stats
                    self.set_progress(87, "Озвучка восстановлена")
                    self.log("   💾 Готовая озвучка и Pause Sync восстановлены.")
                    self._problem("voice_checkpoint_restored", message="Готовая озвучка восстановлена.")
                else:
                    tts_wav, pause_plan, final_dur = self.build_timeline(translated, video_dur, voice)
                    if stage_recovery is not None:
                        try:
                            stage_recovery.save_audio(audio_recovery_settings, tts_wav, pause_plan,
                                                      final_dur, dict(self.tts_stats))
                        except CancelledError:
                            raise
                        except Exception as exc:
                            self.log(f"   ⚠️ Не удалось сохранить готовую озвучку: {exc}")
                self._problem(
                    "stage_finished",
                    message="Озвучка и синхронизация завершены.",
                    stage_number=4,
                    elapsed_sec=round(time.monotonic() - stage_started_at, 3),
                    pause_count=len(pause_plan or []),
                    final_duration_sec=round(float(final_dur or 0.0), 3),
                    tts=dict(self.tts_stats),
                )
                self._check_cancel()

                # A confirmed external translation must not be invalidated by Pause Sync.
                # Keep long pauses as a quality advisory; manual revision remains optional.
                if job:
                    long_pauses = [p for p in (pause_plan or []) if p.get("duration", 0) >= 1.5]
                    if long_pauses:
                        longest = max(p["duration"] for p in long_pauses)
                        self.log(
                            f"   ℹ️ Pause Sync: длинных пауз {len(long_pauses)}, "
                            f"максимум {longest:.3f}с. Адаптация необязательна; продолжаем сборку MP4."
                        )
                        self._problem(
                            "pause_sync_adaptation_advisory",
                            message="Длинные паузы: адаптация перевода необязательна, сборка продолжается.",
                            pause_count=len(long_pauses),
                            max_pause_sec=round(longest, 3),
                            blocking=False,
                        )
            accepted_mix_plan = None
            if not original and should_review_mix(self.audio_settings, mix_preview):
                self.current_stage = "mix_preview"
                self.set_progress(87, "Предпрослушивание аудиомикса")
                plan = resolve_preview_plan(
                    self.ffmpeg, self.ffprobe, input_path, tts_wav,
                    video_dur=video_dur, final_dur=final_dur, pause_plan=pause_plan,
                    keep_original=keep_original, orig_vol_pct=orig_vol_pct,
                    voice_volume_pct=self.audio_settings["voice_volume_pct"],
                    duck_original=self.audio_settings.get("duck_original"),
                    audio_stream_index=audio_stream_index, log=self.log)
                proof = None
                if mix_preview_state is not None:
                    if stage_recovery is None:
                        raise ValueError("durable mix acceptance requires a VT5 checkpoint")
                    proof = stage_recovery.mix_audio_proof(audio_recovery_settings, tts_wav)
                    restored = mix_preview_state.restore(plan, proof)
                    if restored is not None:
                        plan = replace(plan, **restored)
                        plan = replace(plan, effective_ducking=resolve_mix_ducking(
                            self.ffmpeg, plan.keep_original, plan.original_volume_pct,
                            plan.requested_ducking, self.log)[0])
                        self.log("   Восстановлены параметры микса; проверьте перед сборкой.")
                duck_available = (plan.audio_stream_index is not None and resolve_mix_ducking(
                    self.ffmpeg, True, 100, True, self.log)[0])
                session = MixPreviewSession(
                    secrets.token_hex(16), plan, cancel_event=self.cancel,
                    resolve_ducking=lambda candidate: duck_available,
                    render_context=(self.ffmpeg, self.ffprobe, input_path, tts_wav, self.temp_dir))
                try:
                    accepted_mix_plan = mix_preview(session)
                    self._check_cancel()
                    if accepted_mix_plan is None:
                        raise CancelledError()
                    if not session.accepted(session.task_id, accepted_mix_plan):
                        raise ValueError("preview returned an unaccepted plan")
                    accepted_mix_plan.assert_current(input_path, tts_wav)
                    if mix_preview_state is not None:
                        mix_preview_state.commit(accepted_mix_plan, proof)
                    self._check_cancel()
                finally:
                    session.close()
                keep_original = accepted_mix_plan.keep_original
                orig_vol_pct = accepted_mix_plan.original_volume_pct
                self.audio_settings["voice_volume_pct"] = accepted_mix_plan.voice_volume_pct
                if accepted_mix_plan.requested_ducking is None:
                    self.audio_settings.pop("duck_original", None)
                else:
                    self.audio_settings["duck_original"] = accepted_mix_plan.requested_ducking
                audio_stream_index = accepted_mix_plan.audio_stream_index
                self._problem("mix_preview_accepted", message="Приняты параметры микширования.",
                              original_volume_pct=orig_vol_pct,
                              voice_volume_pct=accepted_mix_plan.voice_volume_pct,
                              ducking_effective=accepted_mix_plan.effective_ducking)

# CODEX-PHASE VT6 FINAL_MUX — validated final MP4 assembly
            # Шаг 5: сборка видео
            self.current_stage = "final_video_assembly"
            stage_started_at = time.monotonic()
            self._problem("stage_started", message="Сборка и проверка итогового MP4.", stage_number=5)
            self.set_progress(88, "Сборка видео...")
            self.log("🎬 Запись MP4 с исходным звуком и субтитрами перевода" if original else f"\n🎬 Шаг 5/5: Запись MP4 с видеорядом и озвучкой ({self.target_info.get('name', 'перевод')})...")

            fragment_attempt = False
            fragment_total = fragment_reused = 0
            attempt_seconds = 0.0
            attempt_percent = 88

            def final_diagnostic(event, **details):
                nonlocal fragment_attempt, fragment_total, fragment_reused, attempt_seconds, attempt_percent
                if event == "fragment_path_selected":
                    fragment_attempt = True
                    fragment_total = int(details.get("fragments") or 0)
                    fragment_reused = 0
                    attempt_seconds = 0.0
                    attempt_percent = 88
                    self.set_progress(88, f"Сборка MP4: проверка фрагментов (0/{fragment_total})")
                elif event == "video_encoder_attempt_started":
                    attempt_seconds = 0.0
                    attempt_percent = 88
                    self.set_progress(88, "Запись видео в MP4…")
                elif event == "video_output_validation_started":
                    self.set_progress(99, "Проверяю видео, звук и длительность дорожек…")
                elif event == "video_publication":
                    status = {
                        "preparing": "Подготовка к сохранению MP4…",
                        "track": "Добавляю и проверяю дорожку субтитров…",
                        "srt": "Сохраняю файл субтитров…",
                        "publish": "Сохраняю проверенное видео…",
                        "verify_saved": "Проверяю сохранённый MP4…",
                        "saved": "Видео сохранено. Завершаю обработку…",
                    }
                    self.set_progress(99, status[details["phase"]])
                elif event == "fragment_probe_started":
                    self.set_progress(88, "Проверка кадров для сборки по частям. У длинных видео это займёт несколько минут.")
                elif event == "fragment_reused":
                    fragment_reused += 1
                elif event == "fragment_finalizing":
                    attempt_percent = 99
                    phase = "подготовка аудио" if details.get("phase") == "audio" else "финальная запись"
                    self.set_progress(99, f"Сборка MP4: {phase} | восстановлено {fragment_reused}/{fragment_total}")
                elif event == "fragment_fallback":
                    fragment_attempt = False
                    attempt_seconds = 0.0
                    attempt_percent = 88
                    self.set_progress(88, "Сборка MP4: обычный режим")
                elif event == "fragment_timeout":
                    self.set_progress(attempt_percent, "Сборка MP4: превышен лимит времени")
                if event == "video_encode_progress":
                    try:
                        seconds = float(details.get("encoded_seconds", 0))
                    except (ValueError, TypeError):
                        seconds = 0.0
                    seconds = max(0.0, seconds) if math.isfinite(seconds) else 0.0
                    attempt_seconds = max(attempt_seconds, seconds)
                    fraction = min(1.0, attempt_seconds / max(0.001, final_dur))
                    speed = details.get("speed") or "?"
                    try:
                        rate = float(str(speed).rstrip("x"))
                    except (ValueError, TypeError):
                        rate = 0
                    # Reuse makes the amount of remaining work unknown; a cached
                    # interval is not a measured encode speed.
                    remaining = max(0, final_dur - attempt_seconds) / rate if not fragment_attempt and math.isfinite(rate) and rate > 0 else None
                    eta = fmt_time(remaining) if remaining is not None and math.isfinite(remaining) else "—"
                    attempt_percent = max(attempt_percent, 88 + min(11, int(fraction * 12)))
                    details["processing_percent"] = attempt_percent
                    details["encode_percent"] = round(fraction * 100, 2)
                    status = (f"Запись видео: {fraction:.1%} | скорость записи видео {speed} | осталось {eta}"
                              if fraction < .9995 else "Завершаю запись видео. Впереди проверка и сохранение MP4…")
                    if fragment_attempt:
                        status += f" | восстановлено {fragment_reused}/{fragment_total}"
                    self.set_progress(attempt_percent, status)
                self._problem(event, **details)

            if job:
                job.guard()
            subtitle_rows = subtitle_segments(translated, subtitle_groups) if subtitle_groups else translated
            caption_args = dict(caption_spec=(captions, subtitle_rows, target_code)) if captioned else {}
            final_path = _assemble_with_mixer_settings(
                self.audio_settings,
                self.ffmpeg,
                self.ffprobe,
                input_path,
                tts_wav,
                output_path,
                self.temp_dir,
                video_dur,
                keep_original,
                orig_vol_pct,
                log=self.log,
                pause_plan=pause_plan,
                final_dur=final_dur,
                cancel_event=self.cancel,
                diagnostic=final_diagnostic,
                audio_stream_index=audio_stream_index,
                **caption_args,
                **({"accepted_mix_plan": accepted_mix_plan} if accepted_mix_plan is not None else {}),
            )

# CODEX-PHASE VT7 REPORTS — translated text + segment/pause diagnostics
            self.completed_output_path = final_path
            self._problem("video_reports_started")
            write_translation_report(
                final_path,
                translated,
                pause_plan,
                video_dur,
                final_dur,
                log=self.log,
                source_lang=lang,
                target_info=self.target_info,
            )
            subtitle_paths = write_subtitle_files(
                final_path,
                subtitle_rows,
                pause_plan,
                source_lang=lang,
                target_info=self.target_info,
                log=self.log,
            )
            if subtitle_paths:
                self._problem(
                    "subtitle_sidecars_written",
                    message="Сохранены SRT-субтитры оригинала и перевода.",
                    files={key: os.path.basename(value) for key, value in subtitle_paths.items()},
                    pause_sync_adjusted=bool(pause_plan),
                )

            try:
                cache_release = self.tts_cache.release_used_entries()
            except Exception as exc:
                # Готовый проверенный MP4 важнее служебной очистки кэша.
                cache_release = {
                    "deleted_entries": 0,
                    "deleted_files": 0,
                    "freed_bytes": 0,
                    "remaining_bytes": None,
                    "errors": [compact_exception(exc, max_len=1000)],
                }
            freed_mb = cache_release.get("freed_bytes", 0) / (1024 ** 2)
            if cache_release.get("deleted_files"):
                self.log(
                    "   🧹 Итоговый MP4 проверен: временный TTS-кэш этого видео удалён "
                    f"({cache_release.get('deleted_files', 0)} файлов, {freed_mb:.1f} МБ)."
                )
            if cache_release.get("errors"):
                self.log(
                    "   ⚠️ Часть уже ненужного TTS-кэша не удалось удалить; "
                    "программа попробует снова при следующем запуске."
                )
            self._problem(
                "tts_cache_released_after_success",
                level="warning" if cache_release.get("errors") else "info",
                message=(
                    "После успешной проверки итогового MP4 использованный TTS-кэш удалён. "
                    "При ошибке или отмене сохраняются только компактные записи для восстановления."
                ),
                final_path=os.path.abspath(final_path),
                **cache_release,
            )

            self._problem(
                "stage_finished",
                message="Итоговый MP4 собран и проверен.",
                stage_number=5,
                elapsed_sec=round(time.monotonic() - stage_started_at, 3),
                final_path=os.path.abspath(final_path),
            )
            self.set_progress(100, "Готово!")
            self.log(f"\n✅ ГОТОВО → {final_path}")
            self.current_stage = "finished"
            self._problem(
                "file_pipeline_finished",
                message="Видео успешно обработано.",
                elapsed_sec=round(time.monotonic() - process_started_at, 3),
                final_path=os.path.abspath(final_path),
                checkpoint_path=str(checkpoint_path) if checkpoint_path else "",
            )
            pipeline_succeeded = True
            return True

        except EdgeTTSDeferred as exc:
            self.last_edge_deferred = dict(exc.details)
            self.log("Edge TTS: временный сбой. Готовые реплики сохранены; задача будет продолжена.")
            self._problem("file_pipeline_waiting_edge", level="info",
                          message="Ожидание восстановления Edge TTS, не ошибка видео.", **exc.details)
            return False
        except CancelledError:
            self.log("🛑 Отменено.")
            self._problem(
                "file_pipeline_cancelled",
                level="warning",
                message="Обработка отменена пользователем.",
                elapsed_sec=round(time.monotonic() - process_started_at, 3),
                checkpoint_path=str(checkpoint_path) if checkpoint_path else "",
            )
            return False
        except Exception as exc:
            if isinstance(exc, FinalVideoSaveError):
                preserve_temp = True
            self.last_file_error = compact_exception(exc, max_len=1000)
            self.log(f"\n❌ ОШИБКА: {exc}")
            self.log(traceback.format_exc())
            self._problem(
                "file_pipeline_failed",
                level="error",
                message="Обработка текущего видео завершилась ошибкой.",
                elapsed_sec=round(time.monotonic() - process_started_at, 3),
                checkpoint_path=str(checkpoint_path) if checkpoint_path else "",
                exception={
                    "type": type(exc).__name__,
                    "category": classify_exception(exc),
                    "message": compact_exception(exc, max_len=2000),
                    "chain": exception_chain(exc),
                    "traceback": redact_diagnostic_text(traceback.format_exc()),
                    "source_frames": exception_locations(exc),
                },
            )
            return False
        finally:
            if self.current_stage == "translation" and checkpoint_segments is not None:
                self._save_checkpoint(checkpoint_path, input_path, lang, checkpoint_segments)
            self._close_translation_client()
            for clip in (output_clip, final_audio, tts_clip, video):
                if clip:
                    try:
                        clip.close()
                    except Exception:
                        pass
# CODEX-PHASE VT8 CLEANUP — release clients/cache/temp while preserving recovery state
            if preserve_temp:
                # Detach the failed job so a subsequent batch cannot clean it.
                self.log(f"   💾 Рабочая папка сохранена для восстановления видео: {self.temp_dir}")
                self.temp_dir = ""
            else:
                self.cleanup_temp()
            # Pipeline success is not a durable queue commit. Register exact
            # owned paths for the queue owner; isolated direct calls may clean.
            if pipeline_succeeded and stage_recovery is not None:
                try:
                    if stage_recovery._current():
                        paths = [stage_recovery.root / "asr.json"]
                        if audio_recovery_settings is not None:
                            paths.extend(stage_recovery._audio_paths(audio_recovery_settings))
                        register_checkpoint_cleanup(stage_recovery.root, paths, direct=True)
                except Exception as exc:
                    self.log(f"   ⚠️ Не удалось удалить завершённую контрольную точку: {exc}")
            if not pipeline_succeeded and self.last_edge_deferred is None:
                try:
                    prepared_release = self.tts_cache.release_used_entries(suffixes={".wav"})
                except Exception as exc:
                    prepared_release = {
                        "deleted_entries": 0,
                        "deleted_files": 0,
                        "freed_bytes": 0,
                        "remaining_bytes": None,
                        "errors": [compact_exception(exc, max_len=1000)],
                    }
                if prepared_release.get("deleted_files") or prepared_release.get("errors"):
                    freed_mb = prepared_release.get("freed_bytes", 0) / (1024 ** 2)
                    self.log(
                        "   🧹 Незавершённая обработка: тяжёлые подготовленные WAV удалены "
                        f"({prepared_release.get('deleted_files', 0)} файлов, {freed_mb:.1f} МБ); "
                        "компактный TTS-кэш оставлен для продолжения."
                    )
                    self._problem(
                        "tts_prepared_cache_released_after_stop",
                        level="warning" if prepared_release.get("errors") else "info",
                        message=(
                            "После остановки удалены производные WAV; компактный исходный "
                            "TTS-кэш сохранён для восстановления без повторного сетевого запроса."
                        ),
                        **prepared_release,
                    )

    def cleanup_temp(self):
        temp_dir = self.temp_dir
        self.temp_dir = ""
        if not temp_dir or not os.path.isdir(temp_dir):
            return
        try:
            shutil.rmtree(temp_dir)
        except Exception as exc:
            # Cleanup is secondary to the translation result, but silently
            # suppressing it can leave gigabytes of media behind with no clue.
            self.log(f"      ⚠️ Не удалось удалить временную папку: {exc}")
            self._problem(
                "temp_cleanup_failed",
                level="warning",
                message="Рабочая временная папка не удалена после обработки.",
                temp_dir=temp_dir,
                exception={
                    "type": type(exc).__name__,
                    "category": classify_exception(exc),
                    "message": compact_exception(exc, max_len=1000),
                },
            )
