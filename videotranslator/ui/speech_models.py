"""Shared installation and update UI for speech recognition models."""
from pathlib import Path
import hashlib
import os
import queue
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from videotranslator.core.cancel import CancelledError
from videotranslator.speech import local_asr as asr, node_runtime as node

MODELS = {
    "base": ("Whisper Base", "Для первого запуска. Определяет язык и превращает речь в текст. "
             "Меньше нагрузка на компьютер, чем у Small."),
    "small": ("Whisper Small", "Для сложной речи и акцентов. Может распознавать точнее, "
              "но требует больше памяти. В режиме «Авто» используется при наличии подходящей видеокарты."),
    "tiny": ("TinyASR · EN / RU / UK", "Лёгкое распознавание на процессоре для английского, русского "
             "и украинского. Для других языков установите также Whisper. Нужен Node.js."),
    "node": ("Node.js для TinyASR", "Запускает TinyASR на этом компьютере. Для Whisper не нужен. "
             "Если Node.js уже есть, программа использует его. Установка и обновление затрагивают только ZeTer."),
}


def catalog(release=node.PIN):
    rows = []
    current = node.find()
    for key, (name, description) in MODELS.items():
        if key == "node":
            status = "Не найден. Установите для TinyASR."
            if current:
                v, path = current
                origin = "В программе" if path.parent == node.folder() else "На компьютере"
                status = origin+" · "+ ".".join(map(str, v))
            rows.append(dict(id=key, name=name, description=description, available=bool(current),
                             status=status, size=f"{release.size/1e6:.1f} МБ", blocked=False,
                             newer=bool(current and current[0] < release.version), target=release.label))
            continue
        assets = list(asr.files(key))
        ready = asr.available(key)
        missing_runtime = key == "tiny" and not current
        status = "Файлы на диске" if ready else "Не установлено"
        if missing_runtime:
            status = "Сначала установите Node.js ниже или нажмите здесь для совместной установки."
        rows.append(dict(id=key, name=name, description=description, available=ready, status=status,
                         removable=any(p.is_file() for p, *_ in assets),
                         size=f"{sum(f[2] for f in assets)/1e6:.1f} МБ", blocked=missing_runtime))
    return rows


def check_updates(stop):
    changes = {}
    for key in MODELS:
        if key == "node":
            continue
        files = list(asr.files(key))
        if not any(path.exists() for path, *_ in files):
            continue
        for path, _, size, sha in files:
            if not path.is_file() or path.stat().st_size != size:
                changes[key] = "repair" if not path.is_file() else "update"
                break
            digest = hashlib.sha256()
            with path.open("rb") as source:
                while data := source.read(1024*1024):
                    if stop.is_set():
                        raise CancelledError()
                    digest.update(data)
            if digest.hexdigest() != sha:
                changes[key] = "update"
                break
    return changes


def upgrade(key, stop, progress):
    assets = list(asr.files(key))
    root = assets[0][0].parent
    root.mkdir(exist_ok=True, parents=True)
    # Validate the whole replacement before moving a single installed file.
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        for path, url, size, sha in assets:
            asr.download(Path(tmp)/path.name, url, size, sha, stop, progress)
        if stop.is_set():
            raise CancelledError()
        backup = Path(tempfile.mkdtemp(prefix=key+"-previous-", dir=root))
        published = []
        try:
            for path, *_ in assets:
                if path.is_symlink():
                    raise ValueError("Нельзя заменять ссылку на модель")
                old = backup/path.name
                if path.exists():
                    os.rename(path, old)
                published.append((path, old))
                os.rename(Path(tmp)/path.name, path)
        except Exception:
            for path, old in reversed(published):
                if old.exists():
                    os.replace(old, path)
                elif path.exists():
                    path.unlink()
            raise


def remove(key):
    # Retire only this ASR model's files, never a shared Whisper cache.
    from videotranslator.speech import whisper
    if key not in (*asr.WHISPER, "tiny"):
        raise ValueError("Неизвестная модель распознавания")
    if not whisper._whisper_lock.acquire(blocking=False):
        raise RuntimeError("Идёт загрузка модели распознавания")
    try:
        paths = [p for p, *_ in asr.files(key)]
        root = paths[0].parent
        if any(p.parent != root or p.is_symlink() or (p.exists() and not p.is_file())
               for p in paths) or root.is_symlink() or os.path.isjunction(root):
            raise ValueError("Нельзя удалить модель по ссылке или из другого каталога")
        existing = [p for p in paths if p.is_file()]
        if existing:
            # Stage in the same directory. Restore earlier files if Windows locks a later one.
            staging = Path(tempfile.mkdtemp(prefix=key+"-remove-", dir=root))
            moved = []
            try:
                for path in existing:
                    os.rename(path, staging/path.name)
                    moved.append(path)
            except OSError:
                for path in reversed(moved):
                    if path.exists():
                        raise FileExistsError(f"Файлы для восстановления остались в {staging}")
                    os.rename(staging/path.name, path)
                staging.rmdir()
                raise
            for path in moved:
                (staging/path.name).unlink()
            staging.rmdir()
        for cached in list(whisper._whisper_cache):
            if cached[0] == key:
                del whisper._whisper_cache[cached]
        if any(p.exists() for p in paths):
            raise OSError("Не все файлы модели удалось удалить")
        return bool(existing)
    finally:
        whisper._whisper_lock.release()


def show(app, selected=None):
    existing = getattr(app, "_speech_window", None)
    if existing is not None and existing.winfo_exists():
        existing.lift()
        if selected and selected in MODELS:
            existing.start_model(selected)
        return
    win = app._speech_window = tk.Toplevel(app.root)
    win.title("Распознавание речи · ZeTer")
    stop = threading.Event()
    updates = getattr(app, "_asr_updates", {})
    release = getattr(app, "_node_release", node.PIN)
    body = ttk.Frame(win, padding=20)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text="Распознавание речи", font=("Segoe UI", 16, "bold")).pack(anchor="w")
    ttk.Label(body, text="Начните с Whisper Base. В режиме «Авто» программа сама выбирает из установленных моделей. "
              "Видео остаётся на компьютере.", wraplength=620).pack(anchor="w", pady=8)
    status = ttk.Label(body, text="Загрузка начнётся только после подтверждения.", wraplength=620)
    progress = ttk.Progressbar(body, maximum=100)
    buttons = {}
    events = queue.SimpleQueue()
    timer = None
    busy = False

    def close():
        nonlocal timer
        stop.set()
        if timer is not None:
            win.after_cancel(timer)
            timer = None
        win.destroy()

    def destroyed(e):
        if e.widget == win:
            stop.set()

    win.protocol("WM_DELETE_WINDOW", close)
    win.bind("<Destroy>", destroyed)

    def start(key):
        nonlocal timer, busy
        if busy or getattr(app, "_model_action_running", False) or getattr(app, "_asr_installing", False) or getattr(app, "_processing", False):
            status.config(text="Дождитесь окончания обработки или загрузки.")
            return
        row = next(r for r in catalog(release) if r["id"] == key)
        update = row.get("newer", False) if key == "node" else key in updates
        need_node = row["blocked"]
        if update or not row["available"] or need_node:
            verb = "Обновить" if update else "Установить"
            parts = []
            if key == "node" or need_node:
                parts.append(f"Node.js {release.label} · nodejs.org · {release.size/1e6:.1f} МБ\n"
                             "Отдельно для ZeTer. Системный Node.js и PATH останутся без изменений. "
                             "Программа проверит цифровую подпись OpenJS Foundation.")
            if key != "node" and (update or not row["available"]):
                source = "GitHub · dkaraush/tinyasr" if key == "tiny" else "OpenAI · Whisper"
                parts.append(f"{row['name']} · {source} · {row['size']}")
            if not messagebox.askyesno(verb, verb+" следующие компоненты?\n\n"+"\n\n".join(parts)+
                    "\n\nПосле загрузки программа проверит SHA-256. При обновлении останется предыдущая версия.",
                    parent=win):
                return
        busy = app._asr_installing = True
        for b in buttons.values():
            b.state(["disabled"])
        status.config(text="Подготовка… Закройте окно, чтобы отменить загрузку.")

        def run():
            try:
                def report(name, n, size):
                    events.put(("progress", (name, n, size)))
                if key == "node" or need_node:
                    node.install(release, stop, report)
                if key != "node":
                    operation = upgrade if update else asr.install
                    operation(key, stop, report)
                events.put(("done", None))
            except Exception as exc:
                events.put(("error", str(exc) or type(exc).__name__))
            finally:
                app._asr_installing = False

        def poll():
            nonlocal timer, busy
            timer = None
            if stop.is_set():
                return
            while not events.empty():
                kind, value = events.get()
                if kind == "progress":
                    name, n, size = value
                    progress["value"] = 100*n/size
                    status.config(text=f"{name} · {n/1e6:.1f} из {size/1e6:.1f} МБ")
                    continue
                busy = False
                for b in buttons.values():
                    b.state(["!disabled"])
                if kind == "done":
                    updates.pop(key, None)
                    if need_node:
                        updates.pop("node", None)
                    status.config(text="Node.js готов. Теперь установите TinyASR или выберите видео." if key=="node"
                                  else "Готово. Выберите видео и нажмите «Распознать речь».")
                else:
                    status.config(text="Не удалось завершить операцию. "+value)
                refresh()
                view = getattr(app.root, "_vt_desktop", None)
                if view:
                    view.models_dirty = True
                return
            timer = win.after(80, poll)
        threading.Thread(target=run, daemon=True).start()
        timer = win.after(50, poll)

    def button_label(row):
        update = row.get("newer") if row["id"] == "node" else row["id"] in updates
        return "Обновить" if update else "Проверить" if row["available"] and not row["blocked"] else "Установить"

    def refresh():
        for item in catalog(release):
            k = item["id"]
            buttons[k].config(text=button_label(item))
            if k in remove_buttons:
                remove_buttons[k].config(state="normal" if item.get("removable") else "disabled")

    win.refresh_models = refresh
    remove_buttons = {}
    win.start_model = start
    for row in catalog(release):
        key = row["id"]
        box = ttk.LabelFrame(body, text=row["name"]+"   ·   "+row["size"], padding=12)
        box.pack(fill="x", pady=5)
        ttk.Label(box, text=row["description"], wraplength=475).pack(side="left", fill="x", expand=True)
        label = button_label(row)
        buttons[key] = ttk.Button(box, text=label, width=15, command=lambda k=key: start(k))
        if key != "node":
            remove_buttons[key] = ttk.Button(box, text="Удалить", width=10,
                command=lambda k=key: app._model_action("remove", speech_key=k))
            remove_buttons[key].pack(side="right", padx=(6,0), ipady=4)
        buttons[key].pack(side="right", padx=(15,0), ipady=4)
    refresh()
    progress.pack(fill="x", pady=10)
    status.pack(anchor="w")
    ttk.Button(body, text="Закрыть", command=close).pack(anchor="e", pady=(8,0))
    from .surfaces import style_monitor
    style_monitor(win, app.root)
    win.lift()
    if selected in buttons:
        start(selected)
