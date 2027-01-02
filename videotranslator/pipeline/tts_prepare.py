"""Method owner for VideoTranslator: _edge_tts_async, _run_edge_tts, generate_tts, _tts_segment_log, _get_prepared_tts_audio, _prepare_tts_segment."""

from __future__ import annotations

import hashlib
import math
import os
from videotranslator.config import MAX_NATURAL_TEMPO, MIN_INSERTED_PAUSE, SAMPLE_RATE, TTS_PREPARED_CACHE_SCHEMA_VERSION
from videotranslator.config import voice_artifact_version
from videotranslator.media.audio import get_audio_duration, polish_tts_audio, time_stretch_audio
from videotranslator.sync.pause import edge_rate_from_speed

class TTSPrepareMixin:
    """Focused behavior-preserving mixin extracted for AI-local navigation."""

    def _restore_previous_edge_audio(self, text, voice, index, rate_pct):
        """Read only exact matching cached Edge audio; never call the online service."""
        switch = self.__dict__.get("_voice_switch")
        if (not isinstance(switch, dict) or switch.get("mode") != "remaining"
                or self._voice_mode != "piper" or rate_pct != 0):
            return None
        self._check_cancel()
        key = self.tts_cache.make_key(text, voice, 0, "edge_tts", self.target_info.get("code") or "target")
        raw = os.path.join(self.temp_dir, f"seg_{index:05d}_retained_edge.mp3")
        wav = os.path.join(self.temp_dir, f"seg_{index:05d}_retained_edge.wav")
        with self.tts_cache.key_lock(key):
            if not self.tts_cache.restore(key, raw):
                return None
        if not polish_tts_audio(self.ffmpeg, raw, wav, lambda msg: self._tts_segment_log(index, msg),
                                cancel_event=self.cancel, audio_settings=self.audio_settings):
            return None
        duration = get_audio_duration(self.ffprobe, wav, lambda msg: self._tts_segment_log(index, msg))
        if not math.isfinite(duration) or duration <= 0:
            return None
        self._increment_tts_stat("cache_hits")
        self._increment_tts_stat("edge_cache_hits")
        self._increment_tts_stat("retained_edge_segments")
        self._problem("tts_user_retained_edge", tts_segment_index=index, voice=voice)
        return wav, "edge_tts"

    def _get_prepared_tts_audio(self, text: str, voice: str, index: int,
                                rate_pct: int, tag: str) -> tuple[str | None, str]:
        """Возвращает подготовленный WAV и фактического провайдера финального исходника."""
        if self.__dict__.get("_voice_switch"):
            retained = TTSPrepareMixin._restore_previous_edge_audio(self, text, voice, index, rate_pct)
            if retained:
                return retained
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

    def _prepare_tts_segment(self, text: str, voice: str, index: int,
                             target_slot: float, hard_slot: float) -> tuple[str, float, dict] | tuple[None, float, dict]:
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

        current_result = self._get_prepared_tts_audio(text, voice, index, 0, "edge_0")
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
        stats["base_duration_sec"] = base_dur
        # Prefer natural speech for local voices; Pause Sync handles the deficit.
        effective_limit = min(self.speech_speed_limit, 1.12) if current_provider == "piper" else self.speech_speed_limit
        stats["effective_speed_limit"] = effective_limit
        speed_needed_total = base_dur / target_slot if target_slot > 0 else 1.0

        # Часть ускорения отдаём самому Edge TTS, но общий темп не должен превышать выбранный лимит.
        # Даже если фраза сильно длинная, мы просим TTS ускориться только в пределах качественного лимита,
        # а остаток компенсируем паузой видео.
        native_rate = edge_rate_from_speed(
            min(speed_needed_total, self.speech_speed_limit),
            speed_limit=self.speech_speed_limit,
        )
        if (native_rate > 0 and current_provider in {"edge_tts", "gtts"}
                and not (self.__dict__.get("_voice_switch") and self._voice_mode == "piper")):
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
        remaining_tempo_cap = max(1.0, effective_limit / effective_speed)
        speed_needed_now = current_dur / target_slot if target_slot > 0 else 1.0

        if speed_needed_now > 1.025 and remaining_tempo_cap > 1.025:
            self._check_cancel()
            tempo = min(speed_needed_now, remaining_tempo_cap, MAX_NATURAL_TEMPO)
            if tempo > 1.025:
                stretched = os.path.join(self.temp_dir, f"seg_{index:05d}_tempo.wav")
                ok, method = time_stretch_audio(
                    self.ffmpeg, current_path, stretched, tempo, log=segment_log, cancel_event=self.cancel
                )
                if ok:
                    stretched_dur = get_audio_duration(self.ffprobe, stretched, segment_log)
                    if (math.isfinite(stretched_dur) and 0 < stretched_dur < current_dur
                            and base_dur / stretched_dur > effective_limit):
                        # One measured correction. Do not chain two stretch operations.
                        tempo *= stretched_dur * effective_limit / base_dur * 0.99
                        if tempo > 1.025:
                            self._check_cancel()
                            ok, method = time_stretch_audio(
                                self.ffmpeg, current_path, stretched, tempo, log=segment_log, cancel_event=self.cancel)
                            stretched_dur = get_audio_duration(self.ffprobe, stretched, segment_log) if ok else 0
                    if (math.isfinite(stretched_dur) and 0 < stretched_dur < current_dur
                            and base_dur / stretched_dur <= effective_limit):
                        current_path = stretched
                        current_dur = stretched_dur
                        stats["tempo"] = tempo
                        stats["tempo_method"] = method
                    else:
                        segment_log("⚠️ Длительность ускоренной фразы не подтверждена; сохранена исходная озвучка.")

        stats["total_speed"] = max(1.0, base_dur / current_dur) if current_dur > 0 else 1.0
        stats["source_provider"] = current_provider
        if current_provider == "piper":
            identity = getattr(self, "_last_piper_provider_identity", None) or {}
            stats["actual_voice"] = identity.get("resolved_voice_id") or "piper"
        else:
            stats["actual_voice"] = voice if current_provider == "edge_tts" else current_provider
        self._set_final_tts_provider(index, current_provider)
        if current_dur > hard_slot + MIN_INSERTED_PAUSE:
            stats["video_pause_needed"] = True

        return current_path, current_dur, stats
