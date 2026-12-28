"""Method owner for VideoTranslator: _edge_tts_async, _run_edge_tts, generate_tts, _tts_segment_log, _get_prepared_tts_audio, _prepare_tts_segment."""

from __future__ import annotations

import hashlib
import math
import os
from videotranslator.config import MAX_NATURAL_TEMPO, MIN_INSERTED_PAUSE, SAMPLE_RATE, TTS_PREPARED_CACHE_SCHEMA_VERSION
from videotranslator.config import voice_artifact_version
from videotranslator.media.audio import get_audio_duration, polish_tts_audio, time_stretch_audio
from videotranslator.sync.pause import edge_rate_from_speed
from videotranslator.tts.local_contract import require_local_pipeline_ready

class TTSPrepareMixin:
    """Focused behavior-preserving mixin extracted for AI-local navigation."""

    def _get_prepared_tts_audio(self, text: str, voice: str, index: int,
                                rate_pct: int, tag: str, *, _qwen_candidate=None) -> tuple[str | None, str]:
        """Возвращает подготовленный WAV и фактического провайдера финального исходника."""
        if _qwen_candidate is not None:
            return self._get_private_qwen_audio(text, voice, index, rate_pct, tag, _qwen_candidate)
        require_local_pipeline_ready(getattr(self, "_voice_mode", "auto"))
        target_code = self.target_info.get("code") or "target"
        prepared_path = os.path.join(self.temp_dir, f"seg_{index:05d}_{tag}.wav")
        prepared_settings = self.audio_settings
        if voice_artifact_version(prepared_settings) == 1:
            prepared_settings = {key: value for key, value in prepared_settings.items()
                                 if key not in ("voice_volume_pct", "duck_original")}
        prepared_extra = {
            "audio_settings": prepared_settings,
            "sample_rate": SAMPLE_RATE,
            "prepared_cache_schema": TTS_PREPARED_CACHE_SCHEMA_VERSION,
            "local_piper_voice": str((getattr(self, "hybrid_translation_settings", {}) or {}).get("preferred_piper_voice") or ""),
        }
        piper_cache_identities = []
        if rate_pct == 0 and bool((getattr(self, "hybrid_translation_settings", {}) or {}).get("local_piper_fallback", True)):
            try:
                identities = self._resolve_piper_cache_identities(report_substitution=False)
                piper_cache_identities = [
                    {
                        "piper_voice_id": identity.get("resolved_voice_id") or "",
                        "piper_voice_revision": identity.get("voice_revision") or "",
                    }
                    for identity in identities
                    if identity.get("model_path") is not None
                ]
            except Exception:
                # generate_tts() remains the authoritative fallback boundary and will
                # emit a detailed problem event if Piper really needs to be used.
                piper_cache_identities = []

        # Кэш Edge и кэш gTTS разделены. Иначе WAV, когда-то созданный женским
        # резервным gTTS, мог выдаваться за выбранный мужской Edge-голос.
        cache_candidates = [("edge_tts", {})]
        if rate_pct == 0 and bool((getattr(self, "hybrid_translation_settings", {}) or {}).get("local_piper_fallback", True)):
            cache_candidates.extend(("piper", identity) for identity in piper_cache_identities)
        if self._tts_allow_gtts_fallback and rate_pct == 0:
            cache_candidates.append(("gtts", {}))

        mode = getattr(self, "_voice_mode", "auto")
        if mode in {"edge", "piper"}:
            cache_candidates = [(provider, identity) for provider, identity in cache_candidates
                                if provider == ("edge_tts" if mode == "edge" else "piper")]
        for source_provider, provider_identity in cache_candidates:
            cache_key = self.tts_cache.make_key(
                text,
                voice,
                rate_pct,
                f"prepared_wav_{source_provider}",
                target_code,
                extra={**prepared_extra, **provider_identity, "source_provider": source_provider},
            )
            with self.tts_cache.key_lock(cache_key):
                if self.tts_cache.restore(cache_key, prepared_path, suffix=".wav"):
                    self._increment_tts_stat("cache_hits")
                    self._increment_tts_stat("prepared_cache_hits")
                    if source_provider == "gtts":
                        self._increment_tts_stat("gtts_prepared_cache_hits")
                    elif source_provider == "piper":
                        self._increment_tts_stat("piper_prepared_cache_hits")
                        self._last_piper_provider_identity = {
                            "resolved_voice_id": provider_identity["piper_voice_id"],
                            "voice_revision": provider_identity["piper_voice_revision"],
                        }
                    return prepared_path, source_provider

        raw_path = os.path.join(self.temp_dir, f"seg_{index:05d}_{tag}.mp3")
        source_provider = self.generate_tts(
            text,
            raw_path,
            voice,
            rate_pct=rate_pct,
            segment_index=index,
        )
        if not source_provider:
            return None, ""

        provider_identity = {}
        if source_provider == "piper":
            actual = getattr(self, "_last_piper_provider_identity", None) or {}
            provider_identity = {
                "piper_voice_id": actual.get("resolved_voice_id") or "",
                "piper_voice_revision": actual.get("voice_revision") or "",
            }

        cache_key = self.tts_cache.make_key(
            text,
            voice,
            rate_pct,
            f"prepared_wav_{source_provider}",
            target_code,
            extra={**prepared_extra, **provider_identity, "source_provider": source_provider},
        )
        with self.tts_cache.key_lock(cache_key):
            # Пока ожидали блокировку, другой поток мог уже подготовить тот же WAV.
            if self.tts_cache.restore(cache_key, prepared_path, suffix=".wav"):
                self._increment_tts_stat("cache_hits")
                self._increment_tts_stat("prepared_cache_hits")
                if source_provider == "gtts":
                    self._increment_tts_stat("gtts_prepared_cache_hits")
                return prepared_path, source_provider

            if polish_tts_audio(
                self.ffmpeg,
                raw_path,
                prepared_path,
                lambda message: self._tts_segment_log(index, message),
                cancel_event=self.cancel,
                audio_settings=self.audio_settings,
            ):
                cache_stored = self.tts_cache.store(
                    cache_key,
                    prepared_path,
                    {
                        "provider": f"prepared_wav_{source_provider}",
                        "source_provider": source_provider,
                        "target_language": target_code,
                        "requested_voice": voice,
                        "voice_selection_supported": source_provider == "edge_tts",
                        "rate_pct": rate_pct,
                        "audio_settings": {k:v for k,v in self.audio_settings.items() if k != "pronunciation"},
                        "sample_rate": SAMPLE_RATE,
                        "text_length": len(text),
                        "text_sha256": hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest(),
                    },
                    suffix=".wav",
                )
                if not cache_stored:
                    self._increment_tts_stat("prepared_cache_skipped_size_limit")
                return prepared_path, source_provider
            return raw_path, source_provider

    def _get_private_qwen_audio(self, text, voice, index, rate_pct, tag, context):
        """Explicit development-only route, never derived from saved settings."""
        import tempfile
        import unicodedata
        from pathlib import Path
        from videotranslator.core.cancel import CancelledError
        from videotranslator.tts.local_contract import LocalTTSError
        from videotranslator.tts.qwen_runtime import synthesize_qwen_cached, _verify_qwen_cache_trust, _verify_qwen_source
        from videotranslator.tts.reference_rights import _check_reference_grant

        request = context["request"]
        if (request.engine not in ("qwen_custom", "qwen_base") or
                request.engine != getattr(self, "_voice_mode", "auto") or
                request.voice != voice or rate_pct != 0 or self.target_info.get("code") != "ru" or
                request.normalized_text != unicodedata.normalize("NFC", text.strip())):
            raise LocalTTSError("UNSUPPORTED", "Запрос не соответствует сегменту Qwen")
        destination = Path(self.temp_dir) / f"seg_{index:05d}_{tag}.wav"
        with tempfile.TemporaryDirectory(prefix=".qwen-prepare-", dir=self.temp_dir) as folder:
            raw, prepared = Path(folder) / "raw.wav", Path(folder) / "prepared.wav"
            try:
                hit = synthesize_qwen_cached(self.tts_cache, raw, timeout=600,
                                             cancelled=self.cancel.is_set, **context)
            except LocalTTSError as exc:
                if exc.code == "CANCELLED":
                    raise CancelledError() from None
                raise
            if hit:
                self._increment_tts_stat("cache_hits")
            if self.cancel.is_set():
                raise CancelledError()
            if not polish_tts_audio(self.ffmpeg, str(raw), str(prepared),
                                    lambda message: self._tts_segment_log(index, message),
                                    cancel_event=self.cancel, audio_settings=self.audio_settings):
                raise LocalTTSError("OUTPUT_FAILED", "Не удалось подготовить звук Qwen")
            # Mastering runs outside the model-store lock. Do not publish a
            # prepared file after removal, revocation or integrity loss.
            manager = context["manager"]
            try:
                with manager._exclusive_model_operation():
                    _verify_qwen_source(context["source_root"], context.get("source_tree_sha256"), self.cancel.is_set)
                    _verify_qwen_cache_trust(request, manager, context["reference_path"],
                                             context["runtime_root"], context["runtime_pin"],
                                             Path(folder), self.cancel.is_set)
                    _check_reference_grant(context.get("reference_grant"), manager, request)
                    if self.cancel.is_set():
                        raise CancelledError()
                    os.replace(prepared, destination)
            except LocalTTSError as exc:
                if exc.code == "CANCELLED":
                    raise CancelledError() from None
                raise
        return str(destination), request.engine

    def _prepare_tts_segment(self, text: str, voice: str, index: int,
                             target_slot: float, hard_slot: float, *, _qwen_candidate=None) -> tuple[str, float, dict] | tuple[None, float, dict]:
        """
        Готовит один сегмент без обрезки слов:
          1) Edge TTS обычным темпом;
          2) чистка/ресэмпл в WAV;
          3) если длинно — повторная генерация Edge TTS с нативным rate;
          4) если всё ещё длинно — tempo stretch без изменения pitch;
          5) если для попадания нужен темп выше выбранного лимита — не режем речь, а вставляем паузу видео.
        """
        stats = {
            "native_rate": 0,
            "tempo": 1.0,
            "tempo_method": "",
            "video_pause_needed": False,
            "total_speed": 1.0,
            "source_provider": "",
        }

        if _qwen_candidate is None:
            current_result = self._get_prepared_tts_audio(text, voice, index, 0, "edge_0")
        else:
            current_result = self._get_prepared_tts_audio(
                text, voice, index, 0, "qwen_0", _qwen_candidate=_qwen_candidate)
        if isinstance(current_result, tuple):
            current_path, current_provider = current_result
        else:  # compatibility for tests/legacy monkeypatches returning only a path
            current_path, current_provider = current_result, "edge_tts" if current_result else ""
        if not current_path:
            return None, 0.0, stats
        segment_log = lambda message: self._tts_segment_log(index, message)
        current_dur = get_audio_duration(self.ffprobe, current_path, segment_log)
        if not math.isfinite(current_dur) or current_dur <= 0:
            return None, 0.0, stats

        base_dur = current_dur
        speed_needed_total = base_dur / target_slot if target_slot > 0 else 1.0

        # Часть ускорения отдаём самому Edge TTS, но общий темп не должен превышать выбранный лимит.
        # Даже если фраза сильно длинная, мы просим TTS ускориться только в пределах качественного лимита,
        # а остаток компенсируем паузой видео.
        native_rate = edge_rate_from_speed(
            min(speed_needed_total, self.speech_speed_limit),
            speed_limit=self.speech_speed_limit,
        )
        if native_rate > 0 and current_provider in {"edge_tts", "gtts"}:
            self._check_cancel()
            candidate_result = self._get_prepared_tts_audio(
                text, voice, index, native_rate, f"edge_{native_rate}"
            )
            if isinstance(candidate_result, tuple):
                candidate, candidate_provider = candidate_result
            else:  # compatibility for tests/legacy monkeypatches returning only a path
                candidate, candidate_provider = candidate_result, "edge_tts" if candidate_result else ""
            if candidate:
                candidate_dur = get_audio_duration(self.ffprobe, candidate, segment_log)
                if (candidate_provider == "edge_tts" and 0 < candidate_dur < current_dur * 0.995
                        and base_dur / candidate_dur <= self.speech_speed_limit):
                    current_path = candidate
                    current_provider = candidate_provider
                    current_dur = candidate_dur
                    stats["native_rate"] = native_rate

        # Оцениваем достигнутое ускорение и разрешаем post-tempo только до выбранного общего лимита.
        effective_speed = max(1.0, base_dur / current_dur) if current_dur > 0 else 1.0
        remaining_tempo_cap = max(1.0, self.speech_speed_limit / effective_speed)
        speed_needed_now = current_dur / target_slot if target_slot > 0 else 1.0

        # Private Qwen tempo output is staged, never overwritten before the
        # current model/reference/receipt is verified again. Legacy routes keep
        # their existing paths and behavior.
        from contextlib import ExitStack
        from pathlib import Path
        from tempfile import TemporaryDirectory
        tempo_destination = os.path.join(self.temp_dir, f"seg_{index:05d}_tempo.wav")
        with ExitStack() as stack:
            private_scratch = (Path(stack.enter_context(TemporaryDirectory(
                prefix=".qwen-tempo-", dir=self.temp_dir))) if _qwen_candidate is not None else None)
            if speed_needed_now > 1.025 and remaining_tempo_cap > 1.025:
                self._check_cancel()
                tempo = min(speed_needed_now, remaining_tempo_cap, MAX_NATURAL_TEMPO)
                if tempo > 1.025:
                    stretched = str(private_scratch / "tempo.wav") if private_scratch is not None else tempo_destination
                    ok, method = time_stretch_audio(
                        self.ffmpeg, current_path, stretched, tempo, log=segment_log, cancel_event=self.cancel
                    )
                    if ok:
                        stretched_dur = get_audio_duration(self.ffprobe, stretched, segment_log)
                        if (math.isfinite(stretched_dur) and 0 < stretched_dur < current_dur
                                and base_dur / stretched_dur > self.speech_speed_limit):
                            # One measured correction. Do not chain two stretch operations.
                            tempo *= stretched_dur * self.speech_speed_limit / base_dur * 0.99
                            if tempo > 1.025:
                                self._check_cancel()
                                ok, method = time_stretch_audio(
                                    self.ffmpeg, current_path, stretched, tempo, log=segment_log, cancel_event=self.cancel)
                                stretched_dur = get_audio_duration(self.ffprobe, stretched, segment_log) if ok else 0
                        if (math.isfinite(stretched_dur) and 0 < stretched_dur < current_dur
                                and base_dur / stretched_dur <= self.speech_speed_limit):
                            current_path = stretched
                            current_dur = stretched_dur
                            stats["tempo"] = tempo
                            stats["tempo_method"] = method
                        else:
                            segment_log("⚠️ Длительность ускоренной фразы не подтверждена; сохранена исходная озвучка.")

            if private_scratch is not None:
                from videotranslator.core.cancel import CancelledError
                from videotranslator.tts.local_contract import LocalTTSError
                from videotranslator.tts.qwen_runtime import _verify_qwen_cache_trust, _verify_qwen_source
                from videotranslator.tts.reference_rights import _check_reference_grant
                context = _qwen_candidate
                manager = context["manager"]
                try:
                    with manager._exclusive_model_operation():
                        _verify_qwen_source(context["source_root"], context.get("source_tree_sha256"), self.cancel.is_set)
                        _verify_qwen_cache_trust(context["request"], manager, context["reference_path"],
                                                 context["runtime_root"], context["runtime_pin"],
                                                 private_scratch, self.cancel.is_set)
                        _check_reference_grant(context.get("reference_grant"), manager, context["request"])
                        if self.cancel.is_set():
                            raise CancelledError()
                        if current_path == str(private_scratch / "tempo.wav"):
                            os.replace(current_path, tempo_destination)
                            current_path = tempo_destination
                except LocalTTSError as exc:
                    if exc.code == "CANCELLED":
                        raise CancelledError() from None
                    raise

        stats["total_speed"] = max(1.0, base_dur / current_dur) if current_dur > 0 else 1.0
        stats["source_provider"] = current_provider
        if current_provider == "piper":
            identity = getattr(self, "_last_piper_provider_identity", None) or {}
            stats["actual_voice"] = identity.get("resolved_voice_id") or "piper"
        else:
            stats["actual_voice"] = voice if current_provider in {"edge_tts", "qwen_custom", "qwen_base"} else current_provider
        self._set_final_tts_provider(index, current_provider)
        if current_dur > hard_slot + MIN_INSERTED_PAUSE:
            stats["video_pause_needed"] = True

        return current_path, current_dur, stats
