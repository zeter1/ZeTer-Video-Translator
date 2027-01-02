"""Tasks tab and durable FIFO dispatcher for translation jobs."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from uuid import uuid4
import os
import time
import logging
import sqlite3
from tkinter import ttk
from videotranslator.ui import dialogs as messagebox

from videotranslator.recovery.batch import batch_recovery_pending_entries, load_batch_recovery_state
from videotranslator.recovery.tasks import (
    RUNNABLE_TASK_STATUSES,
    TERMINAL_TASK_STATUSES,
    WAITING_EDGE_TTS,
    PAUSED_EDGE_TTS,
    next_edge_retry_delay,
    apply_voice_switch,
    voice_switch_row,
    create_task_queue_state,
    create_translation_task,
    find_task,
    load_task_queue_state,
    next_runnable_task,
    recover_interrupted_tasks,
    save_task_queue_state,
)
from videotranslator.ui.notifications import show_topmost_notification
from videotranslator.ui.task_details import TaskDetailsWindow
from videotranslator.ui.exchange_visibility import remember_completion


def _remember_external_completion(tasks):
    try:
        remember_completion(tasks)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        logging.getLogger(__name__).exception("Could not retain external job history")


_STATUS_LABELS = {
    "queued": "В очереди",
    "WAITING_EXTERNAL_TRANSLATION": "Ожидает перевода",
    WAITING_EDGE_TTS: "Ожидание соединения",
    PAUSED_EDGE_TTS: "Приостановлено",
    "running": "Переводится",
    "interrupted": "Продолжение",
    "completed": "Готово",
    "failed": "Ошибка",
    "cancelled": "Отменено",
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class UITasksMixin:
    """One authoritative owner for persisted queue state and Tasks UI."""

    def _build_tasks_panel(self, parent):
        header = ttk.Frame(parent, padding=(10, 10, 10, 4))
        header.pack(fill="x")
        ttk.Label(
            header,
            text="Очередь переводов",
            font=("Arial", 12, "bold"),
        ).pack(side="left")
        self.lbl_tasks_summary = ttk.Label(header, text="Задач: 0", foreground="#666")
        self.lbl_tasks_summary.pack(side="right")

        info = ttk.Label(
            parent,
            text=(
                "Новые задачи можно добавлять во время перевода. Они сохраняются на диск, "
                "выполняются строго по порядку и продолжаются после перезапуска программы. "
                "Дважды щёлкните по задаче, чтобы открыть подробный монитор выполнения."
            ),
            foreground="#555",
            wraplength=900,
            justify="left",
        )
        info.pack(fill="x", padx=10, pady=(0, 8))

        table_frame = ttk.Frame(parent, padding=(10, 0, 10, 6))
        table_frame.pack(fill="both", expand=True)
        columns = ("status", "progress", "files", "current", "created")
        self.tasks_tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=15)
        self.tasks_tree.heading("status", text="Статус")
        self.tasks_tree.heading("progress", text="Прогресс")
        self.tasks_tree.heading("files", text="Файлов")
        self.tasks_tree.heading("current", text="Сейчас")
        self.tasks_tree.heading("created", text="Добавлено")
        self.tasks_tree.column("status", width=110, anchor="w")
        self.tasks_tree.column("progress", width=120, anchor="center")
        self.tasks_tree.column("files", width=70, anchor="center")
        self.tasks_tree.column("current", width=290, anchor="w")
        self.tasks_tree.column("created", width=145, anchor="center")
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tasks_tree.yview)
        self.tasks_tree.configure(yscrollcommand=scroll.set)
        self.tasks_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tasks_tree.bind("<Double-1>", self._on_tasks_tree_double_click)

        controls = ttk.Frame(parent, padding=(10, 4, 10, 10))
        controls.pack(fill="x")
        self.btn_tasks_resume = ttk.Button(controls, text="▶ Продолжить очередь", command=self._dispatch_next_task)
        self.btn_tasks_resume.pack(side="left", padx=(0, 5))
        self.btn_tasks_retry = ttk.Button(controls, text="↻ Повторить выбранную", command=self._retry_selected_task)
        self.btn_tasks_retry.pack(side="left", padx=5)
        self.btn_tasks_pause_edge = ttk.Button(controls, text="Приостановить ожидание", command=self._pause_edge_waiting_task)
        self.btn_tasks_pause_edge.pack(side="left", padx=5)
        self.btn_tasks_switch_voice = ttk.Button(controls, text="Сменить голос", command=self._choose_task_voice)
        self.btn_tasks_switch_voice.pack(side="left", padx=5)
        self.btn_tasks_remove = ttk.Button(controls, text="🗑 Удалить выбранную", command=self._remove_selected_task)
        self.btn_tasks_remove.pack(side="left", padx=5)
        self.btn_tasks_clear = ttk.Button(controls, text="Очистить завершённые", command=self._clear_finished_tasks)
        self.btn_tasks_clear.pack(side="right")

        self.lbl_tasks_status = ttk.Label(parent, text="Очередь готова", foreground="#555", padding=(10, 0, 10, 10))
        self.lbl_tasks_status.pack(fill="x")

    def _select_tasks_tab(self):
        try:
            self.notebook.select(self.tasks_tab)
        except Exception:
            pass

    def _load_task_queue(self):
        state = load_task_queue_state()
        changed = recover_interrupted_tasks(state)

        # One-time compatibility migration from the former single-batch recovery file.
        known_batch_ids = {
            str((task.get("batch_state") or {}).get("batch_id") or "")
            for task in state.get("tasks") or []
        }
        known_task_batch_ids = {
            str(value or "")
            for value in state.get("known_task_batch_ids") or []
            if str(value or "")
        }
        missing_known_ids = known_batch_ids - known_task_batch_ids
        if missing_known_ids:
            known_task_batch_ids.update(missing_known_ids)
            state["known_task_batch_ids"] = sorted(known_task_batch_ids)
            changed = True
        legacy = load_batch_recovery_state()
        if legacy and str(legacy.get("status") or "") != "completed" and batch_recovery_pending_entries(legacy):
            legacy_id = str(legacy.get("batch_id") or "")
            if legacy_id and legacy_id not in known_task_batch_ids:
                migrated = create_translation_task(legacy)
                migrated["status"] = "interrupted"
                migrated["runtime"]["status_text"] = "Восстановлено после предыдущей версии"
                state.setdefault("tasks", []).append(migrated)
                known_task_batch_ids.add(legacy_id)
                state["known_task_batch_ids"] = sorted(known_task_batch_ids)
                changed = True

        with self._task_queue_lock:
            self._task_queue_state = state
        if changed:
            self._persist_task_queue_safely()
        self._refresh_tasks_view()

    def _persist_task_queue_safely(self):
        try:
            with self._task_queue_lock:
                save_task_queue_state(self._task_queue_state)
                self._task_queue_dirty = False
            return True
        except (OSError, TypeError, ValueError) as exc:
            self._task_queue_dirty = True
            self._problem(
                "task_queue_save_failed",
                level="error",
                message="Не удалось атомарно сохранить очередь задач; изменение не считается надёжно зафиксированным.",
                exception={"type": type(exc).__name__, "message": str(exc)[:1000]},
            )
            return False

    def _show_queue_save_error(self, action: str):
        try:
            messagebox.showerror(
                "Очередь задач не сохранена",
                f"Не удалось сохранить очередь задач на диск во время операции «{action}».\n\n"
                "Изменение не будет запускаться/считаться применённым, чтобы не потерять задачу после перезапуска. "
                "Проверьте свободное место и права записи, затем повторите действие.",
            )
        except Exception:
            pass

    def _save_task_queue_state_from_worker(self, batch_state: dict):
        # Worker events carry their own operation identity. Never infer the owner
        # from the mutable global "current" task: a late worker must not overwrite
        # checkpoints of a newer task.
        task_id = str((batch_state or {}).get("batch_id") or "")
        if not task_id:
            return False
        try:
            with self._task_queue_lock:
                task = find_task(self._task_queue_state, task_id)
                if not task or not self._worker_generation_matches(task, batch_state):
                    return False
                incoming = deepcopy(batch_state)
                # The worker may persist its final "cancelled" state after the UI
                # requested shutdown. Keep the durable, task-owned intent instead.
                intent = task.get("stop_intent")
                if incoming.get("status") != "completed":
                    if intent == "cancel":
                        incoming["status"] = "cancellation_requested"
                    elif intent == "shutdown":
                        incoming["status"] = "interrupted"
                task["batch_state"] = incoming
                task["updated_at"] = _now_iso()
                save_task_queue_state(self._task_queue_state)
                self._task_queue_dirty = False
                return (str(getattr(self, "_active_task_id", "") or "") == task_id
                        and task.get("status") == "running")
        except (OSError, TypeError, ValueError) as exc:
            self._task_queue_dirty = True
            self._problem(
                "task_queue_checkpoint_failed",
                level="warning",
                message="Не удалось обновить сохранённую очередь из рабочего потока.",
                task_id=task_id,
                exception={"type": type(exc).__name__, "message": str(exc)[:1000]},
            )
            return False

    def _release_completed_checkpoints(self, task_id, index, receipt, callbacks):
        """Clean only an acknowledged, current completion with no other consumer."""
        with self._task_queue_lock:
            if (self._task_queue_dirty
                    or str(getattr(self, "_active_task_id", "") or "") != task_id):
                return False
            owner = find_task(self._task_queue_state, task_id)
            if not owner or owner.get("status") != "running":
                return False
            entries = (owner.get("batch_state") or {}).get("files") or []
            rows = [row for row in entries if isinstance(row, dict) and row.get("file_index") == index]
            if (len(rows) != 1 or rows[0].get("status") != "succeeded"
                    or rows[0].get("completion_receipt") != receipt):
                return False
            identity = receipt["source_identity"]
            source = receipt["input"]["path"]
            for task in self._task_queue_state.get("tasks") or []:
                for row in (task.get("batch_state") or {}).get("files") or []:
                    if not isinstance(row, dict):
                        return False
                    if row.get("status") == "succeeded":
                        continue
                    path = (row.get("input") or {}).get("path")
                    if not isinstance(path, str) or not path:
                        return False
                    if os.path.normcase(os.path.realpath(path)) in (
                            identity[0], os.path.normcase(os.path.realpath(source))):
                        return False
                    try:
                        info = os.stat(path)
                    except OSError:
                        continue
                    if [info.st_dev, info.st_ino] == identity[3:]:
                        return False
            for cleanup in callbacks:
                cleanup()
            return True

    def _task_queue_has_work(self) -> bool:
        with self._task_queue_lock:
            return any(
                str(task.get("status") or "queued") in RUNNABLE_TASK_STATUSES | {"running"}
                for task in self._task_queue_state.get("tasks") or []
            )

    @staticmethod
    def _worker_generation_matches(task, batch_state):
        """Keep same-ID retries separate while allowing old no-token fixtures."""
        return (task.get("batch_state") or {}).get("run_id") == (batch_state or {}).get("run_id")

    def _request_active_task_stop(self, intent: str) -> bool:
        """Commit a stop intent before signalling the worker.

        The task-level flag is not owned by worker checkpoint snapshots. A
        close cannot convert an already recorded explicit Cancel into resume.
        A failed durable write leaves the task running and sends no new signal.
        """
        if intent not in {"cancel", "shutdown"}:
            raise ValueError("Invalid stop intent")
        task_id = str(getattr(self, "_active_task_id", "") or "")
        if not task_id:
            return False
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            if not task or task.get("status") != "running":
                return False
            previous = dict(task)
            previous_dirty = bool(getattr(self, "_task_queue_dirty", False))
            old_batch = task.get("batch_state") or {}
            if (task.get("stop_intent") == "cancel" or
                    old_batch.get("status") == "cancellation_requested"):
                intent = "cancel"
            batch = deepcopy(old_batch)
            batch["status"] = "cancellation_requested" if intent == "cancel" else "interrupted"
            task["batch_state"] = batch
            task["stop_intent"] = intent
            task["updated_at"] = _now_iso()
            runtime = dict(task.get("runtime") or {})
            runtime["status_text"] = ("Остановка..." if intent == "cancel"
                                      else "Закрытие с сохранением продолжения...")
            task["runtime"] = runtime
            if not self._persist_task_queue_safely():
                task.clear()
                task.update(previous)
                self._task_queue_dirty = previous_dirty
                self._problem("task_stop_intent_not_persisted", level="warning",
                              message="Остановка не начата: отметка не сохранена в очереди.",
                              task_id=task_id, stop_intent=intent)
                return False
        return True

    def _request_active_task_cancel(self) -> bool:
        persisted = self._request_active_task_stop("cancel")
        if persisted:
            self._refresh_tasks_view(select_task_id=self._active_task_id)
        return persisted

    def _request_active_task_shutdown(self) -> bool:
        return self._request_active_task_stop("shutdown")

    def _enqueue_batch_task(self, batch_state: dict):
        task = create_translation_task(batch_state)
        with self._task_queue_lock:
            previous_state = deepcopy(self._task_queue_state)
            previous_dirty = bool(getattr(self, "_task_queue_dirty", False))
            self._task_queue_state.setdefault("tasks", []).append(task)
            known_ids = self._task_queue_state.setdefault("known_task_batch_ids", [])
            if task["task_id"] not in known_ids:
                known_ids.append(task["task_id"])
            persisted = self._persist_task_queue_safely()
            if not persisted:
                self._task_queue_state = previous_state
                self._task_queue_dirty = previous_dirty
        if not persisted:
            self._problem(
                "translation_task_enqueue_rolled_back",
                level="error",
                message="Постановка задачи отменена, потому что очередь не удалось сохранить на диск.",
                task_id=task["task_id"],
            )
            self._refresh_tasks_view()
            self._select_tasks_tab()
            self._set_progress(0, "Задача не добавлена: очередь не сохранена")
            self._show_queue_save_error("добавление задачи")
            return None
        self._problem(
            "translation_task_queued",
            message="Пользователь добавил перевод в постоянную очередь задач.",
            task_id=task["task_id"],
            files_count=len((task.get("batch_state") or {}).get("files") or []),
            output_dir=str((task.get("batch_state") or {}).get("output_dir") or ""),
        )
        self._refresh_tasks_view(select_task_id=task["task_id"])
        self._select_tasks_tab()
        self._set_progress(0, "Задача добавлена в очередь")
        self._schedule_task_dispatch(10)
        return task

    def _schedule_task_dispatch(self, delay_ms: int = 100):
        if self._closing:
            return
        callback_id = getattr(self, "_task_dispatch_after_id", None)
        if callback_id:
            try:
                self.root.after_cancel(callback_id)
            except Exception:
                pass
        try:
            self._task_dispatch_after_id = self.root.after(max(0, int(delay_ms)), self._dispatch_next_task)
        except Exception:
            self._task_dispatch_after_id = None

    def _dispatch_next_task(self):
        self._task_dispatch_after_id = None
        if self._closing:
            return
        if bool(getattr(self, "_model_action_running", False)):
            self._schedule_task_dispatch(500)
            return
        thread = getattr(self, "_worker_thread", None)
        if thread is not None and thread.is_alive():
            self._schedule_task_dispatch(100)
            return
        if thread is not None:
            self._worker_thread = None
        if bool(getattr(self, "_processing", False)):
            return

        # Never transfer ownership to the next task while the previous queue
        # mutation is still only in memory. A later "running" commit would often
        # include that state too, but a crash in between could resurrect the old
        # task or lose its terminal status. Flush dirty state first.
        if bool(getattr(self, "_task_queue_dirty", False)):
            if not self._persist_task_queue_safely():
                try:
                    self.lbl_tasks_status.config(
                        text="Очередь приостановлена: последнее состояние не удалось сохранить"
                    )
                except Exception:
                    pass
                return

        # No worker owns a video and durable queue state has been flushed.
        if getattr(self, "_requested_model_installs", None) and self._start_requested_install():
            return
        with self._task_queue_lock:
            task = next_runnable_task(self._task_queue_state)
            if not task:
                if self._task_queue_dirty and not self._persist_task_queue_safely():
                    try:
                        self.lbl_tasks_status.config(text="Очередь завершена, но последнее состояние не сохранено")
                    except Exception:
                        pass
                    return
                self._active_task_id = None
                self._refresh_tasks_view()
                delay = next_edge_retry_delay(self._task_queue_state)
                if delay is not None:
                    self._schedule_task_dispatch(max(100, min(1000, int(delay * 1000))))
                try:
                    self.lbl_tasks_status.config(text="Ожидание восстановления Edge TTS" if delay is not None else "Очередь выполнена")
                except Exception:
                    pass
                return
            previous_state = deepcopy(self._task_queue_state)
            previous_dirty = bool(getattr(self, "_task_queue_dirty", False))
            edge_resume = task["status"] == WAITING_EDGE_TTS
            task["status"] = "running"
            task["started_at"] = task.get("started_at") or _now_iso()
            task["updated_at"] = _now_iso()
            runtime = task.setdefault("runtime", {})
            runtime.update({"progress": 0, "status_text": "Запуск..."})
            batch_state = task.get("batch_state") or {}
            if edge_resume:
                batch_state["edge_auto_resume"] = True
            task.pop("stop_intent", None)
            batch_state["run_id"] = uuid4().hex
            batch_state["status"] = "running"
            task_id = str(task.get("task_id") or "")
            persisted = self._persist_task_queue_safely()
            if not persisted:
                self._task_queue_state = previous_state
                self._task_queue_dirty = previous_dirty
        if not persisted:
            self._active_task_id = None
            self._resume_batch_state = None
            self._refresh_tasks_view(select_task_id=task_id)
            try:
                self.lbl_tasks_status.config(text="Запуск остановлен: очередь не удалось сохранить")
            except Exception:
                pass
            self._show_queue_save_error("запуск следующей задачи")
            return

        self._active_task_id = task_id
        self._resume_batch_state = batch_state
        self._refresh_tasks_view(select_task_id=self._active_task_id)
        self._select_tasks_tab()
        self._set_busy(True)
        self.lbl_tasks_status.config(text="Выполняется задача из начала очереди")
        if not self._launch_queued_task(task):
            # _launch_queued_task records the failure and restores the UI.
            self._schedule_task_dispatch(150)

    def _active_worker_generation_matches(self, task_id, run_id):
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            return bool(task_id and task_id == str(getattr(self, "_active_task_id", "") or "")
                        and task and task.get("status") == "running"
                        and (task.get("batch_state") or {}).get("run_id") == run_id)

    def _task_worker_file_started(self, task_id: str, file_index: int, files_total: int, file_path: str, run_id=None):
        task_id = str(task_id or "")
        if not task_id:
            return
        if task_id != str(getattr(self, "_active_task_id", "") or ""):
            return
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            if not task or str(task.get("status") or "") != "running":
                return
            if run_id is not None and (task.get("batch_state") or {}).get("run_id") != run_id:
                return
            runtime = task.setdefault("runtime", {})
            runtime.update({
                "file_index": int(file_index or 0),
                "files_total": int(files_total or 0),
                "current_file": os.path.basename(file_path or ""),
                "progress": 0,
                "status_text": "Переводится",
            })
        self._refresh_tasks_view(select_task_id=task_id)

    def _update_active_task_progress(self, value: int, status: str = "", task_id: str = "", run_id=None):
        task_id = str(task_id or getattr(self, "_active_task_id", "") or "")
        if not task_id:
            return
        if task_id != str(getattr(self, "_active_task_id", "") or ""):
            return
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            if not task or str(task.get("status") or "") != "running":
                return
            if run_id is not None and (task.get("batch_state") or {}).get("run_id") != run_id:
                return
            runtime = task.setdefault("runtime", {})
            runtime["progress"] = max(0, min(100, int(value or 0)))
            if status:
                runtime["status_text"] = str(status)
        self._refresh_tasks_view(select_task_id=task_id)

    def _on_task_batch_finished(self, task_id: str, batch_state: dict, successful: int, total: int, cancelled: bool):
        task_id = str(task_id or "")
        is_current = task_id == str(getattr(self, "_active_task_id", "") or "")
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            if not task or not self._worker_generation_matches(task, batch_state):
                return
            intent = task.get("stop_intent")
            task["batch_state"] = deepcopy(batch_state)
            request = task.pop("voice_switch_request", None)
            switched = bool(request and intent != "cancel" and
                            successful != total and (not cancelled or intent == "shutdown") and
                            apply_voice_switch(task, request))
            if switched:
                pass  # The exact file is queued with its new voice.
            elif successful == total:
                task["status"] = "completed"
                task["finished_at"] = _now_iso()
            elif intent == "cancel":
                task["status"] = "cancelled"
                task["finished_at"] = _now_iso()
            elif batch_state.get("status") == "WAITING_EXTERNAL_TRANSLATION" and not cancelled:
                task["status"] = batch_state["status"]
                task["finished_at"] = ""
            elif batch_state.get("status") == WAITING_EDGE_TTS and not cancelled:
                task["status"] = WAITING_EDGE_TTS
                task["finished_at"] = ""
            elif intent == "shutdown" or self._closing:
                task["status"] = "interrupted"
                task["finished_at"] = ""
            elif cancelled:
                task["status"] = "cancelled"
                task["finished_at"] = _now_iso()
            else:
                task["status"] = "failed"
                task["finished_at"] = _now_iso()
            if task["status"] in {"cancelled", "interrupted"}:
                task["batch_state"]["status"] = task["status"]
            task["updated_at"] = _now_iso()
            runtime = task.setdefault("runtime", {})
            runtime["progress"] = 100 if successful == total else runtime.get("progress", 0)
            runtime["status_text"] = ("Смена голоса: продолжение локальной озвучкой" if switched
                                      else _STATUS_LABELS.get(task["status"], task["status"]))
        persisted = self._persist_task_queue_safely()
        if persisted:
            _remember_external_completion([{"batch_state": batch_state}])
        if is_current:
            self._active_task_id = None
            self._resume_batch_state = None
            self._set_busy(False)
        else:
            self._problem(
                "stale_task_completion_callback",
                level="warning",
                message="Поздний callback завершённой задачи не получил право менять состояние новой активной задачи.",
                task_id=task_id,
                active_task_id=str(getattr(self, "_active_task_id", "") or ""),
            )
        active_after = str(getattr(self, "_active_task_id", "") or "")
        self._refresh_tasks_view(select_task_id=task_id if is_current or not active_after else active_after)

        if not self._closing:
            output_dir = str(batch_state.get("output_dir") or "")
            if successful == total:
                title = "Перевод завершён"
                text = f"Задача успешно завершена: {successful}/{total}.\nРезультаты: {output_dir}"
                if is_current:
                    self.lbl_tasks_status.config(text="Задача завершена — проверяю следующую в очереди")
                show_topmost_notification(self.root, title, text, output_dir=output_dir)
            elif switched:
                if is_current:
                    self.lbl_tasks_status.config(text="Голос изменён. Продолжаю локальную озвучку.")
            elif batch_state.get("status") == "WAITING_EXTERNAL_TRANSLATION" and not cancelled:
                if is_current:
                    self.lbl_tasks_status.config(text="Распознавание завершено. Откройте «Перевод с ИИ».")
                    from .qwen import show
                    jobs = [e["external_job"] for e in batch_state["files"]
                            if e.get("status") == task["status"] and e.get("external_job")]
                    if jobs:
                        self._safe_after(0, show, self, jobs)
            elif task["status"] == WAITING_EDGE_TTS:
                if is_current:
                    self.lbl_tasks_status.config(text="Ожидание соединения Edge TTS. Другие задачи продолжатся.")
            elif cancelled:
                if is_current:
                    self.lbl_tasks_status.config(text="Текущая задача отменена")
            else:
                if is_current:
                    self.lbl_tasks_status.config(text=f"Задача завершена с ошибками: {successful}/{total}")
                show_topmost_notification(
                    self.root,
                    "Перевод завершён с ошибками",
                    f"Успешно обработано: {successful}/{total}.\nНезавершённую задачу можно повторить на вкладке «Задачи».",
                    output_dir=output_dir if successful else "",
                )
            if is_current:
                self._schedule_task_dispatch(150)
            elif not persisted:
                self._task_queue_dirty = True

    def _on_task_worker_crashed(self, task_id: str, batch_state: dict, error_text: str):
        task_id = str(task_id or "")
        is_current = task_id == str(getattr(self, "_active_task_id", "") or "")
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            if not task or not self._worker_generation_matches(task, batch_state):
                return
            intent = task.get("stop_intent")
            task["batch_state"] = deepcopy(batch_state)
            task["status"] = ("cancelled" if intent == "cancel" else
                              "interrupted" if intent == "shutdown" or self._closing else "failed")
            # A crashed worker must never leave a stale switch request on a
            # cancelled task. An interrupted worker can resume the saved choice.
            request = task.pop("voice_switch_request", None)
            if request and task["status"] == "interrupted":
                apply_voice_switch(task, request)
            if task["status"] in {"cancelled", "interrupted"}:
                task["batch_state"]["status"] = task["status"]
            task["updated_at"] = _now_iso()
            task["finished_at"] = "" if task["status"] in {"interrupted", "queued"} else _now_iso()
            task.setdefault("runtime", {})["status_text"] = _STATUS_LABELS[task["status"]]
        self._persist_task_queue_safely()
        if is_current:
            self._active_task_id = None
            self._resume_batch_state = None
            self._set_busy(False)
        else:
            self._problem(
                "stale_task_crash_callback",
                level="warning",
                message="Поздний callback ошибки старой задачи не меняет состояние новой активной задачи.",
                task_id=task_id,
                active_task_id=str(getattr(self, "_active_task_id", "") or ""),
            )
        active_after = str(getattr(self, "_active_task_id", "") or "")
        self._refresh_tasks_view(select_task_id=task_id if is_current or not active_after else active_after)
        if not self._closing:
            show_topmost_notification(self.root, "Ошибка перевода", error_text)
            if is_current:
                self._schedule_task_dispatch(150)

    def _task_start_failed(self, batch_state: dict):
        task_id = str((batch_state or {}).get("batch_id") or getattr(self, "_active_task_id", "") or "")
        if not task_id:
            return
        is_current = task_id == str(getattr(self, "_active_task_id", "") or "")
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            if not task or not self._worker_generation_matches(task, batch_state):
                return
            task["batch_state"] = deepcopy(batch_state)
            task["status"] = "failed"
            task["finished_at"] = _now_iso()
            task["updated_at"] = _now_iso()
            task.setdefault("runtime", {})["status_text"] = "Не удалось запустить worker"
        self._persist_task_queue_safely()
        if is_current:
            self._active_task_id = None
            self._resume_batch_state = None
        self._refresh_tasks_view(select_task_id=task_id)

    def _selected_task_id(self) -> str:
        try:
            selection = self.tasks_tree.selection()
            return str(selection[0]) if selection else ""
        except Exception:
            return ""

    def _task_snapshot(self, task_id: str) -> dict:
        """Return an isolated display snapshot so detail windows never own queue state."""
        task_id = str(task_id or "")
        if not task_id:
            return {}
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            return deepcopy(task) if task else {}

    def _on_tasks_tree_double_click(self, event=None):
        try:
            task_id = str(self.tasks_tree.identify_row(getattr(event, "y", 0)) or "")
        except Exception:
            task_id = ""
        if not task_id:
            task_id = self._selected_task_id()
        if not task_id:
            return
        try:
            self.tasks_tree.selection_set(task_id)
            self.tasks_tree.see(task_id)
        except Exception:
            pass
        self._open_task_details(task_id)

    def _open_task_details(self, task_id: str):
        task_id = str(task_id or "")
        if not task_id or not self._task_snapshot(task_id):
            return
        windows = getattr(self, "_task_detail_windows", None)
        if not isinstance(windows, dict):
            windows = {}
            self._task_detail_windows = windows
        existing = windows.get(task_id)
        if existing and existing.exists():
            existing.focus()
            return
        window = TaskDetailsWindow(
            self.root,
            task_id,
            self._task_snapshot,
            on_close=self._forget_task_details_window,
        )
        windows[task_id] = window
        window.focus()

    def _forget_task_details_window(self, task_id: str):
        windows = getattr(self, "_task_detail_windows", None)
        if isinstance(windows, dict):
            windows.pop(str(task_id or ""), None)

    def _retry_selected_task(self, task_id=None, *, caption_change=None):
        task_id = task_id or self._selected_task_id()
        if not task_id:
            return
        replacements = {}
        snapshot = self._task_snapshot(task_id)
        if snapshot.get("status") == "failed" and not caption_change:
            from tkinter import filedialog
            previous_batch = snapshot.get("batch_state") or {}
            for index, row in enumerate(previous_batch.get("files", [])):
                if row.get("status") != "missing":
                    continue
                old = row["input"].get("path", "")
                if not old or os.path.isfile(old):
                    continue
                if not row.get("source_proof") or previous_batch.get("external"):
                    messagebox.showwarning("Исходник не найден",
                        "Восстановите файл по прежнему пути или добавьте видео как новую задачу. "
                        "Без подтверждённой контрольной суммы или для задания внешнего ИИ "
                        "замена пути недоступна.")
                    return False
                candidate = filedialog.askopenfilename(parent=self.root,
                    title=f"Укажите исходник {os.path.basename(old)} для проверки SHA-256")
                if not candidate:
                    return False
                replacements[index] = candidate
        already_completed = False
        persisted = False
        with self._task_queue_lock:
            previous_state = deepcopy(self._task_queue_state)
            previous_dirty = bool(getattr(self, "_task_queue_dirty", False))
            task = find_task(self._task_queue_state, task_id)
            if not task or str(task.get("status") or "") == "running":
                return
            if replacements and (task != snapshot or self._closing):
                return False
            if str(task.get("status") or "") == "completed":
                already_completed = True
            else:
                preserve_edge_grant = task.get("status") == WAITING_EDGE_TTS and not caption_change
                task["status"] = "queued"
                task["finished_at"] = ""
                task["updated_at"] = _now_iso()
                batch = task.get("batch_state") or {}
                for index, candidate in replacements.items():
                    batch["files"][index]["requested_source"] = candidate
                if caption_change:
                    jid, style = caption_change
                    items = [e for e in batch["files"] if e.get("external_job")==jid and e.get("status")!="succeeded"]
                    if not items:
                        self._task_queue_state = previous_state
                        return False
                    for item in items:
                        item["subtitle_override"] = style
                batch["status"] = "queued"
                batch.pop("edge_auto_resume", None)
                for entry in batch.get("files") or []:
                    if entry.get("status") == WAITING_EDGE_TTS:
                        entry["status"] = "pending"
                    if preserve_edge_grant and isinstance(entry.get("edge_retry"), dict):
                        entry["edge_retry"]["retry_at"] = 0
                        entry["edge_retry"]["retry_round"] = 0
                    else:
                        entry.pop("edge_retry", None)
                batch.pop("run_id", None)
                task.pop("stop_intent", None)
                runtime = task.setdefault("runtime", {})
                runtime.update({
                    "current_file": "",
                    "file_index": 0,
                    "files_total": len(batch.get("files") or []),
                    "progress": 0,
                    "status_text": "Повторно поставлено в очередь",
                })
                persisted = self._persist_task_queue_safely()
                if not persisted:
                    self._task_queue_state = previous_state
                    self._task_queue_dirty = previous_dirty
        if already_completed:
            messagebox.showinfo("Задача завершена", "Готовая задача уже успешно выполнена.")
            return
        if not persisted:
            self._refresh_tasks_view(select_task_id=task_id)
            self._show_queue_save_error("повтор задачи")
            return
        self._refresh_tasks_view(select_task_id=task_id)
        self._schedule_task_dispatch(10)
        return True

    def _local_switch_choices(self):
        from videotranslator.models.catalog import voice_model, voice_choices
        choices = {}
        for voice_id, _ in self.runtime_model_manager.installed_local_voices(language="ru"):
            item = voice_model(voice_id)
            if not item:
                continue
            if item.get("engine") == "piper" and not self.runtime_model_manager.status("piper-engine").get("installed"):
                continue
            label = voice_choices(item).get(voice_id, voice_id)
            if item.get("engine") == "silero":
                label += " (только некоммерческое использование)"
            choices[voice_id] = label
        return choices

    def _choose_task_voice(self):
        from tkinter import simpledialog
        task_id = self._selected_task_id()
        task = self._task_snapshot(task_id)
        rows = [r for r in (task.get("batch_state") or {}).get("files", [])
                if voice_switch_row(task, r.get("file_index")) is not None]
        if task.get("status") == "running":
            translator = getattr(self, "_active_translator", None)
            rows = [r for r in rows if r.get("file_index") == getattr(translator, "_queue_file_index", None)]
        if not rows:
            messagebox.showinfo("Смена голоса", "Выберите незавершённое видео с голосом Edge TTS.", parent=self.root)
            return
        if len(rows) > 1:
            listing = "\n".join(f"{r['file_index']}: {os.path.basename((r.get('input') or {}).get('path',''))}" for r in rows)
            index = simpledialog.askinteger("Видео", listing + "\nНомер видео:", parent=self.root)
            if index not in [r["file_index"] for r in rows]:
                return
        else:
            index = rows[0]["file_index"]
        choices = list(self._local_switch_choices().items())
        if not choices:
            messagebox.showinfo("Смена голоса", "Установите локальный голос в разделе «Модели».", parent=self.root)
            return
        listing = "\n".join(f"{i}: {label}" for i, (_, label) in enumerate(choices, 1))
        number = simpledialog.askinteger("Локальный голос", listing + "\nНомер голоса:",
                                         minvalue=1, maxvalue=len(choices), parent=self.root)
        if number is None:
            return
        mode = simpledialog.askinteger("Режим продолжения",
            "1 — сохранить пригодные реплики Edge из кэша\n2 — озвучить все реплики новым голосом",
            minvalue=1, maxvalue=2, parent=self.root)
        if mode is not None:
            self._switch_task_voice(task_id, index, choices[number-1][0], "remaining" if mode == 1 else "all",
                                    expected_status=task.get("status"))

    def _switch_task_voice(self, task_id, file_index, voice, mode, *, expected_status=None):
        if type(file_index) is not int or mode not in {"remaining", "all"} or not isinstance(voice, str):
            return False
        if voice not in self._local_switch_choices():
            messagebox.showwarning("Смена голоса", "Выбранный локальный голос не установлен или недоступен.", parent=self.root)
            return False
        request = {"file_index": file_index, "voice": voice, "mode": mode}
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            if (not task or self._closing or task.get("stop_intent") == "cancel"
                    or (expected_status is not None and task.get("status") != expected_status)
                    or voice_switch_row(task, file_index) is None):
                return False
            previous = deepcopy(task)
            previous_dirty = bool(getattr(self, "_task_queue_dirty", False))

            def persist():
                if self._persist_task_queue_safely():
                    return True
                task.clear()
                task.update(previous)
                self._task_queue_dirty = previous_dirty
                return False

            if task.get("status") == "running":
                translator = getattr(self, "_active_translator", None)
                if (translator is None or getattr(translator, "_queue_task_id", None) != task_id
                        or getattr(translator, "_queue_file_index", None) != file_index
                        or getattr(translator, "current_stage", None) != "tts_and_timeline"
                        or getattr(translator, "_voice_mode", None) != "edge"):
                    return False
                budget = translator.__dict__.get("_selected_edge_recovery_budget")
                if budget is None:
                    return False
                def commit():
                    task["voice_switch_request"] = request
                    task.setdefault("runtime", {})["status_text"] = "Смена голоса: завершаю текущие запросы"
                    return persist()
                if not budget.request_voice_switch(commit):
                    return False
            else:
                if task.get("status") not in {WAITING_EDGE_TTS, PAUSED_EDGE_TTS, "failed", "interrupted", "queued"}:
                    return False
                if not apply_voice_switch(task, request) or not persist():
                    return False
        self._problem("task_voice_switch_requested", task_id=task_id, file_index=file_index,
                      new_voice=voice, mode=mode)
        self._refresh_tasks_view(select_task_id=task_id)
        self._schedule_task_dispatch(100)
        return True

    def _pause_edge_waiting_task(self, task_id=None):
        task_id = task_id or self._selected_task_id()
        with self._task_queue_lock:
            task = find_task(self._task_queue_state, task_id)
            if not task or task.get("status") != WAITING_EDGE_TTS:
                return False
            previous = deepcopy(task)
            previous_dirty = bool(getattr(self, "_task_queue_dirty", False))
            task["status"] = PAUSED_EDGE_TTS
            task["updated_at"] = _now_iso()
            task["batch_state"]["status"] = PAUSED_EDGE_TTS
            task.setdefault("runtime", {})["status_text"] = "Приостановлено пользователем; готовые реплики сохранены"
            for entry in task["batch_state"].get("files") or []:
                if isinstance(entry.get("edge_retry"), dict):
                    entry["edge_retry"].pop("consent_scope", None)
            if not self._persist_task_queue_safely():
                task.clear()
                task.update(previous)
                self._task_queue_dirty = previous_dirty
                self._show_queue_save_error("приостановка ожидания")
                return False
        self._refresh_tasks_view(select_task_id=task_id)
        self._schedule_task_dispatch(100)
        return True

    def _remove_selected_task(self):
        task_id = self._selected_task_id()
        if not task_id:
            return
        running = False
        persisted = False
        with self._task_queue_lock:
            previous_state = deepcopy(self._task_queue_state)
            previous_dirty = bool(getattr(self, "_task_queue_dirty", False))
            task = find_task(self._task_queue_state, task_id)
            if not task:
                return
            if str(task.get("status") or "") == "running":
                running = True
            else:
                self._task_queue_state["tasks"] = [
                    item for item in self._task_queue_state.get("tasks") or []
                    if str(item.get("task_id") or "") != task_id
                ]
                persisted = self._persist_task_queue_safely()
                if not persisted:
                    self._task_queue_state = previous_state
                    self._task_queue_dirty = previous_dirty
        if running:
            messagebox.showwarning("Задача выполняется", "Сначала отмените текущую задачу.")
            return
        if not persisted:
            self._refresh_tasks_view(select_task_id=task_id)
            self._show_queue_save_error("удаление задачи")
            return
        _remember_external_completion([task])
        self._refresh_tasks_view()

    def _clear_finished_tasks(self, only_completed=False):
        statuses = {"completed"} if only_completed else TERMINAL_TASK_STATUSES
        with self._task_queue_lock:
            previous_state = deepcopy(self._task_queue_state)
            previous_dirty = bool(getattr(self, "_task_queue_dirty", False))
            self._task_queue_state["tasks"] = [
                task for task in self._task_queue_state.get("tasks") or []
                if str(task.get("status") or "") not in statuses
            ]
            persisted = self._persist_task_queue_safely()
            if not persisted:
                self._task_queue_state = previous_state
                self._task_queue_dirty = previous_dirty
        if not persisted:
            self._refresh_tasks_view()
            self._show_queue_save_error("очистка завершённых задач")
            return
        _remember_external_completion([t for t in previous_state.get("tasks", [])
                                       if str(t.get("status") or "") in statuses])
        self._refresh_tasks_view()

    def _refresh_tasks_view(self, select_task_id: str = ""):
        desktop = getattr(self, "desktop", None)
        if desktop and not desktop.closed:
            desktop.queue_dirty = True
        if not hasattr(self, "tasks_tree"):
            return
        with self._task_queue_lock:
            tasks = deepcopy(self._task_queue_state.get("tasks") or [])
        try:
            existing = set(self.tasks_tree.get_children())
            wanted = {str(task.get("task_id") or "") for task in tasks}
            for item_id in existing - wanted:
                self.tasks_tree.delete(item_id)

            for task in tasks:
                task_id = str(task.get("task_id") or "")
                batch = task.get("batch_state") or {}
                entries = batch.get("files") or []
                total = len(entries)
                succeeded = sum(str(entry.get("status") or "") == "succeeded" for entry in entries)
                runtime = task.get("runtime") or {}
                status = str(task.get("status") or "queued")
                if status in {"running", WAITING_EDGE_TTS, PAUSED_EDGE_TTS}:
                    progress = f"{succeeded}/{total} • {int(runtime.get('progress') or 0)}%"
                else:
                    progress = f"{succeeded}/{total}"
                current = str(runtime.get("current_file") or "")
                if not current and status == "queued":
                    current = "Ожидает запуска"
                elif not current and status == "interrupted":
                    current = "Будет продолжена"
                elif not current and status == "completed":
                    current = "Завершена"
                created = str(task.get("created_at") or "").replace("T", " ")[:16]
                values = (_STATUS_LABELS.get(status, status), progress, total, current, created)
                if task_id in existing:
                    self.tasks_tree.item(task_id, values=values)
                else:
                    self.tasks_tree.insert("", "end", iid=task_id, values=values)

            queued = sum(str(task.get("status") or "") in RUNNABLE_TASK_STATUSES for task in tasks)
            running = sum(str(task.get("status") or "") == "running" for task in tasks)
            self.lbl_tasks_summary.config(text=f"Задач: {len(tasks)} • в очереди: {queued} • активных: {running}")
            if select_task_id and select_task_id in wanted:
                self.tasks_tree.selection_set(select_task_id)
                self.tasks_tree.see(select_task_id)
        except Exception:
            pass
