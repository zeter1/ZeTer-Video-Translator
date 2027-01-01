"""Shared native, read-only storage information window for both interfaces."""
from __future__ import annotations

import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from videotranslator.core.paths import (get_program_dir, known_runtime_roots,
    legacy_whisper_cache_dir, legacy_tinyasr_dir)
from videotranslator.core.storage_inspection import (
    storage_locations, measure_location, folder_for_location)


def _size_text(value):
    if value is None:
        return "—"
    for unit in ("Б", "КиБ", "МиБ", "ГиБ"):
        if value < 1024 or unit == "ГиБ":
            return f"{value:.0f} {unit}" if unit == "Б" else f"{value:.1f} {unit}"
        value /= 1024


def show(app):
    existing = getattr(app, "_storage_window", None)
    if existing is not None and existing.winfo_exists():
        existing.lift()
        return
    window = app._storage_window = tk.Toplevel(app.root)
    window.title("Хранение данных")
    window.geometry("1000x570")
    window.minsize(680, 410)
    window.transient(app.root)
    frame = ttk.Frame(window, padding=12)
    frame.pack(fill="both", expand=True)
    configured = bool(str(os.environ.get("VIDEO_TRANSLATOR_RUNTIME_DIR") or "").strip())
    reason = ("Задан VIDEO_TRANSLATOR_RUNTIME_DIR; отдельные исторические владельцы сохраняют свои пути."
              if configured else "Остальные категории используют прежние правила; причины их fallback не сохранялись.")
    ttk.Label(frame, text="Текущий режим: прежнее раздельное хранение. Единый корень ещё не активирован.",
              wraplength=900).pack(fill="x")
    queue_reason = {
        "existing_legacy_queue": "Очередь закреплена в найденной существующей папке.",
        "explicit_override": "Очередь закреплена в явно заданной папке.",
        "portable_queue": "Новая очередь закреплена рядом с программой.",
        "fallback_queue": "Очередь закреплена в резервной папке: папка рядом с программой недоступна для записи.",
    }.get(getattr(app, "_storage_queue_selection_reason", None))
    if queue_reason:
        reason += " " + queue_reason
    ttk.Label(frame, text=reason, wraplength=900).pack(fill="x", pady=(3, 8))
    ttk.Label(frame, text="Фактические пути и известные места показаны отдельно. Размеры могут пересекаться. "
              "Предпросмотр не проверяет пригодность для переноса и ничего не копирует.",
              wraplength=900).pack(fill="x", pady=(0, 8))
    toolbar = ttk.Frame(frame)
    toolbar.pack(fill="x", pady=(0, 6))
    holder = ttk.Frame(frame)
    holder.pack(fill="both", expand=True)
    columns = ("category", "role", "path", "size", "state")
    tree = ttk.Treeview(holder, columns=columns, show="headings", selectmode="browse")
    for key, label, width in zip(columns, ("Категория", "Назначение", "Путь", "Размер", "Состояние"),
                                 (150, 195, 465, 90, 150)):
        tree.heading(key, text=label)
        tree.column(key, width=width, minwidth=70, stretch=key == "path")
    vertical = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
    horizontal = ttk.Scrollbar(holder, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    tree.grid(row=0, column=0, sticky="nsew")
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    holder.rowconfigure(0, weight=1)
    holder.columnconfigure(0, weight=1)
    status = tk.StringVar(window, value="Подготовка…")
    ttk.Label(frame, textvariable=status, wraplength=900).pack(fill="x", pady=(8, 0))
    labels = {"present": "Найдено", "missing": "Не найдено", "partial": "Неполная оценка",
              "blocked": "Путь недоступен / небезопасен", "cancelled": "Отменено"}
    rows, results = {}, queue.SimpleQueue()
    stop = threading.Event()
    after_id = None
    selected_old_dir = None
    counts = {}

    def close(event=None):
        nonlocal after_id
        stop.set()
        if after_id is not None:
            try:
                window.after_cancel(after_id)
            except tk.TclError:
                pass
            after_id = None
        if event is None and window.winfo_exists():
            window.destroy()

    def on_destroy(event):
        if event.widget is window:
            close(event)

    def open_selected():
        ids = tree.selection()
        if not ids or ids[0] not in rows:
            return
        try:
            os.startfile(str(folder_for_location(rows[ids[0]])))
        except (OSError, RuntimeError, ValueError, AttributeError):
            messagebox.showwarning("Хранение данных",
                                   "Папка не найдена или её нельзя безопасно открыть.", parent=window)

    def done(failure):
        refresh.configure(state="normal")
        choose.configure(state="normal")
        status.set("Не удалось завершить просмотр. Данные не изменены." if failure else
                   f"Просмотр завершён: {sum(counts.values())} мест. "
                   "Миграция не выполнялась; исходные данные сохранены.")
        # No absolute paths, filenames, user text or secrets in this event.
        report = getattr(app, "_problem", None)
        if callable(report):
            try:
                report("storage_inspection", storage_mode="legacy_per_category",
                       scanned=sum(counts.values()), missing=counts.get("missing", 0),
                       blocked=counts.get("blocked", 0), partial=counts.get("partial", 0),
                       preview=selected_old_dir is not None, failed=failure)
            except Exception:
                pass

    def poll():
        nonlocal after_id
        after_id = None
        if stop.is_set():
            return
        while True:
            try:
                kind, value = results.get_nowait()
            except queue.Empty:
                break
            if kind == "row":
                loc, measured = value
                counts[measured.state] = counts.get(measured.state, 0) + 1
                row_id = tree.insert("", "end", values=(loc.label, loc.role, str(loc.path),
                    _size_text(measured.size), labels.get(measured.state, measured.state)))
                rows[row_id] = loc
                status.set(f"Просмотр: {sum(counts.values())} мест…")
            elif kind == "done":
                done(value)
                return
        after_id = window.after(60, poll)

    def start_scan():
        nonlocal after_id
        rows.clear()
        counts.clear()
        children = tree.get_children()
        if children:
            tree.delete(*children)
        refresh.configure(state="disabled")
        choose.configure(state="disabled")
        status.set("Читаем размеры. Программа продолжает работать; закрытие окна отменяет просмотр.")
        observed = dict(config_file=getattr(app, "config_file", None),
                        models_root=getattr(getattr(app, "runtime_model_manager", None), "root", None),
                        queue_lock_path=getattr(app, "_storage_queue_lock_path", None),
                        logs_root=getattr(getattr(app, "problem_logger", None), "root_dir", None),
                        selected_old_dir=selected_old_dir)

        def worker():
            failure = False
            try:
                locations = storage_locations(program_dir=get_program_dir(), known_roots=known_runtime_roots(),
                    whisper_cache=legacy_whisper_cache_dir(), tinyasr_dir=legacy_tinyasr_dir(), **observed)
                for loc in locations:
                    if stop.is_set():
                        return
                    measured = measure_location(loc, stop)
                    if stop.is_set():
                        return
                    results.put(("row", (loc, measured)))
            except (OSError, RuntimeError, ValueError, TypeError):
                failure = True
            if not stop.is_set():
                results.put(("done", failure))

        threading.Thread(target=worker, daemon=True, name="storage-inspection").start()
        after_id = window.after(60, poll)

    def choose_old():
        nonlocal selected_old_dir
        selected = filedialog.askdirectory(parent=window, title="Выберите прежнюю папку данных", mustexist=True)
        if selected:
            selected_old_dir = Path(selected)
            start_scan()

    refresh = ttk.Button(toolbar, text="Обновить", command=start_scan)
    refresh.pack(side="left", padx=(0, 6))
    choose = ttk.Button(toolbar, text="Просмотр старой папки…", command=choose_old)
    choose.pack(side="left", padx=(0, 6))
    ttk.Button(toolbar, text="Открыть выбранную папку", command=open_selected).pack(side="left", padx=(0, 6))
    ttk.Button(toolbar, text="Закрыть", command=close).pack(side="right")
    tree.bind("<Double-1>", lambda _event: open_selected())
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Destroy>", on_destroy, add="+")
    if getattr(app.root, "_vt_desktop", None) is not None:
        from .surfaces import style_monitor
        style_monitor(window, app.root)
    start_scan()
