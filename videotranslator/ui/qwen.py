"""One native exchange window for both the Tk and WebView2 shells."""
from dataclasses import asdict, replace
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog
from .surfaces import style_monitor
from . import dialogs as messagebox
from .exchange_visibility import Visibility, job_states, hidden_jobs, finished_jobs
import webbrowser

from videotranslator.subtitles import options, action_label
from videotranslator.config import get_target_language_by_code
from videotranslator.recovery.batch import create_batch_recovery_state
from videotranslator.core.paths import get_translation_checkpoints_dir
from videotranslator.translation.workflow import metadata, registry, WAITING
from videotranslator.translation.exchange import Profile, defaults, prepare, preview, publish, batches, make_plan, export_extension

CHATGPT_ZIP_HELP = ("Скачайте задание в ZIP. Не распаковывайте архив: прикрепите его целиком "
                    "в новый чат ChatGPT/CODEX и отправьте. Скачайте выданный архив с переводом "
                    "и загрузите его в программу кнопкой «Загрузить выполненное задание» (шаг 3).")

LABELS = {WAITING.value: "Нужно задание", "PARTIAL": "Частично",
          "READY_FOR_REVIEW": "Проверьте текст", "CONFIRMED": "Подтверждено"}


def show(app, jobs=None):
    if getattr(app, "_closing", False):
        return
    panel = getattr(app, "_qwen", None)
    if panel is None or not panel.win.winfo_exists():
        panel = app._qwen = Panel(app, get_translation_checkpoints_dir())
    else:
        panel.visible = True
        if not panel.desktop or panel.desktop.closed:
            panel.desktop = None
            panel.win.deiconify()
            panel.win.lift()
        if jobs:
            panel.history = False
            panel.buttons["Показать завершённые"].configure(text="Показать завершённые")
            panel.requested = jobs
        panel.refresh()
    panel.replay_source = None
    if jobs:
        panel.requested = jobs
    return panel


def _scan(base, states):
    jobs = registry(base)
    data = {jid: (store, path, store.read(), metadata(store)[1])
            for jid, (store, path) in jobs.items()}
    visibility = Visibility(base)
    archived, completed = visibility.read()
    new = finished_jobs(data, states, completed) - completed
    if new:
        visibility.completed(new)
        completed.update(new)
    return data, archived, completed


def _run(out, func, args, kwargs, logger=None):
    operation = getattr(func, "__name__", type(func).__name__)
    tracked = operation in {"make_plan", "_export", "preview", "apply", "confirm", "rollback", "edit_translations", "revise"}
    def event(name, **details):
        if logger and tracked:
            try:
                logger.event(name, stage="external_ai", operation=operation, **details)
            except Exception:
                pass
    event("external_ai_operation_started")
    try:
        result = func(*args, **kwargs)
        event("external_ai_operation_finished")
        out.put((True, result))
    except Exception as exc:
        if logger and tracked:
            try:
                if isinstance(exc, InterruptedError):
                    event("external_ai_operation_cancelled")
                else:
                    logger.write_exception("external_ai_operation_failed", exc, stage="external_ai", operation=operation)
            except Exception:
                pass
        out.put((False, str(exc) or type(exc).__name__))


class Panel:
    def __init__(self, app, base):
        self.app, self.base = app, base
        self.desktop = getattr(app.root, "_vt_desktop", None)
        if self.desktop and self.desktop.closed:
            self.desktop = None
        self.visible = True
        self.caption_preview = None
        self.replay_source = None
        self.busy = False
        self.rows = {}
        self.buttons = {}
        self.timer = None
        self.stop = threading.Event()
        self.profiles = {}
        self.requested = []
        self.states = {}
        self.scan_states = {}
        self.archived = set()
        self.completed = set()
        self.finished = set()
        self.history = False
        self.watch_timer = None
        self.terms = None
        w = self.win = tk.Toplevel(app.root)
        if self.desktop:
            w.withdraw()
        self.owner = app.root if self.desktop else w
        w.title("Перевод с ИИ · ZeTer Video Translator")
        w.geometry("1080x620")
        w.minsize(940, 530)
        w.protocol("WM_DELETE_WINDOW", self.close)
        w.bind("<Destroy>", self._destroy)
        body = ttk.Frame(w, padding=16)
        body.pack(fill="both", expand=True)
        top = ttk.Frame(body)
        top.pack(fill="x")
        ttk.Label(top, text="Перевод с ИИ", font=("Segoe UI", 16, "bold")).pack(side="left")
        self.action(top, "Обновить", self.refresh, "right")
        self.action(top, "Лимиты и термины", self.limits, "right")
        toolbar = ttk.Frame(body)
        toolbar.pack(fill="x", pady=(8, 0))
        self.action(toolbar, "Показать завершённые", self.toggle_history, "left")
        self.action(toolbar, "Удалить выбранные", self.archive_selected, "left")
        self.action(toolbar, "Вернуть в список", self.restore_selected, "left")
        self.action(toolbar, "Очистить завершённые", self.clear_completed, "left")
        header = tk.Frame(body, bg="#ede9fe", padx=14, pady=7)
        header.pack(fill="x", pady=7)
        self.step = tk.Label(header, bg="#ede9fe", fg="#48279a", font=("Segoe UI", 12, "bold"))
        self.step.pack(anchor="w")
        self.tip = tk.Label(header, bg="#ede9fe", fg="#22203d", justify="left", wraplength=875,
                            font=("Segoe UI", 10))
        self.tip.pack(anchor="w")
        wrap = ttk.Frame(body)
        # Only the list consumes spare space. Keep all four action rows visible
        # when the instructions wrap or the window is at its minimum height.
        wrap.pack(fill="both", expand=True)
        columns = ["Видео", "Длина", "Языки", "Части", "Сегменты", "Перевод", "Озвучка"]
        tree = self.table = ttk.Treeview(wrap, columns=columns, show="headings", height=1)
        for label, width in zip(columns, (190, 65, 78, 82, 103, 180, 125)):
            tree.heading(label, text=label)
            tree.column(label, width=width, minwidth=55)
        scroll = ttk.Scrollbar(wrap, command=tree.yview)
        scroll.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(fill="both", expand=True)
        tree.bind("<<TreeviewSelect>>", lambda _: self.selection())
        tree.bind("<Double-1>", lambda _: self.edit())
        self.hint = ttk.Label(body, wraplength=840)
        self.hint.pack(fill="x", pady=7)
        groups = (
            ("1   Задание", [("Скачать задание на перевод Qwen", lambda: self.export(service="qwen")),
                             ("Скачать задание на перевод ChatGPT/CODEX", lambda: self.export(service="chatgpt"))]),
            ("2   Чат", [("Открыть Qwen", lambda: webbrowser.open("https://chat.qwen.ai/")),
                         ("Открыть ChatGPT", lambda: webbrowser.open("https://chatgpt.com/")),
                         ("Скачать недостающие задания", lambda: self.export("missing")),
                         ("Разбить мельче", self.smaller)]),
            ("3   Ответ", [("Загрузить выполненное задание", self.load),
                           ("Вставить JSON из буфера обмена", self.paste)]),
            ("4   Проверка", [("Исправить текст", self.edit),
                               ("Проверить в другой нейросети", lambda: self.export("review")),
                               ("Вернуть версию", self.rollback), ("Озвучить и собрать", self.confirm)]))
        self.groups = [[name, [label for label, fn in group]] for name, group in groups]
        self.markers = []
        for title, group in groups:
            row = ttk.Frame(body)
            row.pack(fill="x", pady=3)
            marker = ttk.Label(row, text=title, width=13, font=("Segoe UI", 10, "bold"))
            marker.grid(row=0, column=0, sticky="w")
            self.markers.append(marker)
            for i, (label, fn) in enumerate(group, 1):
                row.columnconfigure(i, weight=1)
                self.buttons[label] = ttk.Button(row, text=label, command=fn)
                self.buttons[label].grid(row=0, column=i, padx=3, sticky="ew")
        self.buttons["Озвучить и собрать"].configure(style="ZMain.TButton")
        chatgpt = self.buttons["Скачать задание на перевод ChatGPT/CODEX"]
        for event in ("<Enter>", "<FocusIn>"):
            chatgpt.bind(event, lambda _: self.hint.config(text=CHATGPT_ZIP_HELP))
        for event in ("<Leave>", "<FocusOut>"):
            chatgpt.bind(event, lambda _: self.selection())
        missing = self.buttons["Скачать недостающие задания"]
        for event in ("<Enter>", "<FocusIn>"):
            missing.bind(event, self._explain_missing)
        for event in ("<Leave>", "<FocusOut>"):
            missing.bind(event, lambda _: self.selection())
        ttk.Label(body, text="При загрузке задания в чат его текст получит выбранный сервис. Видео остаётся на компьютере.",
                  foreground="#555").pack(anchor="w", pady=(8,0))
        if not self.desktop:
            style_monitor(w, app.root)
        self.refresh()
        self.watch_timer = self.win.after(1500, self.watch)

    def _explain_missing(self, event):
        if self.busy:
            return
        selected = [self.rows[k][2] for k in self.table.selection() if k in self.rows]
        total = sum(len(s.manifest.segments) for s in selected)
        count = sum(len(s.missing_ids) for s in selected)
        if not total:
            text = "Выберите видео, чтобы получить задание только для реплик без перевода."
        elif not count:
            text = "Все реплики переведены. Дополнительное задание не нужно. Перейдите к шагу 4."
        else:
            text = (f"Переведено {total-count} из {total} реплик. В новое задание войдут только пропущенные "
                    f"реплики ({count}). Готовый перевод сохранится. Если есть ещё ответы, сначала загрузите их на шаге 3.")
        self.hint.config(text=text)

    def post(self):
        if not self.desktop or not self.visible or self.desktop.closed:
            return
        selected = set(self.table.selection())
        current = next(iter(selected)) if len(selected)==1 else ""
        title = action_label(self._caption_settings(current)) if current in self.rows else ""
        rebuild = current in self.finished and current in self.rows and self.rows[current][2].confirmed
        rows = [dict(id=k, cells=list(self.table.item(k, "values")), selected=k in selected)
                for k in self.table.get_children()]
        if hasattr(self.desktop.controller, "AllowExternalDrop"):
            self.desktop.controller.AllowExternalDrop = True
        self.desktop.post("exchange", dict(rows=rows, groups=self.groups, busy=self.busy, assembly=title, rebuild=rebuild,
            title=self.step.cget("text"), tip=self.tip.cget("text"), hint=self.hint.cget("text"),
            history=self.history, hidden=len(self.archived | self.finished),
            disabled=[k for k,b in self.buttons.items() if b.instate(["disabled"])]))

    def command(self, obj):
        if obj == "dismiss":
            if self.desktop and hasattr(self.desktop.controller, "AllowExternalDrop"):
                self.desktop.controller.AllowExternalDrop = False
            self.visible = False
            return
        if self.busy or not self.visible or not isinstance(obj, list) or len(obj)!=2:
            return
        action, keys = obj
        if action == "captionBuild":
            if not isinstance(keys, dict) or not self.caption_preview:
                return
            jid, generation, history = self.caption_preview
            if (keys.get("id") != jid or jid not in self.rows or keys.get("generation") != generation
                    or self.rows[jid][2].generation != generation or self.history != history
                    or list(self.table.selection()) != [jid] or not isinstance(keys.get("style"), dict)):
                self.post()
                return
            self.caption_preview = None
            self.confirm(options(keys["style"], strict=True))
            self.post()
            return
        if action == "drop" and not self.history and isinstance(keys, list) and 0 < len(keys) <= 500:
            if all(isinstance(text, str) and len(text)<=2000000 for text in keys):
                self.import_files(keys)
            return
        if not isinstance(action, str) or not isinstance(keys, list) or len(keys)>len(self.rows):
            return
        if not all(isinstance(k, str) and k in self.rows for k in keys):
            return
        if list(self.table.selection()) != keys:
            self.table.selection_set(keys)
            self.selection()
        if action == "captionPreview" and len(keys)==1 and self.desktop:
            jid = keys[0]
            store, video, snapshot, info = self.rows[jid]
            if ((not self.history and self.buttons["Озвучить и собрать"].instate(["disabled"]))
                    or (self.history and (jid not in self.finished or not snapshot.confirmed))):
                return
            self.caption_preview = (jid, snapshot.generation, self.history)
            texts = dict(snapshot.translations)
            lines = [[line.start_ms, line.end_ms, texts.get(line.id, "")]
                     for line in snapshot.manifest.segments]
            self.desktop.post("captionPreview", dict(
                id=jid, media=self.desktop.media.identify(str(video)), generation=snapshot.generation,
                lines=lines, name=video.name, russian=snapshot.manifest.target_language=="ru",
                style=self._caption_settings(jid), rebuild=self.history))
            return
        if action in self.buttons and not self.buttons[action].instate(["disabled"]):
            self.buttons[action].invoke()

    def action(self, frame, text, cmd, side):
        button = self.buttons[text] = ttk.Button(frame, text=text, command=cmd)
        button.pack(side=side, padx=4)

    def close(self):
        self.stop.set()
        if self.timer:
            self.win.after_cancel(self.timer)
            self.timer = None
        if self.watch_timer:
            self.win.after_cancel(self.watch_timer)
            self.watch_timer = None
        self.win.destroy()

    def _destroy(self, event):
        if event.widget is self.win:
            self.stop.set()

    def work(self, fn, args, done, **kw):
        if self.busy or self.stop.is_set():
            return
        self.busy = True
        self.hint.config(text="Обработка…")
        for button in self.buttons.values():
            button.state(["disabled"])
        self.post()
        out = queue.Queue(1)
        threading.Thread(target=_run, args=(out, fn, args, kw, getattr(self.app, "problem_logger", None)), daemon=True).start()

        def poll():
            self.timer = None
            try:
                ok, value = out.get_nowait()
            except queue.Empty:
                self.timer = self.win.after(30, poll)
                return
            self.busy = False
            for button in self.buttons.values():
                button.state(["!disabled"])
            self.selection()
            if ok:
                done(value)
            else:
                self.hint.config(text="Ошибка. Обновите список перед повтором.")
                self.post()
                messagebox.showerror("Перевод с ИИ", value, parent=self.owner)
        self.timer = self.win.after(10, poll)

    def refresh(self):
        if self.busy or self.stop.is_set():
            return
        states = job_states(self.tasks())
        self.work(_scan, (self.base, states), lambda result: self.display(result, states))

    def watch(self):
        self.watch_timer = None
        if self.stop.is_set():
            return
        if self.visible and not self.busy and job_states(self.tasks()) != self.scan_states:
            self.refresh()
        self.watch_timer = self.win.after(1500, self.watch)

    def tasks(self):
        return self.app._task_queue_state.get("tasks", [])

    def toggle_history(self):
        self.replay_source = None
        self.history = not self.history
        self.buttons["Показать завершённые"].configure(
            text="Показать активные" if self.history else "Показать завершённые")
        self.refresh()

    def archive_selected(self):
        keys = [k for k in self.table.selection() if self.states.get(k) != "processing"]
        if not keys:
            return
        if messagebox.askyesno("Удалить из списка", f"Убрать выбранные задания ({len(keys)}) из списка?\n"
                                "Видео, переводы и очередь обработки сохранятся. Задания можно вернуть из истории.",
                                parent=self.owner):
            self.work(Visibility(self.base).archive, (keys,), lambda _: self.refresh())

    def restore_selected(self):
        keys = [k for k in self.table.selection() if k in self.archived and k not in self.finished]
        if keys:
            self.work(Visibility(self.base).restore, (keys,), lambda _: self.refresh())

    def clear_completed(self):
        if not self.finished:
            return
        # Successfully assembled jobs are already saved in history; do not delete data.
        self.history = False
        self.buttons["Показать завершённые"].configure(text="Показать завершённые")
        self.refresh()

    def display(self, result, states):
        data, archived, completed = result
        selected = self.requested or self.table.selection()
        self.requested = []
        self.archived = archived & set(data)
        self.completed = completed
        self.finished = finished_jobs(data, states, completed)
        hidden = hidden_jobs(data, states, archived, completed)
        self.rows = data = {k: v for k, v in data.items() if (k in hidden) == self.history}
        self.table.delete(*self.table.get_children())
        self.scan_states = self.states = states
        for jid, (_, path, s, info) in data.items():
            m = s.manifest
            bs = batches(s)
            present = dict(s.translations)
            complete = sum(all(k in present for k in b.segment_ids) for b in bs.values())
            length = int(info["duration"])
            voice = {"succeeded": "MP4 готов", "processing": "В работе", "failed": "Ошибка"}.get(
                states.get(jid), "Ожидание" if m.target_language == "ru" else "Нет голоса")
            if jid in self.finished:
                voice = "MP4 готов"
            elif jid in self.archived:
                voice += " · Скрыто"
            self.table.insert("", "end", iid=jid, values=(path.name, f"{length//60}:{length%60:02}",
                m.source_language+" → "+m.target_language, f"{complete} из {len(bs)}" if s.plan else "—",
                f"{len(present)} из {len(m.segments)}", "Ожидает ответа" if s.plan and not s.translations else LABELS[s.status], voice))
        if data:
            self.table.selection_set([k for k in selected if k in data] or [next(iter(data))])
            self.table.see(self.table.selection()[0])
        self.selection()

    def selection(self):
        if self.busy:
            return
        keys = self.table.selection()
        row = self.rows.get(keys[0]) if keys else None
        hint = "Добавьте видео и запустите распознавание. После завершения нажмите «Обновить»."
        step, title, tip = 0, "Сначала распознайте речь", "На главном экране выберите видео и нажмите «Распознать речь»."
        if row:
            _, path, s, info = row
            service = (s.plan or {}).get("profile", {}).get("service", "qwen")
            name = "ChatGPT/CODEX" if service == "chatgpt" else "Qwen"
            if self.states.get(keys[0]) == "succeeded" and s.confirmed:
                step, title, tip = 0, "Видео готово", "Откройте «Задачи» → «Открыть папку», чтобы посмотреть MP4."
            elif s.confirmed:
                step, title, tip = 0, "Перевод подтверждён", "Ход озвучки и сборки можно посмотреть в разделе «Задачи»."
            elif (s.plan or {}).get("mode") == "adapt":
                step, title = 1, "Некоторым фразам нужно больше времени"
                tip = ("Сохраните задание для адаптации только длинных реплик. После проверки загрузите ответ. "
                       "Чтобы сохранить весь текст и добавить паузы, нажмите «Озвучить и собрать».")
            elif not s.missing_ids:
                step, title = 4, "Проверьте перевод"
                tip = "Откройте «Исправить текст». Если перевод верный, выберите одно видео и нажмите «Озвучить и собрать»."
            elif s.plan:
                step, title = (3, "Загрузите оставшиеся ответы") if s.translations else (2, "Переведите задание в "+name)
                if service == "chatgpt":
                    tip = CHATGPT_ZIP_HELP + " Если перевод неполный, скачайте недостающие задания."
                else:
                    tip = ("Распакуйте ZIP. " if len(s.plan["parts"])>1 else "") + (
                        "Прикрепите каждый MD в новый чат. Сохраните JSON из ответа или скопируйте код. "
                        "Загрузите все ответы сразу на шаге 3. Если часть потерялась, скачайте недостающие задания.")
            else:
                step, title = 1, "Выберите нейросеть и сохраните задание"
                tip = "При желании проверьте распознанный текст. Для нескольких видео выделите строки с Ctrl. Выберите одну кнопку на шаге 1."
            hint = f"{path.name} · версия {s.generation} · "
            hint += f"Не хватает строк: {len(s.missing_ids)}." if s.missing_ids else "Проверьте перевод перед озвучкой."
            hint += " "+info["notice"]
            if s.manifest.target_language != "ru":
                hint += " Локальная озвучка для этого языка недоступна."
        if self.history:
            step, title, tip = 0, "История переводов", "Готовые MP4 и скрытые задания. Возврат в список доступен для незавершённых скрытых заданий."
            if not row:
                hint = "История пока пуста."
        elif not row and (self.archived or self.finished):
            hint = "Активных заданий нет. Сохранённые переводы доступны в истории."
        if row and len(keys)==1:
            label = action_label(self._caption_settings(keys[0]))
            tip = tip.replace("Озвучить и собрать", label)
            if label == "Собрать видео с субтитрами":
                hint = hint.replace("перед озвучкой", "перед сборкой")
                tip = tip.replace("Ход озвучки и сборки", "Ход сборки")
        self.step.config(text=(f"Шаг {step} из 4  ·  " if step else "") + title)
        self.tip.config(text=tip)
        for i, marker in enumerate(self.markers, 1):
            marker.config(foreground="#6439c8" if i==step else "#49546b")
        self.hint.config(text=hint[:260])
        for name, button in self.buttons.items():
            enabled = bool(row) or name in ("Обновить", "Лимиты и термины", "Открыть Qwen", "Открыть ChatGPT")
            if name in ("Скачать недостающие задания", "Разбить мельче"):
                enabled = row and bool(s.missing_ids)
            if name == "Проверить в другой нейросети":
                enabled = row and not s.missing_ids
            if name == "Вернуть версию":
                enabled = row and len(keys)==1 and s.generation>0
            if name == "Исправить текст":
                enabled = row and len(keys)==1
            if name == "Озвучить и собрать":
                enabled = row and len(keys) == 1 and not s.missing_ids and (s.manifest.target_language == "ru" or self._caption_settings(keys[0])["mode"]=="orig") and self.states.get(keys[0]) not in ("processing","succeeded")
            if self.history:
                enabled = name in ("Обновить", "Показать завершённые")
            if name == "Показать завершённые":
                enabled = True
            if name == "Удалить выбранные":
                enabled = not self.history and bool(keys) and all(self.states.get(k) != "processing" for k in keys)
            if name == "Вернуть в список":
                enabled = self.history and any(k in self.archived and k not in self.finished for k in keys)
            if name == "Очистить завершённые":
                enabled = self.history and bool(self.finished)
            button.state(["!disabled" if enabled else "disabled"])
        self.post()

    def current(self):
        return self.rows[self.table.selection()[0]]

    def limits(self):
        win = tk.Toplevel(self.owner)
        win.title("Оценочные лимиты для одного чата")
        frame = ttk.Frame(win, padding=18)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        fields = {}
        profile = Profile()
        service = tk.StringVar(value="qwen")
        def select():
            p = self.profiles.get(service.get(), defaults(service.get()))
            for k, entry in fields.items():
                entry.delete(0, "end")
                entry.insert(0, getattr(p, k))
        for i, (key, title) in enumerate((("qwen", "Qwen"), ("chatgpt", "ChatGPT/CODEX"))):
            ttk.Radiobutton(frame, text=title, value=key, variable=service, command=select).grid(row=0,column=i,pady=8)
        for i, (key, label) in enumerate(zip(asdict(profile), ("MD, символов", "MD, байт", "Ответ, символов",
                                                             "Ответ, байт", "Строк", "Резерв, %"))):
            ttk.Label(frame, text=label).grid(row=i+1, column=0, padx=10, pady=7, sticky="w")
            fields[key] = ttk.Entry(frame)
            fields[key].insert(0, getattr(profile, key))
            fields[key].grid(row=i+1, column=1, padx=10)
        ttk.Label(frame, text="Имена и термины").grid(row=7, column=0)
        terms = ttk.Entry(frame)
        terms.insert(0, self.terms or "")
        terms.grid(row=7, column=1)
        select()
        ttk.Label(frame, text="Оценка на одну часть с запасом. Доступный объём зависит от вашего тарифа и модели.",
                  wraplength=330).grid(row=8,columnspan=2,padx=10,pady=8)
        def save():
            try:
                self.profiles[service.get()] = Profile(service=service.get(), **{k:int(v.get()) for k,v in fields.items()})
            except ValueError as exc:
                messagebox.showerror("Лимиты", str(exc), parent=win)
                return
            self.terms = terms.get()
            win.destroy()
        ttk.Button(frame, text="Применить для следующего экспорта", style="ZMain.TButton",
                   command=save).grid(row=9, columnspan=2, pady=(8, 0), sticky="ew")
        style_monitor(win, self.app.root)

    def smaller(self):
        s = self.current()[2]
        p = Profile(**(s.plan or {}).get("profile", {}))
        p = self.profiles.get(p.service, p)
        self.export("missing", replace(p, rows=max(2, p.rows//2), output_chars=max(200, p.output_chars//2),
                                       output_bytes=max(600, p.output_bytes//2)))

    def export(self, mode="full", profile=None, service=None):
        keys = self.table.selection()
        multi = len(keys) > 1
        directory = filedialog.askdirectory(parent=self.owner) if multi else None
        if multi and not directory:
            return
        if any(self.rows[k][2].plan for k in keys) and not messagebox.askyesno(
                "План перевода", "При смене состава или лимитов старые задания перестанут приниматься. "
                "Уже загруженные переводы сохранятся. Продолжить?", parent=self.owner):
            return
        pending = iter(keys)
        saved = []
        saved_services = set()
        def next_job(_=None):
            jid = next(pending, None)
            if not jid:
                if saved:
                    instructions = []
                    if "chatgpt" in saved_services:
                        instructions.append("ChatGPT/CODEX: " + CHATGPT_ZIP_HELP)
                    if "qwen" in saved_services:
                        instructions.append("Qwen: распакуйте ZIP, если есть. Каждый MD отправьте в новый чат. "
                                            "Скачайте JSON и загрузите ответы на шаге 3.")
                    messagebox.showinfo("Шаг 2 · Задания сохранены",
                        f"Файлов сохранено — {len(saved)}.\n{saved[0]}\n\n" + "\n\n".join(instructions),
                        parent=self.owner)
                self.refresh()
                return
            store, video, s, _info = self.rows[jid]
            old = s.plan or {}
            prior = Profile(**old.get("profile", {}))
            selected = service or prior.service
            p = profile or self.profiles.get(selected) or (prior if prior.service == selected else defaults(selected))
            terms = self.terms if self.terms is not None else old.get("glossary", "")
            adapt = mode == "full" and old.get("mode") == "adapt"
            effective = "adapt" if adapt else mode
            subset = [k for part in old["parts"] for k in part["active"]] if adapt else None
            def save(plan):
                ext = export_extension(plan)
                name = video.stem[:64]+"_"+jid[:8]+("_Qwen" if p.service=="qwen" else "_ChatGPT_CODEX")+ext
                dest = Path(directory)/name if multi else filedialog.asksaveasfilename(
                    parent=self.owner, initialfile=name, defaultextension=ext, confirmoverwrite=False,
                    filetypes=[("ZIP архив", "*.zip")] if ext == ".zip" else [("Markdown", "*.md")])
                if not dest:
                    return
                if Path(dest).exists():
                    messagebox.showerror("Экспорт", "Файл уже есть. Выберите другое имя.", parent=self.owner)
                    return
                def published(_):
                    saved.append(dest)
                    saved_services.add(p.service)
                    next_job()
                self.work(_export, (store, video, s.generation, p, effective, terms, dest, self.stop.is_set, subset), published)
            self.work(make_plan, (s, p, effective, terms, subset), save)
        next_job()

    def load(self):
        files = filedialog.askopenfilenames(parent=self.owner,
            title="Ответы нейросети · выберите ZIP или JSON",
            filetypes=[("ZIP и JSON", ("*.zip", "*.json")), ("ZIP архив", "*.zip"), ("JSON", "*.json")])
        if files:
            self.import_files([Path(p) for p in files])

    def paste(self):
        try:
            self.import_files([self.win.clipboard_get()])
        except tk.TclError:
            messagebox.showerror("Буфер обмена", "Скопируйте JSON как текст.", parent=self.owner)

    def import_files(self, files):
        jobs = {k: (v[0],v[1]) for k,v in self.rows.items()}
        self.work(preview, (jobs, files, self.stop.is_set), self.accept)

    def accept(self, pv):
        self.app._problem("external_ai_import_validated", level="warning" if pv.errors or pv.conflicts else "info",
            stage="external_ai", new_segments=sum(map(len, pv.changes.values())), repeated=pv.repeated,
            partial=pv.partial, conflicts=len(pv.conflicts), invalid_count=len(pv.errors))
        summary = (f"Новых строк: {sum(map(len,pv.changes.values()))}. Повторов: {pv.repeated}. "
                   f"Частичных ответов: {pv.partial}. Конфликтов: {len(pv.conflicts)}. Ошибок: {len(pv.errors)}.")
        coverage = pv.coverage_details()
        lines = [summary, f"Корректных ответов: {len(pv.details)}. Ошибочных записей: {len(pv.errors)}."]
        if coverage:
            lines.extend(["", "Полнота после импорта без разрешения конфликтов:", *coverage])
        if pv.errors:
            lines.extend(["", "Ошибки:", *pv.errors])
        lines.extend(["", "Все проверенные ответы:", *pv.details, "",
                      "Применить корректные строки? Неполные переводы сохранятся как частичные."])
        if not messagebox.askyesno("Импорт перевода", "\n".join(lines), parent=self.owner):
            return
        resolutions = {}
        for key, choices in pv.conflicts.items():
            for value in choices[1:]:
                if messagebox.askyesno("Конфликт · "+key[1], f"Первый вариант\n{choices[0]}\n\n"
                        f"Другой вариант\n{value}\n\nПринять другой вариант?", parent=self.owner):
                    resolutions[key] = value
                    break
            if key not in resolutions and messagebox.askyesno("Конфликт", "Оставить первый вариант?\n"+choices[0]+
                    "\nЕсли выбрать «Нет», строка останется без изменений.", parent=self.owner):
                resolutions[key] = choices[0]
        def applied(snapshots):
            if snapshots:
                self.requested = [s.manifest.job_id for s in snapshots]
                missing = sum(len(s.missing_ids) for s in snapshots)
                self.app._problem("external_ai_import_applied", stage="external_ai", jobs=len(snapshots), missing_segments=missing)
                messagebox.showinfo("Ответы сохранены",
                    f"Не хватает реплик — {missing}. Загрузите другие ответы или скачайте недостающие задания."
                    if missing else "Все реплики на месте. Проверьте текст на шаге 4 и подтвердите озвучку.",
                    parent=self.owner)
            self.refresh()
        self.work(pv.apply, (resolutions, self.stop.is_set), applied)

    def edit(self):
        if self.busy or self.history or not self.table.selection():
            return
        store, video, s, _ = self.current()
        win = tk.Toplevel(self.owner)
        win.title("Проверка текста · "+video.name)
        rows = s.manifest.segments
        originals = {x.id:x.source for x in rows}
        translations = dict(s.translations)
        index = [0]
        win.geometry(f"{min(790, win.winfo_screenwidth()-60)}x{min(590, win.winfo_screenheight()-100)}")
        win.minsize(550, 410)
        win.columnconfigure(0, weight=1)
        header = ttk.Frame(win, style="ZBase.TFrame")
        header.grid(row=0, sticky="ew", padx=20, pady=(14, 10))
        ttk.Label(header, text="Проверка текста", style="ZHeading.TLabel").pack(side="left")
        title = ttk.Label(header, style="ZTime.TLabel")
        title.pack(side="right")
        boxes = []
        for i, label in enumerate(("Распознанная речь", "Перевод"), 1):
            win.rowconfigure(i, weight=1, uniform="text")
            card = ttk.Frame(win, style="ZCard.TFrame", padding=(15, 11, 15, 13))
            card.grid(row=i, sticky="nsew", padx=18, pady=5)
            card.rowconfigure(1, weight=1)
            card.columnconfigure(0, weight=1)
            ttk.Label(card, text=label, style="ZSection.TLabel").grid(row=0, sticky="w", pady=(0, 7))
            box = tk.Text(card, height=2, width=1, wrap="word", undo=True)
            box.grid(row=1, column=0, sticky="nsew")
            scroll = ttk.Scrollbar(card, command=box.yview)
            scroll.grid(row=1, column=1, sticky="ns")
            box.configure(yscrollcommand=scroll.set)
            boxes.append(box)
        def display():
            x = rows[index[0]]
            back.configure(state="normal" if index[0] else "disabled")
            forward.configure(state="normal" if index[0]+1 < len(rows) else "disabled")
            title.config(text=f"Реплика {index[0]+1} из {len(rows)} · {x.start_ms/1000:g} – {x.end_ms/1000:g} с")
            for box, data in zip(boxes, (originals, translations)):
                box.delete("1.0", "end")
                box.insert("1.0", data.get(x.id, ""))
                box.edit_reset()
        def move(delta):
            key = rows[index[0]].id
            for box, data in zip(boxes, (originals, translations)):
                value = box.get("1.0", "end-1c")
                if value or key in data:
                    data[key] = value
            index[0] = max(0, min(len(rows)-1, index[0]+delta))
            display()
        def save():
            move(0)
            edits = {x.id:originals[x.id] for x in rows if originals[x.id] != x.source}
            if edits and translations != dict(s.translations):
                messagebox.showinfo("Правки", "Сначала сохраните исходник отдельно от перевода.", parent=win)
                return
            win.destroy()
            self.work(store.revise if edits else store.edit_translations,
                      (edits or translations, video, s.generation), lambda _: self.refresh())
        footer = ttk.Frame(win, style="ZCard.TFrame", padding=(14, 10))
        footer.grid(row=3, sticky="ew", padx=18, pady=(7, 16))
        back = ttk.Button(footer, text="Назад", command=lambda: move(-1))
        forward = ttk.Button(footer, text="Далее", command=lambda: move(1))
        back.pack(side="left")
        forward.pack(side="left", padx=8)
        ttk.Button(footer, text="Сохранить", style="ZMain.TButton", command=save).pack(side="right")
        ttk.Button(footer, text="Отмена", command=win.destroy).pack(side="right", padx=8)
        display()
        style_monitor(win, self.app.root)
        boxes[1].focus_set()

    def rollback(self):
        store, video, s, _ = self.current()
        if s.generation:
            win = tk.Toplevel(self.owner)
            win.title("История перевода")
            card = ttk.Frame(win, padding=20)
            card.pack(fill="both", expand=True)
            ttk.Label(card, text="Восстановить версию", style="ZSection.TLabel").pack(anchor="w")
            ttk.Label(card, text=f"Номер версии от 0 до {s.generation-1}").pack(anchor="w", pady=(10, 4))
            entry = ttk.Spinbox(card, from_=0, to=s.generation-1, width=26)
            entry.set(s.generation-1)
            entry.pack(fill="x", pady=(0, 14))

            def restore():
                try:
                    n = int(entry.get())
                    if not 0 <= n < s.generation:
                        raise ValueError
                except ValueError:
                    messagebox.showwarning("История", "Проверьте номер версии.", parent=win)
                    return
                win.destroy()
                self.work(store.rollback, (n, video, s.generation), lambda _: self.refresh())

            ttk.Button(card, text="Восстановить", style="ZMain.TButton", command=restore).pack(side="right")
            ttk.Button(card, text="Отмена", command=win.destroy).pack(side="left", padx=(0, 12))
            style_monitor(win, self.app.root)
            win.grab_set()
            entry.focus_set()

    def _owner(self, jid, statuses):
        return next((t for t in reversed(self.tasks()) if t.get("status") in statuses
                     and any(e.get("external_job")==jid for e in t["batch_state"]["files"])), None)

    def _replay_owner(self, jid):
        source = getattr(self, "replay_source", None)
        if source and source[2] == jid:
            task_id, index, _ = source
            task = self.app._task_snapshot(task_id)
            entries = (task or {}).get("batch_state", {}).get("files", [])
            if (0 <= index < len(entries) and entries[index].get("external_job") == jid
                    and entries[index].get("status") == "succeeded"):
                return task, entries[index]
            return None, None
        for task in reversed(self.tasks()):
            for entry in task["batch_state"]["files"]:
                if entry.get("external_job") == jid and entry.get("status") == "succeeded":
                    return task, entry
        return None, None

    def _caption_settings(self, jid):
        if self.history:
            owner, entry = self._replay_owner(jid)
        else:
            owner = self._owner(jid, (WAITING.value,"failed","cancelled"))
            if owner:
                entry = next(e for e in owner["batch_state"]["files"] if e.get("external_job")==jid)
        if owner:
            batch = owner["batch_state"]
            value = entry.get("subtitle_override", (batch.get("settings") or {}).get("subtitles"))
        else:
            value = getattr(self.app, "subtitles", None)
        style = options(value)
        if self.rows[jid][2].manifest.target_language!="ru":
            style["mode"] = "orig"
        return style

    def confirm(self, style=None):
        store, video, s, _ = self.current()
        jid = s.manifest.job_id
        owner = self._owner(jid, (WAITING.value,"failed","cancelled"))
        replay = self.history and jid in self.finished and s.confirmed
        if not replay and not owner:
            messagebox.showinfo("Очередь", "Добавьте видео в очередь или дождитесь окончания распознавания.",
                                parent=self.owner)
            return
        style = style or self._caption_settings(jid)
        if s.manifest.target_language != "ru" and style["mode"]!="orig":
            raise ValueError("Для этого языка доступны только субтитры перевода.")
        if replay:
            previous, _ = self._replay_owner(jid)
            if not previous and getattr(self, "replay_source", None) and self.replay_source[2] == jid:
                messagebox.showinfo("Очередь", "Выбранная задача изменилась. Откройте её заново.", parent=self.owner)
                return
            folder = (previous["batch_state"]["output_dir"] if previous else self.app.var_output_dir.get())
            if not folder or not Path(folder).is_dir():
                folder = filedialog.askdirectory(parent=self.owner, title="Папка нового видео")
                if not folder:
                    return
            settings = (dict(previous["batch_state"]["settings"]) if previous
                        else self.app._snapshot_batch_settings()[0])
            settings.update(language_label=get_target_language_by_code(s.manifest.target_language),
                            target_language=s.manifest.target_language, subtitles=style, reuse_translation=True)
        suffix = ("Оригинальный звук останется без изменений." if style["mode"]=="orig"
                  else "Для онлайн-озвучки потребуется отдельное разрешение.")
        message = (f"Сохранить новую копию в папке {folder}?" if replay else "Подтвердить все реплики и продолжить?")
        if messagebox.askyesno(action_label(style), f"{video.name}\n{message}\n{suffix}", parent=self.owner):
            def resume(_):
                if replay:
                    batch = create_batch_recovery_state([str(video)], folder, settings)
                    batch.update(status="queued", external=True)
                    batch["files"][0]["external_job"] = jid
                    if not self.app._enqueue_batch_task(batch):
                        return
                elif not self.app._retry_selected_task(owner["task_id"], caption_change=(jid, style)):
                    return
                self.visible = False
                if self.desktop and hasattr(self.desktop.controller, "AllowExternalDrop"):
                    self.desktop.controller.AllowExternalDrop = False
                if self.desktop:
                    self.desktop.post("exchangeDone")
                self.win.withdraw()
                self.refresh()
            self.work(store.confirm, (video, s.generation), resume)


def _export(store, video, generation, profile, mode, terms, dest, cancel, selected=None):
    s = prepare(store, video, generation, profile, mode=mode, glossary=terms, selected=selected)
    return publish(s, dest, cancel)
