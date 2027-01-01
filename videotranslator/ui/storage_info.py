"""Shared native storage window for both interfaces."""
from __future__ import annotations

import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from videotranslator.core.paths import (get_program_dir, known_runtime_roots,
    legacy_whisper_cache_dir, legacy_tinyasr_dir, active_storage)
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
    window.geometry(f"{min(1050, window.winfo_screenwidth()-40)}x{min(620, window.winfo_screenheight()-90)}")
    window.minsize(680, 410)
    window.transient(app.root)
    frame = ttk.Frame(window, padding=12)
    frame.pack(fill="both", expand=True)
    active = active_storage()
    mode = active.selection.mode if active else "unbound"
    title = {"configured": "Путь задан пользователем", "portable": "Портативное хранение",
             "fallback": "Резервное хранилище"}.get(mode, "Отдельные пути")
    summary = f"{title} · {active.selection.root}" if active else title
    if mode == "fallback":
        reason = getattr(app, "_storage_queue_selection_reason", "")
        summary += {"existing_legacy_queue": "\nЗдесь найдена прежняя очередь.",
                    "manual_choice": "\nВы выбрали эту очередь при запуске."}.get(
                        reason, "\nРядом с программой недоступна запись во все необходимые папки.")
    if active and active.retained:
        summary += "\nЧасть данных используется из прежних папок. См. фактические пути ниже."
    heading = ttk.Label(frame, text=summary, style="ZSection.TLabel", wraplength=630)
    heading.pack(fill="x", pady=(0, 6))
    frame.bind("<Configure>", lambda e: heading.configure(wraplength=max(200, e.width - 30)), add="+")
    ttk.Label(frame, text="Размеры вложенных папок пересекаются. Предпросмотр ничего не копирует.",
              wraplength=600).pack(fill="x", pady=(0, 8))
    with_assets = tk.BooleanVar(window)
    assets = ttk.Checkbutton(frame, variable=with_assets,
        text=("Включить кэш озвучки. Путь моделей задан отдельно." if active and active.selection.models_override
              else "Включить в копию локальные модели и кэш озвучки"))
    if os.name == "nt" and active:
        assets.pack(anchor="w", pady=(0, 6))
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
                report("storage_inspection", storage_mode=mode,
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
        observed = dict(active=active, config_file=getattr(app, "config_file", None),
                        models_root=active.models if active else getattr(getattr(app, "runtime_model_manager", None), "root", None),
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
            with_assets.set(False)
            assets.configure(state="normal" if active and selected_old_dir == active.selection.root else "disabled")
            start_scan()

    def copy_queue():
        if not active or app._closing:
            return
        if (app._processing or getattr(app, "_model_action_running", False)
                or (app._worker_thread and app._worker_thread.is_alive())):
            messagebox.showwarning("Импорт", "Дождитесь завершения активной операции.", parent=window)
            return
        source = selected_old_dir or active.selection.root
        folder = filedialog.askdirectory(parent=window, title="Где создать новую папку ZeTer Data?", mustexist=True)
        if not folder:
            return
        target = Path(folder) / "ZeTer Data"
        if target.exists() or target.is_relative_to(source) or source.is_relative_to(target):
            messagebox.showwarning("Импорт", "Выберите другое место вне исходной папки, без ZeTer Data.", parent=window)
            return
        if source == active.selection.root:
            settings, glossary = active.settings, active.glossary
        else:
            settings = source / "settings" / active.settings.name
            glossary = source / "settings" / active.glossary.name
            if not glossary.exists():
                glossary = source / active.glossary.name
        include = with_assets.get() and source == active.selection.root
        models = active.models if include and not active.selection.models_override else None
        cache = active.cache if include else None
        extra = (f"\nКэш озвучки — {cache}" if cache else "") + (f"\nМодели — {models}" if models else "")
        if not messagebox.askyesno("Импорт в отдельную папку",
                f"Из {source}\nВ {target}\n\nПосле закрытия программы будут скопированы очередь, переводы, "
                f"контрольные точки, базы и доступные настройки со словарём.{extra}\n"
                "Видео, результаты и остальные папки останутся на месте. Исходная очередь сохранится.\n\n"
                "Используйте только собственные доверенные данные. Закрыть программу и начать?",
                parent=window):
            return
        if (app._processing or app._closing or getattr(app, "_model_action_running", False)
                or (app._worker_thread and app._worker_thread.is_alive())
                or getattr(getattr(app, "_qwen", None), "busy", False)):
            messagebox.showwarning("Импорт", "Дождитесь завершения активной операции.", parent=window)
            return
        if app._task_queue_dirty and not app._persist_task_queue_safely():
            app._show_queue_save_error("импорт")
            return
        app._storage_import_request = dict(source=source, target=target, settings=settings, glossary=glossary,
                                           models=models, cache=cache)
        app._problem("storage_import_requested", storage_mode=mode, current=source == active.selection.root,
                     include_models=bool(models), include_cache=bool(cache))
        app._on_close()
        if not app._closing:
            app._storage_import_request = None

    refresh = ttk.Button(toolbar, text="Обновить", command=start_scan)
    refresh.pack(side="left", padx=(0, 6))
    choose = ttk.Button(toolbar, text="Старая папка…", command=choose_old)
    choose.pack(side="left", padx=(0, 6))
    ttk.Button(toolbar, text="Импорт копии…", style="ZMain.TButton", command=copy_queue).pack(side="left", padx=(0, 6))
    ttk.Button(toolbar, text="Открыть папку", command=open_selected).pack(side="left", padx=(0, 6))
    ttk.Button(toolbar, text="Закрыть", command=close).pack(side="right")
    tree.bind("<Double-1>", lambda _event: open_selected())
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Destroy>", on_destroy, add="+")
    from .surfaces import style_monitor
    style_monitor(window, app.root)
    start_scan()


def startup_notice(app, temporary):
    """Offer the actual paths without blocking startup or the task dispatcher."""
    if app._closing:
        return
    show(app)
    if temporary:
        messagebox.showwarning("Временная папка",
            "Программа запущена из временной папки. Для постоянного хранения распакуйте её "
            "в отдельную папку и перенесите данные до очистки временных файлов.",
            parent=app._storage_window)


def import_after_close(app, request):
    """The main GUI, its queue lock and its workers have already stopped."""
    from videotranslator.core.storage_import import import_queue
    from videotranslator.core.storage_locks import StorageLockError
    from videotranslator.core.storage_staging import StagingError

    from .surfaces import style_monitor
    root = tk.Toplevel(app.root)
    root.title("Импорт данных")
    state = tk.StringVar(root, "Подготовка…")
    ttk.Label(root, textvariable=state, wraplength=490, padding=18).pack(fill="x")
    bar = ttk.Progressbar(root, mode="indeterminate", length=460)
    bar.pack(padx=18, pady=8)
    bar.start()
    results = queue.SimpleQueue()
    stop = threading.Event()

    def cancel():
        stop.set()
        state.set("Отмена после текущей проверки…")
        button.configure(state="disabled")

    def worker():
        try:
            target = import_queue(**request, stop=stop, progress=lambda s: results.put(("progress", s)))
        except StorageLockError:
            results.put(("blocked", "Очередь занята или недоступна. Закройте другие копии программы."))
        except (StagingError, OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            results.put(("blocked", "Копирование отменено." if stop.is_set() else
                f"Проверка не пройдена ({type(exc).__name__}). Проверьте права, свободное место "
                "и целостность данных. Исходная очередь сохранена."))
        except Exception as exc:
            results.put(("blocked", f"Ошибка импорта ({type(exc).__name__}). Проверьте исходные данные."))
        else:
            results.put(("success", f"Проверенная копия создана в {target}.\n"
                "Для её использования поместите EXE в эту папку и запустите оттуда "
                "или задайте VIDEO_TRANSLATOR_RUNTIME_DIR для нового запуска. "
                "Не запускайте обе очереди для одного задания."))

    def poll():
        try:
            while True:
                kind, text = results.get_nowait()
                if kind != "progress":
                    app._problem("storage_import_finished",
                                 level="info" if kind == "success" or stop.is_set() else "warning",
                                 result="cancelled" if stop.is_set() and kind != "success" else kind)
                    bar.stop()
                    bar.pack_forget()
                    state.set(text)
                    button.configure(text="Закрыть", command=root.destroy, state="normal")
                    root.protocol("WM_DELETE_WINDOW", root.destroy)
                    return
                if not stop.is_set():
                    state.set(text)
        except queue.Empty:
            root.after(100, poll)

    button = ttk.Button(root, text="Отменить", style="ZMain.TButton", command=cancel)
    button.pack(pady=12)
    style_monitor(root, app.root)
    root.protocol("WM_DELETE_WINDOW", cancel)
    threading.Thread(target=worker, name="storage-import", daemon=False).start()
    root.after(100, poll)
    app.root.wait_window(root)
