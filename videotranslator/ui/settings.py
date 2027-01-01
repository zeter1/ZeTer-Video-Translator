"""Method owner for App: save_settings, load_settings, _on_close."""

from __future__ import annotations

from videotranslator.ui import dialogs as messagebox
from copy import deepcopy
import tkinter as tk
import time
from videotranslator.config import DEFAULT_TARGET_LANGUAGE, MODELS_MAP, SETTINGS_LANGUAGE_VERSION, SPEECH_SPEED_LIMITS, TARGET_LANGUAGES, TOTAL_MAX_SPEECH_SPEED, get_target_language, get_target_language_by_code, get_voice_options
from videotranslator.core.diagnostics import classify_exception, compact_exception
from videotranslator.core.io import backup_corrupt_file
from videotranslator.recovery.batch import save_batch_recovery_state
from videotranslator.core.settings_io import atomic_write_json, read_json
from videotranslator.translation.context import TOPIC_PROFILES
from videotranslator.ui.mixer_settings import mixer_form, restore_mixer_form


class UISettingsMixin:
    """Behavior-preserving methods extracted from the legacy monolith."""

    def _cancel_scheduled_settings_save(self):
        callback_id = getattr(self, "_settings_save_after_id", None)
        self._settings_save_after_id = None
        if not callback_id:
            return
        try:
            self.root.after_cancel(callback_id)
        except Exception:
            pass

    def _schedule_settings_save(self, delay_ms: int = 300):
        """Coalesce noisy slider callbacks into one durable settings commit."""
        if self._suspend_save or getattr(self, "_closing", False):
            return
        self._cancel_scheduled_settings_save()

        def persist():
            self._settings_save_after_id = None
            self.save_settings()

        try:
            self._settings_save_after_id = self.root.after(max(0, int(delay_ms)), persist)
        except Exception:
            # If Tk scheduling is unavailable during an unusual lifecycle edge,
            # prefer one synchronous save over silently losing the user setting.
            self._settings_save_after_id = None
            self.save_settings()

    def save_settings(self, *_):
        if self._suspend_save:
            return
        self._cancel_scheduled_settings_save()
        try:
            language_label = self.combo_language.get() or DEFAULT_TARGET_LANGUAGE
            target_info = get_target_language(language_label)
            voices = get_voice_options(language_label)
            from videotranslator.subtitles import options
            data = {
                "subtitles": options(getattr(self, "subtitles", None)),
                "language_default_version": SETTINGS_LANGUAGE_VERSION,
                "light_theme": getattr(self, "light_theme", False),
                "show_notifications": getattr(self, "show_notifications", True),
                "language_code": target_info.get("code", "en"),
                "language_label": language_label,
                "voice_code": voices.get(self.combo_voice.get(), ""),
                "auto_ru": self.var_auto_ru.get() if hasattr(self, "var_auto_ru") else True,
                "voice_mode": getattr(self, "voice_mode", "auto"),
                "pronunciation": getattr(self, "pronunciation", ""),
                "model_idx": max(0, self.combo_model.current()),
                "review": bool(self.var_review.get()),
                "keep": bool(self.var_keep.get()),
                "volume": int(self.var_volume.get()),
                "voice_volume": int(self.var_voice_volume.get()),
                "highpass": int(self.var_highpass.get()),
                "lowpass": int(self.var_lowpass.get()),
                "denoise": bool(self.var_denoise.get()),
                "loudness": int(self.var_loudness.get()),
                "speed_limit": float(self.combo_speed.get() or TOTAL_MAX_SPEECH_SPEED),
                "hybrid_local_first": bool(getattr(self, "var_hybrid_local_first", None).get()) if hasattr(self, "var_hybrid_local_first") else True,
                "translation_quality": self.var_translation_quality.get() if hasattr(self, "var_translation_quality") else "fast",
                "translation_profile": self.var_translation_profile.get() if hasattr(self, "var_translation_profile") else "auto",
                "translation_context_online_consent": (hasattr(self, "var_translation_quality")
                    and self.var_translation_quality.get() == "smart"
                    and hasattr(self, "var_translation_context_online_consent")
                    and self.var_translation_context_online_consent.get() is True),
                "auto_install_argos_pairs": bool(getattr(self, "var_auto_install_argos", None).get()) if hasattr(self, "var_auto_install_argos") else True,
                "local_piper_fallback": bool(getattr(self, "var_local_piper_fallback", None).get()) if hasattr(self, "var_local_piper_fallback") else True,
                "auto_update_local_ai": bool(getattr(self, "var_auto_update_local_ai", None).get()) if hasattr(self, "var_auto_update_local_ai") else True,
                "preferred_piper_voice": self._preferred_piper_voice_id() if hasattr(self, "_preferred_piper_voice_id") else "piper-dmitri-ru",
                "output_dir": str(self.var_output_dir.get() or "") if hasattr(self, "var_output_dir") else "",
            }
            if hasattr(self, "var_mix_preview"):
                mix = mixer_form(self)
                data.update(mix_preview=mix["mixPreview"], mix_duck=mix["mixDuck"],
                            mix_preset=mix["mixPreset"])
            atomic_write_json(self.config_file, data)
            self._settings_failed = False
        except Exception as exc:
            self._settings_failed = True
            self._problem(
                "settings_save_failed",
                level="warning",
                message="Не удалось атомарно сохранить настройки программы.",
                config_path=str(self.config_file),
                exception={
                    "type": type(exc).__name__,
                    "category": classify_exception(exc),
                    "message": compact_exception(exc, max_len=1000),
                },
            )


    def load_settings(self):
        if not self.config_file.exists():
            return
        try:
            data = read_json(self.config_file)
            if not isinstance(data, dict):
                raise ValueError("Корень файла настроек должен быть JSON-объектом")

            if int(data.get("language_default_version", 0)) >= SETTINGS_LANGUAGE_VERSION:
                saved_label = data.get("language_label")
                language_label = saved_label if saved_label in TARGET_LANGUAGES else get_target_language_by_code(data.get("language_code"))
            else:
                language_label = DEFAULT_TARGET_LANGUAGE
            self.combo_language.set(language_label)
            self._refresh_voice_list(language_label, preferred_voice_code=data.get("voice_code"))
            if hasattr(self, "var_auto_ru"):
                self.var_auto_ru.set(data.get("auto_ru") is not False)
            from videotranslator.subtitles import options
            self.subtitles = options(data.get("subtitles"))
            self.light_theme = data.get("light_theme") is True
            self.show_notifications = data.get("show_notifications") is not False
            mode = data.get("voice_mode")
            self.voice_mode = mode if mode in ("edge", "piper") else "auto"
            from videotranslator.tts.pronunciation import parse_pronunciation
            words = data.get("pronunciation", "")
            try:
                if not isinstance(words, str):
                    raise ValueError("Неверный формат словаря")
                parse_pronunciation(words)
                self.pronunciation = words
            except ValueError:
                self.pronunciation = ""
                self._problem("pronunciation_invalid", level="warning",
                              message="Проверьте словарь произношения. Используются встроенные правила.")

            model_idx = max(0, min(int(data.get("model_idx", 1)), len(MODELS_MAP) - 1))
            volume = max(0, min(100, int(data.get("volume", 15))))
            voice_volume = max(50, min(150, int(data.get("voice_volume", 100))))
            highpass = max(0, min(220, int(data.get("highpass", 55))))
            lowpass = max(0, min(16000, int(data.get("lowpass", 0))))
            loudness = max(-24, min(-12, int(data.get("loudness", -16))))
            try:
                requested_speed = float(data.get("speed_limit", TOTAL_MAX_SPEECH_SPEED))
            except (TypeError, ValueError):
                requested_speed = TOTAL_MAX_SPEECH_SPEED
            speed_limit = min(SPEECH_SPEED_LIMITS, key=lambda value: abs(value - requested_speed))

            self.combo_model.current(model_idx)
            self.var_review.set(bool(data.get("review", True)))
            self.var_keep.set(bool(data.get("keep", False)))
            self.var_volume.set(volume)
            self.var_voice_volume.set(voice_volume)
            restore_mixer_form(self, data)
            self.var_highpass.set(highpass)
            self.var_lowpass.set(lowpass)
            self.var_denoise.set(bool(data.get("denoise", False)))
            self.var_loudness.set(loudness)
            self.combo_speed.set(f"{speed_limit:.2f}")
            if hasattr(self, "var_translation_quality"):
                mode = data.get("translation_quality", "fast")
                self.var_translation_quality.set(mode if mode in ("offline", "fast", "smart", "max") else "fast")
            if hasattr(self, "var_translation_profile"):
                profile = data.get("translation_profile", "auto")
                self.var_translation_profile.set(profile if profile in TOPIC_PROFILES else "auto")
            if hasattr(self, "var_translation_context_online_consent"):
                self.var_translation_context_online_consent.set(
                    data.get("translation_quality") == "smart"
                    and data.get("translation_context_online_consent") is True)
            if hasattr(self, "var_hybrid_local_first"):
                self.var_hybrid_local_first.set(bool(data.get("hybrid_local_first", True)))
            if hasattr(self, "var_auto_install_argos"):
                self.var_auto_install_argos.set(bool(data.get("auto_install_argos_pairs", True)))
            if hasattr(self, "var_local_piper_fallback"):
                self.var_local_piper_fallback.set(bool(data.get("local_piper_fallback", True)))
            if hasattr(self, "var_auto_update_local_ai"):
                self.var_auto_update_local_ai.set(bool(data.get("auto_update_local_ai", True)))
            if hasattr(self, "_set_preferred_piper_voice_id"):
                self._set_preferred_piper_voice_id(str(data.get("preferred_piper_voice") or "piper-dmitri-ru"))
            if hasattr(self, "var_output_dir"):
                self.var_output_dir.set(str(data.get("output_dir") or ""))
            self.lbl_vol.config(text=f"Громкость оригинала: {volume}%")
            self.lbl_voice_vol.config(text=f"Громкость новой озвучки: {voice_volume}%")
            self.lbl_highpass.config(text=f"Убрать гул ниже: {'выкл' if highpass <= 0 else str(highpass) + ' Гц'}")
            self.lbl_lowpass.config(text=f"Смягчить верх: {'выкл' if lowpass < 2500 else str(lowpass) + ' Гц'}")
            self.lbl_loudness.config(text=f"Итоговая громкость: {loudness} LUFS")
        except Exception as exc:
            backup_path = ""
            backup_error = ""
            if isinstance(exc, (OSError, ValueError, TypeError, UnicodeError)):
                try:
                    backup = backup_corrupt_file(self.config_file, label="corrupt")
                    backup_path = str(backup or "")
                except OSError as backup_exc:
                    backup_error = compact_exception(backup_exc, max_len=700)
            self._problem(
                "settings_load_failed",
                level="warning",
                message=(
                    "Файл настроек не прочитан; программа продолжит с безопасными значениями интерфейса. "
                    "Исходный файл сохранён отдельной копией, если это было возможно."
                ),
                config_path=str(self.config_file),
                corrupt_backup_path=backup_path,
                corrupt_backup_error=backup_error,
                exception={
                    "type": type(exc).__name__,
                    "category": classify_exception(exc),
                    "message": compact_exception(exc, max_len=1000),
                },
            )


    def _finalize_close(self):
        """Close owned resources only after the worker had a chance to observe cancel."""
        observer = getattr(self, "_diagnostic_observer", None)
        if observer is not None:
            self._publish_diagnostic_queue_snapshot(force=True)
            observer.closing = True
            observer.stop()
        self._cancel_scheduled_settings_save()
        callback_id = getattr(self, "_task_dispatch_after_id", None)
        self._task_dispatch_after_id = None
        if callback_id:
            try:
                self.root.after_cancel(callback_id)
            except Exception:
                pass
        if getattr(self, "_ui_pump", None):
            self.root.after_cancel(self._ui_pump)
            self._ui_pump = None
        desktop = getattr(self, "desktop", None)
        if desktop:
            desktop.close()
        self._close_vpn_notice()
        try:
            if self.file_logger:
                self.file_logger.close()
        except Exception:
            pass
        if getattr(self, "_storage_import_request", None):
            # Leave Tk and the session journal alive for the offline copy. This
            # application owns the interpreter. No scheduled task may restart.
            self.root.withdraw()
            for child in self.root.winfo_children():
                if isinstance(child, tk.Toplevel):
                    child.withdraw()
            for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                self.root.tk.call("after", "cancel", timer)
            self.root.quit()
            return
        try:
            if self.problem_logger:
                self.problem_logger.close()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def _wait_for_worker_before_close(self):
        thread = getattr(self, "_worker_thread", None)
        worker_alive = bool(thread is not None and thread.is_alive())
        desktop = getattr(self, "desktop", None)
        if not worker_alive and not (desktop and desktop.preview_running()):
            self._finalize_close()
            return

        deadline = getattr(self, "_close_deadline_monotonic", None)
        if deadline is not None and time.monotonic() >= deadline:
            self._problem(
                "app_close_worker_timeout",
                level="warning",
                message=(
                    "Рабочий поток ещё не завершился; состояние сохранено, "
                    "блокировка очереди удерживается до его остановки."
                ),
                worker_name=getattr(thread, "name", "worker"),
            )
            # Report once, keep Tk alive and retain the queue lock while the
            # worker may still be writing. The bootstrap also guards unexpected
            # mainloop exit. Preview-only timeout retains its previous behavior.
            self._close_deadline_monotonic = None
            if not worker_alive:
                self._finalize_close()
                return
            try:
                self.lbl_status.config(text="Сохранено. Ожидание остановки рабочего потока...")
            except Exception:
                pass

        try:
            # _safe_after intentionally rejects callbacks after _closing=True.
            # This private shutdown poll is the one callback allowed to survive.
            self.root.after(100, self._wait_for_worker_before_close)
        except Exception:
            self._finalize_close()

    def _on_close(self):
        if self._closing:
            return

        if bool(getattr(self, "_model_action_running", False)):
            self._problem(
                "app_close_blocked_model_operation",
                level="warning",
                message=(
                    "Закрытие отложено: менеджер локальных моделей ещё выполняет проверку, "
                    "установку, обновление или удаление."
                ),
            )
            messagebox.showinfo(
                "Операция с локальными моделями",
                "Дождитесь завершения текущей операции с локальными моделями/голосами.\n\n"
                "Принудительное закрытие во время установки или обновления может оставить "
                "Python-пакет или языковую модель в неполном состоянии.",
            )
            return

        thread = getattr(self, "_worker_thread", None)
        worker_alive = bool(thread is not None and thread.is_alive())
        processing = bool(self._processing)
        if processing:
            if not messagebox.askyesno("Выход", "Остановить обработку, сохранить возможность продолжения и выйти?"):
                return
            if hasattr(self, "_task_queue_lock") and hasattr(self, "_task_queue_state"):
                if not self._request_active_task_shutdown():
                    self._show_queue_save_error("закрытие с сохранением задачи")
                    return
            elif self._resume_batch_state:
                # Legacy embeddings without the durable FIFO: save their state
                # first, without changing an already explicit cancellation.
                state = deepcopy(self._resume_batch_state)
                if state.get("status") not in {"cancellation_requested", "cancelled"}:
                    state["status"] = "interrupted"
                try:
                    save_batch_recovery_state(state)
                except (OSError, TypeError, ValueError) as exc:
                    self._problem(
                        "batch_recovery_save_failed", level="warning",
                        message="Закрытие остановлено: не удалось сохранить продолжение.",
                        exception={"type": type(exc).__name__,
                                   "category": classify_exception(exc),
                                   "message": compact_exception(exc)},
                    )
                    messagebox.showerror("Задача не сохранена",
                                         "Проверьте свободное место и права записи перед выходом.")
                    return
                self._resume_batch_state.update(state)
                if hasattr(self, "_persist_task_queue_safely"):
                    self._task_queue_dirty = True
                    if not self._persist_task_queue_safely():
                        return
            # Suppress UI callbacks before signalling the worker; checkpoint
            # persistence continues on the worker thread under the queue lock.
            self._closing = True
            self._cancel_event.set()
        elif worker_alive:
            # A final UI callback may already have cleared the busy flag while the
            # worker is still unwinding/closing its logger. Do not destroy Tk-owned
            # resources under that live thread.
            self._cancel_event.set()

        if bool(getattr(self, "_task_queue_dirty", False)) and hasattr(self, "_persist_task_queue_safely"):
            self._persist_task_queue_safely()

        self._problem(
            "app_close_requested",
            level="warning" if processing or worker_alive else "info",
            message="Пользователь закрыл программу.",
            processing=processing,
            worker_alive=worker_alive,
        )
        self.save_settings()
        self._closing = True

        desktop = getattr(self, "desktop", None)
        if desktop:
            desktop.stop_previews()
        if processing or worker_alive or (desktop and desktop.preview_running()):
            # FFmpeg cancellation is polled every ~250 ms. Give the batch worker a
            # bounded chance to kill/collect the child process and persist its final
            # cancellation state before GUI-owned loggers disappear. A daemon worker
            # is retained only as last-resort process-exit protection for blocking
            # third-party/network calls that Python cannot safely interrupt.
            # Whisper is processed in bounded chunks; allow the current chunk to
            # finish and observe cancellation instead of tearing down Tk/loggers below it.
            self._close_deadline_monotonic = time.monotonic() + (30.0 if processing or worker_alive else 3.0)
            self._wait_for_worker_before_close()
            return

        self._finalize_close()
