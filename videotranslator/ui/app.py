"""Tkinter App composition root and shared UI logging helpers."""

from __future__ import annotations

from pathlib import Path
import threading
import queue
import os
import sys
import tkinter as tk
from videotranslator.core.diagnostics import classify_exception, compact_exception, redact_diagnostic_text
from videotranslator.diagnostics.problem_logger import ProblemLogger
from videotranslator.ui.layout import UILayoutMixin
from videotranslator.ui.network import UINetworkMixin
from videotranslator.ui.queue import UIQueueMixin
from videotranslator.ui.batch import UIBatchMixin
from videotranslator.ui.review import UIReviewMixin
from videotranslator.ui.controls import UIControlsMixin
from videotranslator.ui.settings import UISettingsMixin
from videotranslator.ui.models_tab import UIModelsMixin
from videotranslator.ui.tasks import UITasksMixin
from videotranslator.ui.qwen_private import attach_private_startup


class App(UILayoutMixin, UINetworkMixin, UIQueueMixin, UIBatchMixin, UITasksMixin, UIReviewMixin, UIControlsMixin, UISettingsMixin, UIModelsMixin):
    """Tkinter application composition root."""

    def __init__(self, root: tk.Tk, *, _private_qwen_service=None):
        # Private acceptance callers explicitly supply an in-process service.
        # The public bootstrap supplies none and never reads a service from state.
        self.config_file = (Path.home() / ".video_translator_max_quality_sync.json"
                            if _private_qwen_service is None else attach_private_startup(self, _private_qwen_service))
        self.root = root
        self.root.title("ZeTer Video Translator")
        height = min(750, max(570, self.root.winfo_screenheight() - 115))
        self.desktop = None
        self.light_theme = False
        self.voice_mode = "auto"
        self.pronunciation = ""
        self.show_notifications = True
        modern = os.name == "nt" and "--classic" not in sys.argv
        if modern:
            width = max(690, min(1366, self.root.winfo_screenwidth() - 70))
            height = max(540, min(820, self.root.winfo_screenheight() - 115))
            self.root.configure(bg="#101115")
        else:
            width = 820
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(690, 540)
        self.root.resizable(True, True)

        self.video_files = []
        self._cancel_event = threading.Event()
        self._processing = False
        self._closing = False
        self._suspend_save = True
        self._settings_save_after_id = None
        self._ui_events = queue.SimpleQueue()
        self._safe_after_ids = set()
        self._ui_pump = self.root.after(25, self._drain_ui_events)
        self._worker_thread = None
        self._task_queue_lock = threading.RLock()
        self._task_queue_state = {"schema_version": 1, "tasks": []}
        self._task_queue_dirty = False
        self._active_task_id = None
        self._task_dispatch_after_id = None
        self._close_deadline_monotonic = None
        self.file_logger = None
        self.last_log_path = ""
        self.problem_logger = None
        self.problem_logger_error = ""
        self._resume_batch_state = None
        self._active_translator = None
        self._vpn_notice_window = None
        self._vpn_notice_status = None
        self._vpn_notice_detail = None
        try:
            self.problem_logger = ProblemLogger()
        except Exception as exc:
            self.problem_logger_error = f"{type(exc).__name__}: {compact_exception(exc)}"

        self._build_ui()
        self.load_settings()
        self._show_translation_mode()
        self._load_task_queue()
        self._suspend_save = False
        self._apply_keep_state(save=False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        if modern:
            from videotranslator.ui.desktop import Desktop
            self.desktop = Desktop(self)
            self.root._vt_desktop = self.desktop
            from videotranslator.ui.surfaces import app_icon, titlebar
            app_icon(self.root)
            titlebar(self.root, light=self.light_theme)
        self._safe_after(250, self._offer_batch_recovery)
        self._safe_after(900, self.schedule_model_maintenance)
        self._safe_after(1800, self._dispatch_next_task)


    def _drain_ui_events(self):
        self._ui_pump = None
        if self._closing:
            return
        try:
            for _ in range(120):
                if self._ui_events.empty() or self._closing:
                    break
                delay, func, args = self._ui_events.get()
                if delay:
                    self._safe_after(delay, func, *args)
                else:
                    func(*args)
        finally:
            if not self._closing:
                self._ui_pump = self.root.after(25, self._drain_ui_events)

    def _safe_after(self, delay_ms: int, func, *args):
        if self._closing:
            return False
        if threading.current_thread() is not threading.main_thread() and hasattr(self, "_ui_events"):
            self._ui_events.put((delay_ms, func, args))
            return True
        try:
            # A destroyed Tk widget removes its Tcl commands, not pending timers.
            # Keep ownership of timers submitted through this application boundary.
            def invoke():
                self._safe_after_ids.discard(callback_id)
                if not self._closing:
                    func(*args)

            callback_id = self.root.after(delay_ms, invoke)
            self._safe_after_ids.add(callback_id)
            return True
        except Exception as exc:
            self._problem(
                "ui_callback_schedule_failed",
                level="warning",
                message="Не удалось передать обновление в GUI-поток.",
                callback=getattr(func, "__name__", type(func).__name__),
                exception={
                    "type": type(exc).__name__,
                    "category": classify_exception(exc),
                    "message": compact_exception(exc, max_len=1000),
                },
            )
            return False


    def _cancel_safe_after_callbacks(self):
        for callback_id in tuple(self._safe_after_ids):
            try:
                self.root.after_cancel(callback_id)
            except tk.TclError:
                pass
            finally:
                self._safe_after_ids.discard(callback_id)

    def _problem(self, event: str, level: str = "info", message: str = "", **details):
        if event == "local_model_suggested" and not self._closing:
            self._safe_after(0, self._suggest_model, details.get("model_id", ""), details.get("language", ""))
        try:
            if self.problem_logger:
                self.problem_logger.event(event, level=level, message=message, **details)
        except Exception:
            pass


    def _log(self, msg: str):
        # Сначала пишем в .txt из любого потока, затем безопасно обновляем окно Tkinter.
        try:
            if self.file_logger:
                self.file_logger.write(msg)
        except Exception:
            pass

        text = str(msg)
        lowered = text.lower()
        error_markers = ("❌", "traceback", "критическая ошибка", "неожиданная ошибка")
        warning_markers = ("⚠", "timeout", "timed out", "ошибка", "stderr")
        # Эти сообщения уже получают отдельное структурированное событие с полным контекстом.
        # Не создаём второй runtime_* дубликат той же ошибки.
        structured_owner_markers = (
            "перевод сегмента",
            "edgetts сегмент",
            "google tts сегмент",
            "tts-сегмент",
            "сетевой шторм",
            "кодер ",
            "проверка результата (",
            "mp4 не прошёл проверку:",
            "❌ ошибка:",
            "неожиданная ошибка файла",
            "файл не обработан",
            "traceback (most recent call last)",
        )
        already_structured = any(marker in lowered for marker in structured_owner_markers)
        if not already_structured and any(marker in lowered for marker in error_markers):
            self._problem(
                "runtime_error_log",
                level="error",
                message=redact_diagnostic_text(text),
            )
        elif not already_structured and any(marker in lowered for marker in warning_markers):
            self._problem(
                "runtime_warning_log",
                level="warning",
                message=redact_diagnostic_text(text),
            )

        task_id = getattr(self, "_active_task_id", None)

        def do_log():
            if self._closing:
                return
            view = getattr(self, "desktop", None)
            if view and not view.closed:
                view.record(text, task_id)
            self.txt_log.config(state="normal")
            self.txt_log.insert(tk.END, msg + "\n")
            self.txt_log.see(tk.END)
            self.txt_log.config(state="disabled")

        self._safe_after(0, do_log)
