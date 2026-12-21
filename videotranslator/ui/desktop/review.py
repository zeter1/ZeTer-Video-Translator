"""A single live review session. Unblock the waiting translator exactly once."""
from __future__ import annotations

import os
from pathlib import Path
import secrets
from tkinter import filedialog
from videotranslator.ui import dialogs as messagebox

from videotranslator.ui import review_text
from videotranslator.core.paths import get_translated_texts_dir


class Review:
    def __init__(self, desktop, segments, path, source, target, done, result, flags):
        self.desktop = desktop
        self.original = segments
        self.rows = [dict(r) for r in segments]
        self.path, self.source, self.target = path, source, target
        self.done, self.result, self.flags = done, result, flags
        self.token = secrets.token_hex(16)
        self.task = str(desktop.app._active_task_id or "")

    def send(self):
        def row(i, line):
            return dict(src=line.get("source") or "", text=line.get("translated") or "",
                        original=self.original[i].get("translated") or "",
                        skip=bool(line.get("skip_tts")), at=float(line.get("start") or 0),
                        end=float(line.get("end") or 0), flags=list(self.flags[i]))
        self.desktop.post("review", dict(token=self.token, task=self.task,
                          id=self.desktop.media.identify(self.path), name=os.path.basename(self.path),
                          source=self.source, lang=self.target.get("label") or self.target.get("name"),
                          ru=self.target.get("code")=="ru", lines=[row(i, x) for i,x in enumerate(self.rows)]))

    def apply(self, obj):
        if not isinstance(obj, dict) or obj.get("token") != self.token or self.done.is_set():
            raise ValueError("review")
        a = self.desktop.app
        if self.task != str(a._active_task_id or "") or a._cancel_event.is_set():
            return
        cmd, text = obj["action"], obj.get("text", "")
        if not isinstance(text, str):
            raise ValueError("text")
        if cmd == "edit":
            i = obj["index"]
            if type(i) is not int or not 0 <= i < len(self.rows) or type(obj["skip"]) is not bool:
                raise ValueError("line")
            self.rows[i]["translated"] = text
            if obj["skip"]:
                self.rows[i]["skip_tts"] = True
            else:
                self.rows[i].pop("skip_tts", None)
        elif cmd == "finish":
            for i, line in enumerate(self.rows):
                line["translated"] = str(line.get("translated") or "").strip()
                if not line["translated"]:
                    self.desktop.post("invalid", [i,"Введите перевод или оставьте текст только для субтитров."])
                    return
            if all(x.get("skip_tts") for x in self.rows):
                self.desktop.post("invalid", [0,"Оставьте голос хотя бы у одной фразы."])
                return
            for old, line in zip(self.original, self.rows):
                if old.get("translated") != line["translated"] or line.get("skip_tts") or old.get("skip_tts"):
                    line["manual"] = True
            self.end(True)
        elif cmd == "bulk":
            self.desktop.post("bulk", [review_text.format_source(self.rows), review_text.format_translation(self.rows)])
        elif cmd in ("save","saveBulk"):
            body = text if cmd == "saveBulk" else review_text.format_translation(self.rows)
            review_text.save_text(body, a.root, self.path, self.target)
        elif cmd in ("import", "applyBulk", "readBulk"):
            if cmd != "applyBulk":
                path = filedialog.askopenfilename(parent=a.root,title="Загрузить исправленный перевод",
                      initialdir=str(get_translated_texts_dir()),filetypes=[("Текст", "*.txt"), ("Все", "*.*")])
                if not path:
                    return
                with open(path, encoding="utf-8-sig", errors="replace") as f:
                    text = f.read(12_000_001)
                if len(text)>12_000_000:
                    messagebox.showwarning("TXT", "Файл слишком большой для редактора.", parent=a.root)
                    return
                if cmd == "readBulk":
                    self.desktop.post("bulk", [review_text.format_source(self.rows), text])
                    return
            changes = review_text.parse_translation(text, self.rows)
            if not changes:
                messagebox.showerror("Формат TXT","Проверьте строки ### 001 и ### END.",parent=a.root)
                return
            if len(changes)!=len(self.rows) and not messagebox.askyesno("Неполный текст",
                 f"Найдено {len(changes)} из {len(self.rows)} реплик. Обновить только найденные?",parent=a.root):
                return
            for i, value in changes.items():
                self.rows[i]["translated"] = value
            self.send()
            self.desktop.post("note", f"Обновлено реплик — {len(changes)}")
        else:
            raise ValueError("action")

    def end(self, commit=False, reopen=False):
        if self.done.is_set():
            return
        d = self.desktop
        d.stop_audio()
        d.review = None
        d.queue_dirty = True
        if reopen and not d.app._closing and not d.app._cancel_event.is_set():
            try:
                for before, row in zip(self.original, self.rows):
                    if before.get("translated") != row.get("translated"):
                        row["manual"] = True
                d.app._open_translation_review_window(self.rows,self.path,self.source,self.target,self.done,self.result)
                return
            except Exception as exc:
                self.result["error"] = exc
        self.result["segments"] = self.rows if commit else None
        self.done.set()
        d.post("reviewDone", self.token)
