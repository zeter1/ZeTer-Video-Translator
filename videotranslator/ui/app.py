"""Tkinter App composition root and shared UI logging helpers."""

from __future__ import annotations

from pathlib import Path
import threading
import time
import queue
import os
import sys
import tkinter as tk
from videotranslator.core.paths import legacy_settings_path
from videotranslator.core.diagnostics import classify_exception, compact_exception, redact_diagnostic_text
from videotranslator.diagnostics.problem_logger import ProblemLogger
from videotranslator.diagnostics.evidence import SESSION, DiagnosticObserver, export_diagnostics, previous_diagnostic_session, queue_evidence
from videotranslator.ui.app_updates import check_for_updates
from videotranslator.ui.layout import UILayoutMixin
from videotranslator.ui.network import UINetworkMixin
from videotranslator.ui.queue import UIQueueMixin
from videotranslator.ui.batch import UIBatchMixin
from videotranslator.ui.review import UIReviewMixin
from videotranslator.ui.controls import UIControlsMixin
from videotranslator.ui.settings import UISettingsMixin
from videotranslator.ui.models_tab import UIModelsMixin
from videotranslator.ui.tasks import UITasksMixin


class App(UILayoutMixin, UINetworkMixin, UIQueueMixin, UIBatchMixin, UITasksMixin, UIReviewMixin, UIControlsMixin, UISettingsMixin, UIModelsMixin):
    """Tkinter application composition root."""

    def __init__(self, root: tk.Tk):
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

        self.config_file = legacy_settings_path()
        self.video_files = []
        self._cancel_event = threading.Event()
        self._processing = False
        self._closing = False
        self._suspend_save = True
        self._settings_save_after_id = None
        self._ui_events = queue.SimpleQueue()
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
        self._diagnostic_observer = None
        self._diagnostic_next_queue_snapshot = 0.0
        self._diagnostic_export_running = False
        self._resume_batch_state = None
        self._active_translator = None
        self._vpn_notice_window = None
        self._vpn_notice_status = None
        self._vpn_notice_detail = None
        try:
            self.problem_logger = ProblemLogger()
        except Exception as exc:
            self.problem_logger_error = f"{type(exc).__name__}: {compact_exception(exc)}"

        if self.problem_logger:
            self._start_diagnostic_observer()
        self._build_ui()
        self.load_settings()
        self._show_translation_mode()
        self._load_task_queue()
        self._publish_diagnostic_queue_snapshot(force=True)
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
        self._safe_after(1200, check_for_updates, self)
        self._safe_after(1800, self._dispatch_next_task)


    def _diagnostic_queue_snapshot(self):
        lock = self._task_queue_lock
        if not lock.acquire(blocking=False):
            return {"status": "queue_lock_busy"}
        try:
            return queue_evidence(self._task_queue_state, self._active_task_id, self._task_queue_dirty)
        finally:
            lock.release()

    def _publish_diagnostic_queue_snapshot(self, *, force=False):
        observer = getattr(self, "_diagnostic_observer", None)
        if observer is None:
            return
        now = time.monotonic()
        if not force and now < getattr(self, "_diagnostic_next_queue_snapshot", 0.0):
            return
        self._diagnostic_next_queue_snapshot = now + observer.interval
        try:
            observer.offer_queue_snapshot(self._diagnostic_queue_snapshot())
        except Exception:
            # Telemetry cannot interfere with the UI or queue.
            observer.offer_queue_snapshot({"status": "snapshot_failed"})

    def _start_diagnostic_observer(self):
        observer = None
        try:
            logger = self.problem_logger
            root = self.root
            observer = DiagnosticObserver(logger)
            previous = root.report_callback_exception

            def report_callback(exc_type, exc, tb):
                try:
                    logger.write_exception("ui_callback_failed", exc, stage="interface")
                except Exception:
                    pass
                try:
                    previous(exc_type, exc, tb)
                except Exception:
                    pass

            def on_destroy(event):
                if event.widget is root:
                    observer.stop()
                    if root.report_callback_exception is report_callback:
                        root.report_callback_exception = previous

            # Register cleanup before starting the daemon. The daemon itself
            # never owns any of these Tk callbacks, root or App references.
            root.bind("<Destroy>", on_destroy, add="+")
            root.report_callback_exception = report_callback
            self._diagnostic_observer = observer
            observer.start()
        except Exception as exc:
            if observer is not None:
                observer.stop()
            self._diagnostic_observer = None
            self._problem("diagnostic_observer_start_failed", level="warning", message=compact_exception(exc))

    def _export_diagnostics(self, *, task_id=None):
        from tkinter import filedialog, messagebox
        if not self.problem_logger or self._diagnostic_export_running:
            return
        logger = self.problem_logger
        previous_id = None
        if task_id is not None:
            task = self._task_snapshot(task_id)
            session_id = (task.get("batch_state") or {}).get("diagnostic_session_id")
            if (task.get("status") not in {"failed", "interrupted"} or not isinstance(session_id, str)
                    or len(session_id)>96 or not SESSION.fullmatch("session_" + session_id)):
                messagebox.showinfo("Диагностика", "Сеанс этой задачи недоступен. "
                                    "Выберите нужный запуск в разделе «Журнал».", parent=self.root)
                return
        else:
            session_id = logger.session_id
            try:
                previous_id = previous_diagnostic_session(logger.root_dir, session_id)
            except OSError:
                previous_id = None
        scope = ("Будут сохранены журналы всего сеанса, в котором выполнялась задача. "
                 if task_id is not None else "")
        if not messagebox.askyesno("Диагностика", scope + "Архив содержит технические сообщения и может содержать имена файлов или личные сведения. Проверьте его перед отправкой. Продолжить?", parent=self.root):
            return
        if previous_id:
            previous = messagebox.askyesnocancel("Диагностика", "Сохранить предыдущую сессию (например, после сбоя)?\nДа — предыдущую; Нет — текущую.", parent=self.root)
            if previous is None:
                return
            if previous:
                session_id = previous_id
        target = filedialog.asksaveasfilename(parent=self.root, defaultextension=".zip",
            initialfile="ZeTer-diagnostics-" + session_id + ".zip",
            filetypes=[("ZIP архив", "*.zip")], confirmoverwrite=False)
        if not target:
            return
        self._diagnostic_export_running = True

        def done(error):
            self._diagnostic_export_running = False
            if error:
                messagebox.showerror("Диагностика", error, parent=self.root)
            else:
                messagebox.showinfo("Диагностика", "Архив сохранён. Проверьте его перед отправкой.", parent=self.root)

        def worker():
            error = ""
            try:
                export_diagnostics(logger.root_dir, session_id, target)
            except FileNotFoundError as exc:
                error = ("Не найдены журналы этого сеанса. Проверьте срок хранения и доступность папки сохранения."
                         if task_id is not None else compact_exception(exc, max_len=1000))
                self._problem("diagnostics_export_failed", level="warning", message=error)
            except Exception as exc:
                error = compact_exception(exc, max_len=1000)
                self._problem("diagnostics_export_failed", level="warning", message=error)
            self._safe_after(0, done, error)

        threading.Thread(target=worker, name="diagnostics-export", daemon=True).start()

    def _drain_ui_events(self):
        observer = getattr(self, "_diagnostic_observer", None)
        if observer:
            observer.closing = self._closing
            observer.pulse()
            self._publish_diagnostic_queue_snapshot()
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
            self.root.after(delay_ms, func, *args)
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
