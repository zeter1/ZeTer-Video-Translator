"""Method owner for VideoTranslator: _edge_tts_async, _run_edge_tts, generate_tts, _tts_segment_log, _get_prepared_tts_audio, _prepare_tts_segment."""

from __future__ import annotations

import asyncio
import threading
import hashlib
import os
import time
import traceback
from videotranslator.core.cancel import CancelledError
from videotranslator.core.diagnostics import classify_exception, compact_exception, exception_chain, redact_diagnostic_text
from videotranslator.config import NETWORK_CONNECT_TIMEOUT_SEC, NETWORK_READ_TIMEOUT_SEC
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.models.catalog import SILERO_ID
from videotranslator.tts.piper import PiperVoice
from videotranslator.network.http import edge_tts_timeout_for_text, install_requests_default_timeout, progressive_retry_delay
from videotranslator.sync.pause import normalize_tts_text


def _piper_model_revision(model_path) -> str:
    """Fast cache revision: changes when the ONNX model or sidecar config changes."""
    model = os.fspath(model_path)
    stat = os.stat(model)
    config = model + ".json"
    try:
        config_stat = os.stat(config)
        config_part = f"{config_stat.st_size}:{config_stat.st_mtime_ns}"
    except OSError:
        config_part = "0:0"
    return f"{stat.st_size}:{stat.st_mtime_ns}:{config_part}"


SELECTED_EDGE_RECOVERY_SEC = None  # Transient outages remain recoverable until cancellation.
SELECTED_EDGE_RETRY_DELAYS = (5.0, 15.0, 30.0, 60.0, 120.0)


def _edge_http_status(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        for value in (getattr(exc, "status", None), getattr(exc, "status_code", None),
                      getattr(getattr(exc, "response", None), "status", None),
                      getattr(getattr(exc, "response", None), "status_code", None)):
            if type(value) is int and 400 <= value <= 599:
                return value
        exc = exc.__cause__ or exc.__context__
    return None


def _selected_edge_transient(exc):
    """Only recognised transport failures are eligible for automatic recovery."""
    status = _edge_http_status(exc)
    if status is not None:
        return status in {408, 425, 429} or 500 <= status <= 599
    for item in exception_chain(exc):
        if item.get("category") in {"network_connection", "network_timeout", "timeout", "rate_limit"}:
            return True
        detail = (item.get("type", "") + " " + item.get("message", "")).lower()
        if any(marker in detail for marker in ("connectionclosed", "1006", "server disconnected", "ws connection closed")):
            return True
    return isinstance(exc, (ConnectionError, TimeoutError))


class EdgeVoiceSwitchRequested(Exception):
    """Stop only a pending online synthesis, not the entire video."""


class EdgeTTSDeferred(RuntimeError):
    """A cooperative queue handoff, not a file failure."""

    def __init__(self, details):
        self.details = dict(details)
        super().__init__("Edge TTS: ожидание восстановления соединения.")


class SelectedEdgeRecoveryBudget:
    """One cumulative outage budget and adaptive request admission per video.

    Normal synthesis does not consume the budget. Outage time is counted once,
    even when multiple workers wait concurrently.
    """

    def __init__(self, limit=SELECTED_EDGE_RECOVERY_SEC, clock=None, *, defer_enabled=False, initial_round=0):
        self.limit = None if limit is None else float(limit)
        self.clock = clock or time.monotonic
        self.lock = threading.Lock()
        self.spent = 0.0
        self.since = None
        self.in_flight = 0
        self.next_retry = 0.0
        self.retry_round = max(0, min(5, int(initial_round)))
        self.defer_enabled = bool(defer_enabled)
        self.failed_probes = 0
        self.deferred = False
        self.failed_segment = None
        self.permanent_error = ""
        self.switch_open = True
        self.switch_requested = False

    def _remaining(self):
        if self.limit is None:
            return float("inf")
        elapsed = 0.0 if self.since is None else max(0.0, self.clock() - self.since)
        return max(0.0, self.limit - self.spent - elapsed)

    def remaining(self):
        with self.lock:
            return self._remaining()

    def recovering(self):
        with self.lock:
            return self.since is not None

    def failure(self, *, schedule=False, can_defer=False, segment_index=None):
        with self.lock:
            if self.since is None:
                self.since = self.clock()
            if schedule:
                delay = SELECTED_EDGE_RETRY_DELAYS[min(self.retry_round, len(SELECTED_EDGE_RETRY_DELAYS) - 1)]
                self.retry_round = min(5, self.retry_round + 1)
                self.next_retry = max(self.next_retry, self.clock() + delay)
                if can_defer:
                    self.failed_probes += 1
                    if self.failed_segment is None:
                        self.failed_segment = segment_index
                    if self.defer_enabled and (self.failed_probes >= 2 or self.retry_round >= 3):
                        self.deferred = True

    def request_voice_switch(self, commit=None):
        with self.lock:
            if not self.switch_open or self.switch_requested:
                return False
            if commit is not None and not commit():
                return False
            self.switch_requested = True
            self.deferred = True
            return True

    def voice_switch_requested(self):
        with self.lock:
            return self.switch_requested

    def close_voice_switch_window(self):
        with self.lock:
            self.switch_open = False

    def deferral(self):
        with self.lock:
            if not self.deferred or (self.permanent_error and not self.switch_requested):
                return None
            return {"retry_round": self.retry_round,
                    "retry_after_sec": max(1.0, self.next_retry - self.clock()),
                    "first_failed_segment": self.failed_segment,
                    "voice_switch_requested": self.switch_requested}

    def stop_permanent(self, exc):
        with self.lock:
            self.permanent_error = compact_exception(exc, max_len=400)

    def is_stopped(self):
        with self.lock:
            return self.deferred or bool(self.permanent_error)

    def seconds_until_retry(self):
        with self.lock:
            return max(0.0, self.next_retry - self.clock())

    def diagnostic_remaining(self):
        return None if self.limit is None else round(self.remaining(), 2)

    def recovered(self):
        with self.lock:
            if self.deferred or self.permanent_error:
                return
            if self.since is not None:
                self.spent += max(0.0, self.clock() - self.since)
                self.since = None
            self.next_retry = 0.0
            self.retry_round = 0
            self.failed_probes = 0
            self.failed_segment = None

    def try_enter(self):
        with self.lock:
            if (self.deferred or self.permanent_error or self._remaining() <= 0 or self.clock() < self.next_retry
                    or self.in_flight >= (1 if self.since is not None else 2)):
                return False
            self.in_flight += 1
            return True

    def leave(self):
        with self.lock:
            self.in_flight -= 1


class TTSGenerateMixin:
    """Focused behavior-preserving mixin extracted for AI-local navigation."""

    def _resolve_piper_cache_identities(self, *, report_substitution: bool = True) -> list[dict]:
        """Resolve every usable local Piper voice in automatic fallback order."""
        settings = getattr(self, "hybrid_translation_settings", {}) or {}
        preferred_id = str(settings.get("preferred_piper_voice") or "piper-dmitri-ru")
        manager = getattr(self, "_piper_manager", None)
        if manager is None:
            manager = self._piper_manager = RuntimeModelManager()
        list_method = getattr(manager, "installed_local_voices", None)
        if not callable(list_method):
            list_method = getattr(manager, "installed_piper_voices", None)
        if callable(list_method):
            resolved = list(list_method(preferred_id, language="ru"))
        else:  # Compatibility with older test doubles/extensions.
            first = manager.resolve_piper_voice(preferred_id, language="ru")
            resolved = [first] if first else []

        identities = []
        for resolved_voice_id, model_path in resolved:
            identities.append({
                "requested_voice_id": preferred_id,
                "resolved_voice_id": str(resolved_voice_id),
                "model_path": model_path,
                "voice_revision": _piper_model_revision(model_path),
            })

        if (report_substitution and identities and not getattr(self, "_locked_piper", "")
                and identities[0]["resolved_voice_id"] != preferred_id):
            self._problem(
                "tts_piper_voice_substituted",
                level="warning",
                message="Предпочитаемый локальный голос не установлен; выбран другой установленный локальный голос.",
                preferred_piper_voice=preferred_id,
                actual_piper_voice=identities[0]["resolved_voice_id"],
            )
        locked = getattr(self, "_locked_piper", "")
        if locked:
            identities = [item for item in identities if item["resolved_voice_id"] == locked]
        return identities

    def _resolve_piper_cache_identity(self, *, report_substitution: bool = True) -> dict:
        """Resolve the actual installed Piper voice and its file revision.

        Prepared WAV cache entries must be tied to the model bytes, otherwise a
        voice update can keep serving audio prepared from the previous model.
        """
        settings = getattr(self, "hybrid_translation_settings", {}) or {}
        preferred_id = str(settings.get("preferred_piper_voice") or "piper-dmitri-ru")
        identities = self._resolve_piper_cache_identities(report_substitution=report_substitution)
        if not identities:
            return {
                "requested_voice_id": preferred_id,
                "resolved_voice_id": "",
                "model_path": None,
                "voice_revision": "",
            }
        return identities[0]

    async def _edge_tts_async(self, text: str, path: str, voice: str, rate: str = "+0%"):
        import edge_tts
        # Pitch специально оставляем 0 Hz: ускоряем темп, а не высоту голоса.
        timeout = edge_tts_timeout_for_text(text)
        budget = self.__dict__.get("_selected_edge_recovery_budget")
        if getattr(self, "_voice_mode", "auto") == "edge" and budget is not None and budget.recovering():
            timeout = min(timeout, budget.remaining())
            if timeout <= 0:
                raise TimeoutError("Исчерпан лимит восстановления Edge TTS для видео")
        async def save_audio():
            await edge_tts.Communicate(text, voice, rate=rate, pitch="+0Hz").save(path)

        async def save_with_switch():
            if budget is None or getattr(self, "_voice_mode", "auto") != "edge":
                return await save_audio()
            if budget.voice_switch_requested():
                raise EdgeVoiceSwitchRequested()
            task = asyncio.create_task(save_audio())
            try:
                while True:
                    if budget.voice_switch_requested():
                        raise EdgeVoiceSwitchRequested()
                    done, _ = await asyncio.wait({task}, timeout=.25)
                    if done:
                        return task.result()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        await asyncio.wait_for(save_with_switch(), timeout=timeout)

    def _run_edge_tts(self, text: str, path: str, voice: str, rate: str = "+0%"):
        asyncio.run(self._edge_tts_async(text, path, voice, rate=rate))

    @property
    def _last_piper_provider_identity(self):
        return getattr(getattr(self, "_piper_thread", None), "identity", None)

    @_last_piper_provider_identity.setter
    def _last_piper_provider_identity(self, value):
        local = self.__dict__.setdefault("_piper_thread", threading.local())
        local.identity = value

    def generate_tts(self, text: str, path: str, voice: str, rate_pct: int = 0,
                     segment_index: int = 0, allow_gtts: bool | None = None) -> str | None:
        self._check_cancel()
        text = normalize_tts_text(text)
        if not text:
            return None

        if allow_gtts is None:
            allow_gtts = bool(self._tts_allow_gtts_fallback)

        rate_pct = int(max(-20, min(35, rate_pct)))
        rate = f"{rate_pct:+d}%"
        target_code = self.target_info.get("code") or "target"
        text_hash = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
        edge_key = self.tts_cache.make_key(text, voice, rate_pct, "edge_tts", target_code)

        # CODEX-PHASE TG1 EDGE_CACHE — exact selected-voice Edge TTS cache lookup
        mode = getattr(self, "_voice_mode", "auto")
        if mode != "piper":
            return self._edge_or_fallback(text, path, voice, rate_pct, segment_index,
                                          allow_gtts, rate, target_code, text_hash, edge_key)
        return self._fallback_voice(text, path, voice, rate_pct, segment_index, False, target_code, text_hash)

    def _edge_or_fallback(self, text, path, voice, rate_pct, segment_index, allow_gtts,
                          rate, target_code, text_hash, edge_key):
        with self.tts_cache.key_lock(edge_key):
            if self.tts_cache.restore(edge_key, path):
                self._increment_tts_stat("cache_hits")
                self._increment_tts_stat("edge_cache_hits")
                return "edge_tts"

            # Explicit online voice must wait for recovery, never switch voices.
            if getattr(self, "_voice_mode", "auto") == "edge":
                return self._retry_selected_edge(text, path, voice, rate_pct, segment_index,
                                                 rate, target_code, text_hash, edge_key)

            # CODEX-PHASE TG2 EDGE_ATTEMPTS — bounded Edge TTS attempts and network-storm handling
            edge_mode = self.edge_network_guard.claim_probe_or_bypass()
            if edge_mode == "bypass":
                self._increment_tts_stat("edge_bypassed")
            else:
                edge_attempts = 1 if edge_mode == "probe" else 3
                for attempt in range(1, edge_attempts + 1):
                    self._check_cancel()
                    parallel_acquired = False
                    probe_acquired = False
                    try:
                        self._acquire_network_gate(self.edge_parallel_gate)
                        parallel_acquired = True
                        if edge_mode == "probe":
                            self._acquire_network_gate(self.edge_probe_gate)
                            probe_acquired = True
                        if os.path.exists(path):
                            os.remove(path)
                        self._run_edge_tts(text, path, voice, rate=rate)
                        if os.path.exists(path) and os.path.getsize(path) > 200:
                            self.edge_network_guard.record_success("edge_tts")
                            self.tts_cache.store(
                                edge_key,
                                path,
                                {
                                    "provider": "edge_tts",
                                    "target_language": target_code,
                                    "voice": voice,
                                    "rate_pct": rate_pct,
                                    "text_length": len(text),
                                    "text_sha256": text_hash,
                                },
                            )
                            self._increment_tts_stat("edge_created")
                            return "edge_tts"
                        raise RuntimeError("TTS создал пустой файл")
                    except CancelledError:
                        raise
                    except Exception as exc:
                        report_detail = self.edge_network_guard.record_failure("edge_tts", exc)
                        if report_detail:
                            self.log(
                                f"        ⚠️ EdgeTTS сегмент {segment_index}, {rate}, "
                                f"попытка {attempt}/{edge_attempts}: {compact_exception(exc)}"
                            )
                            self._problem(
                                "tts_retry",
                                level="warning",
                                message=(
                                    "Сетевая генерация Edge TTS не удалась; будет ограниченный повтор. "
                                    "Дальше программа автоматически выберет Piper или gTTS."
                                ),
                                tts_segment_index=segment_index,
                                attempt=attempt,
                                attempts_total=edge_attempts,
                                request_mode=edge_mode,
                                rate=rate,
                                voice=voice,
                                text_length=len(text),
                                text_sha256=text_hash,
                                exception={
                                    "type": type(exc).__name__,
                                    "category": classify_exception(exc),
                                    "message": compact_exception(exc, max_len=1000),
                                    "chain": exception_chain(exc),
                                },
                            )
                        # После начала шторма не держим VPN тремя повторными WebSocket-запросами.
                        if self.edge_network_guard.is_active():
                            break
                        if attempt < edge_attempts:
                            if probe_acquired:
                                self.edge_probe_gate.release()
                                probe_acquired = False
                            if parallel_acquired:
                                self.edge_parallel_gate.release()
                                parallel_acquired = False
                            self._sleep_or_cancel(progressive_retry_delay(attempt, base=2.0, maximum=12.0))
                    finally:
                        if probe_acquired:
                            self.edge_probe_gate.release()
                        if parallel_acquired:
                            self.edge_parallel_gate.release()

        if getattr(self, "_voice_mode", "auto") == "edge":
            return None
        return self._fallback_voice(text, path, voice, rate_pct, segment_index,
                                    allow_gtts, target_code, text_hash)

    def _retry_selected_edge(self, text, path, voice, rate_pct, segment_index,
                             rate, target_code, text_hash, edge_key):
        """Recover a selected voice, or cooperatively return it to the durable queue."""
        guard = self.edge_network_guard
        budget = self.__dict__.get("_selected_edge_recovery_budget")
        if budget is None:
            budget = SelectedEdgeRecoveryBudget(clock=guard.clock)
        attempts = 0
        unknown_failures = 0
        waiting = False

        def wait_retry(seconds):
            deadline = budget.clock() + max(0.0, seconds)
            while not budget.is_stopped():
                self._check_cancel()
                left = deadline - budget.clock()
                if left <= 0:
                    break
                self._sleep_or_cancel(min(1.0, left))
        # A faster variant is optional: the existing WAV can be stretched locally.
        if rate_pct and (budget.remaining() <= 0 or budget.recovering() or guard.is_active()):
            return None
        while unknown_failures < 8 and budget.remaining() > 0:
            self._check_cancel()
            if budget.is_stopped():
                return None
            if not budget.try_enter():
                delay = max(.25, min(5.0, budget.seconds_until_retry()))
                wait_retry(min(delay, budget.remaining()))
                continue
            acquired = False
            mode = "bypass"
            try:
                self._acquire_network_gate(self.edge_parallel_gate)
                acquired = True
                if budget.remaining() <= 0 or budget.is_stopped():
                    break
                mode = guard.claim_probe_or_bypass()
                if mode != "bypass":
                    attempts += 1
                    try:
                        if os.path.exists(path):
                            os.remove(path)
                        self._run_edge_tts(text, path, voice, rate=rate)
                        if not os.path.exists(path) or os.path.getsize(path) <= 200:
                            raise RuntimeError("TTS создал пустой файл")
                    except EdgeVoiceSwitchRequested:
                        if mode == "probe":
                            guard.abandon_probe()
                        # Never store a partly received audio file in the cache.
                        try:
                            if os.path.exists(path):
                                os.remove(path)
                        except OSError:
                            pass
                        return None
                    except CancelledError:
                        if mode == "probe":
                            guard.abandon_probe()
                        raise
                    except Exception as exc:
                        if isinstance(exc, (PermissionError, FileNotFoundError)):
                            if mode == "probe":
                                guard.abandon_probe()
                            if not rate_pct:
                                budget.stop_permanent(exc)
                            raise
                        transient = _selected_edge_transient(exc)
                        if not transient and (isinstance(exc, (ValueError, TypeError))
                                              or _edge_http_status(exc) is not None):
                            if mode == "probe":
                                guard.abandon_probe()
                            if not rate_pct:
                                budget.stop_permanent(exc)
                                self._problem("edge_selected_voice_configuration_error", level="error",
                                              voice=voice, tts_segment_index=segment_index,
                                              exception=compact_exception(exc))
                            return None
                        if not transient:
                            unknown_failures += 1
                        budget.failure(schedule=True, can_defer=transient and not rate_pct, segment_index=segment_index)
                        guard.record_failure("edge_tts", exc)
                        self._problem("tts_retry", level="warning",
                                      message="Сбой онлайн-озвучки; выбранный голос сохранён.",
                                      voice=voice, tts_segment_index=segment_index, attempt=attempts,
                                      transient=transient, request_mode=mode,
                                      next_retry_sec=round(max(budget.seconds_until_retry(), guard.seconds_until_probe()), 2),
                                      recovery_remaining_sec=budget.diagnostic_remaining(),
                                      exception={"type": type(exc).__name__, "category": classify_exception(exc),
                                                 "traceback": redact_diagnostic_text(traceback.format_exc()),
                                                 "message": compact_exception(exc, max_len=1000),
                                                 "chain": exception_chain(exc)})
                        if rate_pct or budget.is_stopped():
                            return None
                        if transient and self.__dict__.get("_edge_preflight_active", False):
                            delay = max(budget.seconds_until_retry(), guard.seconds_until_probe())
                            self.set_progress(55, f"Ожидание Edge TTS: 0/{self._tts_total_jobs} реплик. Повтор через {int(delay + .999)} с")
                        self.log(f"   Edge TTS: реплика {segment_index}, попытка {attempts}: {compact_exception(exc)}")
                    else:
                        guard.record_success("edge_tts")
                        if not guard.is_active():
                            budget.recovered()
                        self.tts_cache.store(edge_key, path, {
                            "provider": "edge_tts", "target_language": target_code, "voice": voice,
                            "rate_pct": rate_pct, "text_length": len(text), "text_sha256": text_hash,
                        })
                        self._increment_tts_stat("edge_created")
                        if attempts > 1 or waiting:
                            self._problem("edge_selected_voice_recovered", message="Выбранный голос ответил.",
                                          voice=voice, tts_segment_index=segment_index, attempt=attempts,
                                          recovery_remaining_sec=budget.diagnostic_remaining())
                        return "edge_tts"
                else:
                    budget.failure()
            finally:
                if acquired:
                    self.edge_parallel_gate.release()
                budget.leave()
            if mode == "bypass":
                if not waiting:
                    self._problem("edge_selected_voice_waiting", message="Ожидание восстановления онлайн-голоса.",
                                  voice=voice, tts_segment_index=segment_index,
                                  recovery_remaining_sec=budget.diagnostic_remaining())
                    self.log("   Ожидаю восстановления онлайн-озвучивания; голос не меняется.")
                    waiting = True
                if rate_pct:
                    return None
                delay = max(1.0, guard.seconds_until_probe(), budget.seconds_until_retry())
            else:
                delay = max(guard.seconds_until_probe(), budget.seconds_until_retry())
            if unknown_failures < 8 and budget.remaining() > 0:
                wait_retry(min(max(.25, delay), budget.remaining()))
        self._check_cancel()
        if rate_pct or budget.is_stopped():
            return None
        self._problem("tts_generation_attempts_exhausted", level="error",
                      message="Восстановление остановлено после неизвестных ошибок или заданного лимита; готовые реплики сохранены.",
                      voice=voice, tts_segment_index=segment_index, attempts=attempts,
                      recovery_remaining_sec=budget.diagnostic_remaining(),
                      recovery_limit_sec=budget.limit)
        return None

    def _fallback_voice(self, text, path, voice, rate_pct, segment_index,
                        allow_gtts, target_code, text_hash):
        rate = f"{rate_pct:+d}%"
        # CODEX-PHASE TG3 FALLBACK_GATE — local Piper is allowed immediately because
        # it does not touch the network.  Native Edge rate requests still return None;
        # the normal-rate Piper audio can be time-stretched later by the existing pipeline.
        if rate_pct != 0:
            return None

        settings = getattr(self, "hybrid_translation_settings", {}) or {}
        if bool(settings.get("local_piper_fallback", True)) and target_code == "ru":
            preferred_id = str(settings.get("preferred_piper_voice") or "piper-dmitri-ru")
            piper_errors = []
            try:
                identities = self._resolve_piper_cache_identities()
            except Exception as exc:
                identities = []
                piper_errors.append((preferred_id, exc))

            if not identities and not piper_errors and not getattr(self, "_piper_offer_sent", False):
                self._piper_offer_sent = True
                self._problem("local_model_suggested", message="Не найден локальный голос.",
                              model_id=(SILERO_ID if preferred_id.startswith("silero-") else preferred_id))
            for identity in identities:
                preferred_id = identity["requested_voice_id"]
                resolved_voice_id = identity["resolved_voice_id"]
                model_path = identity["model_path"]
                voice_revision = identity["voice_revision"]
                try:
                    piper_key = self.tts_cache.make_key(
                        text, resolved_voice_id, 0, "piper", target_code,
                        {"voice_revision": voice_revision},
                    )
                    with self.tts_cache.key_lock(piper_key):
                        if self.tts_cache.restore(piper_key, path):
                            self._increment_tts_stat("cache_hits")
                            self._increment_tts_stat("piper_cache_hits")
                            self._last_piper_provider_identity = identity
                            self._set_final_tts_provider(segment_index, "piper")
                            return "piper"
                        if os.path.exists(path):
                            os.remove(path)
                        if resolved_voice_id.startswith("silero-"):
                            from videotranslator.tts.silero import SileroVoice
                            engine = self.__dict__.setdefault("_silero_voice_engine", SileroVoice())
                            engine.synthesize(text, model_path, path, resolved_voice_id)
                        else:
                            if getattr(self, "_piper_voice_engine", None) is None:
                                self._piper_voice_engine = PiperVoice()
                            self._piper_voice_engine.synthesize(text, model_path, path)
                        if os.path.exists(path) and os.path.getsize(path) > 1000:
                            self.tts_cache.store(
                                piper_key,
                                path,
                                {
                                    "provider": "piper",
                                    "target_language": target_code,
                                    "voice_model": resolved_voice_id,
                                    "requested_voice_model": preferred_id,
                                    "voice_path": str(model_path),
                                    "voice_revision": voice_revision,
                                    "text_length": len(text),
                                    "text_sha256": text_hash,
                                },
                            )
                            self._last_piper_provider_identity = identity
                            count = self._increment_tts_stat("piper_created")
                            if count <= 3 or count % 50 == 0:
                                self.log(
                                    f"        📴 [{segment_index}] Локальная озвучка ({resolved_voice_id}); "
                                    f"сегментов: {count}"
                                )
                            self._set_final_tts_provider(segment_index, "piper")
                            return "piper"
                        raise RuntimeError("Пустой WAV при локальной озвучке")
                except Exception as exc:
                    piper_errors.append((resolved_voice_id, exc))
                    self._increment_tts_stat("piper_failures")
                    self._problem(
                        "tts_piper_voice_failed_trying_next",
                        level="warning",
                        message=("Закреплённый голос не сработал." if getattr(self, "_locked_piper", "")
                                 else "Локальный голос не сработал. Проверяем оставшиеся голоса."),
                        tts_segment_index=segment_index,
                        preferred_piper_voice=preferred_id,
                        failed_piper_voice=resolved_voice_id,
                        remaining_local_voices=max(0, len(identities) - len(piper_errors)),
                        exception={
                            "type": type(exc).__name__,
                            "category": classify_exception(exc),
                            "message": compact_exception(exc, max_len=1000),
                        },
                    )

            if piper_errors:
                last_voice, last_exc = piper_errors[-1]
                if (not getattr(self, "_piper_offer_sent", False)
                        and isinstance(last_exc, (RuntimeError, ImportError))
                        and not last_voice.startswith("silero-") and not PiperVoice().available()):
                    self._piper_offer_sent = True
                    self._problem("local_model_suggested", message="Недоступен движок Piper.",
                                  model_id="piper-engine")
                self._problem(
                    "tts_piper_fallback_failed",
                    level="warning",
                    message=("Закреплённый голос недоступен. Другой голос не подставлен."
                             if getattr(self, "_locked_piper", "") else "Не удалось озвучить фразу локально."),
                    tts_segment_index=segment_index,
                    preferred_piper_voice=preferred_id,
                    attempted_piper_voices=[voice_id for voice_id, _exc in piper_errors],
                    exception={
                        "type": type(last_exc).__name__,
                        "category": classify_exception(last_exc),
                        "message": compact_exception(last_exc, max_len=1000),
                        "chain": exception_chain(last_exc),
                    },
                )

        if getattr(self, "_voice_mode", "auto") == "piper":
            return None
        if not allow_gtts:
            self._increment_tts_stat("edge_deferred")
            self._begin_edge_voice_preservation(reason="edge_base_voice_unavailable")
            return None

        # CODEX-PHASE TG4 GTTS_FALLBACK — cache, bounded gTTS attempts and fallback accounting
        # gTTS не умеет такой же аккуратный rate/pitch, поэтому используем его только как резерв.
        gtts_lang = self.target_info.get("gtts") or self.target_info.get("code") or "en"
        gtts_key = self.tts_cache.make_key(text, voice, 0, "gtts", gtts_lang)
        last_gtts_error = None
        with self.tts_cache.key_lock(gtts_key):
            if self.tts_cache.restore(gtts_key, path):
                self._increment_tts_stat("cache_hits")
                self._mark_gtts_fallback(segment_index)
                return "gtts"

            install_requests_default_timeout()
            from gtts import gTTS
            for attempt in range(1, 4):
                gtts_acquired = False
                try:
                    self._check_cancel()
                    self.gtts_network_guard.before_request(self._sleep_or_cancel)
                    self._acquire_network_gate(self.gtts_parallel_gate)
                    gtts_acquired = True
                    if os.path.exists(path):
                        os.remove(path)
                    try:
                        speech = gTTS(
                            text=text,
                            lang=gtts_lang,
                            slow=False,
                            timeout=(NETWORK_CONNECT_TIMEOUT_SEC, NETWORK_READ_TIMEOUT_SEC),
                        )
                    except TypeError:
                        # gTTS < 2.5 did not expose timeout; the requests default patch
                        # remains as compatibility fallback, but current requirements use 2.5+.
                        speech = gTTS(text=text, lang=gtts_lang, slow=False)
                    speech.save(path)
                    if os.path.exists(path) and os.path.getsize(path) > 200:
                        self.gtts_network_guard.record_success("gtts")
                        self.tts_cache.store(
                            gtts_key,
                            path,
                            {
                                "provider": "gtts",
                                "target_language": gtts_lang,
                                "requested_voice": voice,
                                "voice_selection_supported": False,
                                "rate_pct": 0,
                                "text_length": len(text),
                                "text_sha256": text_hash,
                            },
                        )
                        fallback_count = self._mark_gtts_fallback(segment_index)
                        if fallback_count <= 3 or fallback_count % 50 == 0:
                            self.log(
                                f"        ↩️ [{segment_index}] Google TTS (резерв); "
                                f"всего резервных сегментов: {fallback_count}"
                            )
                        return "gtts"
                    raise RuntimeError("Google TTS создал пустой файл")
                except CancelledError:
                    raise
                except Exception as exc:
                    last_gtts_error = exc
                    self._increment_tts_stat("gtts_retries")
                    report_detail = self.gtts_network_guard.record_failure("gtts", exc)
                    if report_detail and attempt < 3:
                        self.log(
                            f"        ⚠️ Google TTS сегмент {segment_index}, "
                            f"попытка {attempt}/3: {compact_exception(exc)}"
                        )
                        self._problem(
                            "tts_gtts_retry",
                            level="warning",
                            message="Резервный Google TTS временно недоступен; будет повторная попытка.",
                            tts_segment_index=segment_index,
                            attempt=attempt,
                            attempts_total=3,
                            text_length=len(text),
                            text_sha256=text_hash,
                            exception={
                                "type": type(exc).__name__,
                                "category": classify_exception(exc),
                                "message": compact_exception(exc, max_len=1000),
                                "chain": exception_chain(exc),
                            },
                        )
                    if gtts_acquired:
                        self.gtts_parallel_gate.release()
                        gtts_acquired = False
                    if attempt < 3:
                        self._sleep_or_cancel(progressive_retry_delay(attempt, base=3.0, maximum=15.0))
                finally:
                    if gtts_acquired:
                        self.gtts_parallel_gate.release()

        # CODEX-PHASE TG5 EXHAUSTED — report exhausted fallback cycle without losing segment recovery state
        if last_gtts_error is not None:
            self.log(
                f"        ⚠️ Google TTS сегмент {segment_index} не сработал после 3 попыток: "
                f"{compact_exception(last_gtts_error)}"
            )
            self._problem(
                "tts_generation_attempts_exhausted",
                level="warning",
                message="Текущий цикл Edge TTS и разрешённого gTTS исчерпан; сегмент будет повторён.",
                tts_segment_index=segment_index,
                voice=voice,
                rate=rate,
                text_length=len(text),
                text_sha256=text_hash,
                exception={
                    "type": type(last_gtts_error).__name__,
                    "category": classify_exception(last_gtts_error),
                    "message": compact_exception(last_gtts_error, max_len=1000),
                    "chain": exception_chain(last_gtts_error),
                },
            )

        return None

    def _tts_segment_log(self, index: int, message: str):
        text = str(message).strip()
        self.log(f"      [TTS-сегмент {index}] {text}")
        lowered = text.lower()
        if any(marker in lowered for marker in ("⚠", "ошибка", "timeout", "stderr")):
            self._problem(
                "tts_processing_warning",
                level="warning",
                message="Ошибка локальной подготовки TTS-аудио.",
                tts_segment_index=index,
                detail=redact_diagnostic_text(text, max_len=3000),
            )
