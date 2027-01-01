"""Method owner for App: review_translations, _open_translation_review_window."""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog
from tkinter import messagebox
import os
import re
from .surfaces import style_monitor
import threading
import tkinter as tk
from tkinter import ttk
from videotranslator.config import DEFAULT_TARGET_LANGUAGE, get_target_language
from videotranslator.core.diagnostics import safe_log_filename
from videotranslator.core.paths import get_translated_texts_dir
from videotranslator.core.io import atomic_write_text
from videotranslator.core.timefmt import fmt_time
from videotranslator.translation.quality_checker import review_flags
from videotranslator.ui.voice_preview import preview_bar

def _editor_field(parent, row):
    field = ttk.Frame(parent)
    field.grid(row=row, column=0, sticky="nsew", pady=(4, 6))
    scroll = ttk.Scrollbar(field)
    scroll.pack(side="right", fill="y")
    box = tk.Text(field, height=2, width=1, wrap="word", yscrollcommand=scroll.set)
    box.pack(fill="both", expand=True)
    scroll.configure(command=box.yview)
    return box


class UIReviewWindowMixin:
    """Focused behavior-preserving mixin extracted for AI-local navigation."""

    def _open_translation_review_window(self, segments: list, input_path: str, source_lang: str,
                                        target_info: dict, done: threading.Event, result: dict):
        segments_copy = [dict(seg) for seg in (segments or [])]
        if not segments_copy:
            done.set()
            return

        target_info = dict(target_info or get_target_language(DEFAULT_TARGET_LANGUAGE))
        target_name = target_info.get("name") or target_info.get("code") or "перевод"
        source_label = source_lang or "auto"
        current = {"idx": 0, "loading": False}
        flags = [review_flags(s.get("source", ""), s.get("translated", ""),
                              source_label, target_info.get("code")) for s in segments_copy]
        issues = [i for i, reasons in enumerate(flags) if reasons]

        desktop = getattr(self, "desktop", None)
        if desktop and desktop.active:
            desktop.begin_review(segments, input_path, source_label, target_info, done, result, flags)
            return
        window = tk.Toplevel(self.root)
        window.title("Проверка перевода перед озвучкой")
        window.geometry(f"{min(980, window.winfo_screenwidth()-40)}x{min(680, window.winfo_screenheight()-90)}")
        window.minsize(700, 500)
        window.transient(self.root)
        window.grab_set()
        window.columnconfigure(1, weight=1)
        window.rowconfigure(1, weight=1)

        timers = {}
        def bring_to_front():
            timers.pop("show", None)
            try:
                window.deiconify()
                window.lift()
                window.attributes("-topmost", True)
                window.focus_force()
                def clear_topmost():
                    timers.pop("top", None)
                    try:
                        if window.winfo_exists():
                            window.attributes("-topmost", False)
                    except Exception:
                        pass
                timers["top"] = window.after(900, clear_topmost)
            except Exception:
                pass

        timers["show"] = window.after_idle(bring_to_front)

        ttk.Label(
            window,
            text=f"{os.path.basename(input_path)}   ·   {source_label} → {target_name}",
            style="ZHeading.TLabel",
        ).grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 6))

        left_frame = ttk.Frame(window, style="ZCard.TFrame", padding=10)
        left_frame.grid(row=1, column=0, sticky="ns", padx=(10, 6), pady=6)
        ttk.Label(left_frame, text=f"Сегменты · замечаний {len(issues)}").pack(anchor="w")
        ttk.Button(left_frame, text="К замечанию →", command=lambda: next_issue(),
                   state="normal" if issues else "disabled").pack(fill="x", pady=4)
        segment_scroll = ttk.Scrollbar(left_frame)
        segment_scroll.pack(side="right", fill="y")
        segment_list = tk.Listbox(
            left_frame,
            width=22,
            height=24,
            yscrollcommand=segment_scroll.set,
            exportselection=False,
            font=("Consolas", 9),
        )
        segment_list.pack(side="left", fill="y")
        segment_scroll.config(command=segment_list.yview)

        for idx, seg in enumerate(segments_copy, 1):
            segment_list.insert(
                tk.END,
                ("! " if flags[idx-1] else "  ") +
                f"{idx:03d}  {fmt_time(seg.get('start', 0.0))} → {fmt_time(seg.get('end', 0.0))}",
            )

        edit_frame = ttk.Frame(window, style="ZCard.TFrame", padding=12)
        edit_frame.grid(row=1, column=1, sticky="nsew", padx=(6, 10), pady=6)
        edit_frame.columnconfigure(0, weight=1)
        edit_frame.rowconfigure(2, weight=1)
        edit_frame.rowconfigure(4, weight=2)

        lbl_segment = ttk.Label(edit_frame, text="", wraplength=510)
        lbl_segment.grid(row=0, column=0, sticky="w", pady=(0, 4))

        ttk.Label(edit_frame, text="Исходный текст", style="ZSection.TLabel").grid(row=1, column=0, sticky="w")
        source_text = _editor_field(edit_frame, 2)
        source_text.config(state="disabled")

        ttk.Label(edit_frame, text=f"Перевод ({target_name})", style="ZSection.TLabel").grid(row=3, column=0, sticky="w")
        translated_text = _editor_field(edit_frame, 4)

        skip = tk.BooleanVar(window)
        ttk.Checkbutton(edit_frame, text="Оставить в субтитрах без озвучки", variable=skip).grid(
            row=5, column=0, sticky="w", pady=4)
        translator = getattr(self, "_active_translator", None)
        if target_info.get("code") == "ru" and translator is not None:
            settings = dict(translator.audio_settings)
            preview_bar(edit_frame, lambda: translated_text.get("1.0", "end-1c"),
                        translator.selected_voice, lambda: settings).grid(row=6, column=0, sticky="w")

        buttons = ttk.Frame(window, style="ZCard.TFrame", padding=9)
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=(4, 10))
        files = ttk.Frame(buttons)
        files.pack(fill="x", pady=(0, 7))
        navigation = ttk.Frame(buttons)
        navigation.pack(fill="x")
        navigation.columnconfigure(5, weight=1)

        def set_text(widget, text: str, readonly: bool = False):
            widget.config(state="normal")
            widget.delete("1.0", tk.END)
            widget.insert("1.0", text or "")
            if readonly:
                widget.config(state="disabled")

        def save_current():
            idx = current["idx"]
            if 0 <= idx < len(segments_copy):
                row = segments_copy[idx]
                row["translated"] = translated_text.get("1.0", tk.END).strip()
                if skip.get():
                    row["skip_tts"] = True
                else:
                    row.pop("skip_tts", None)

        from videotranslator.ui import review_text

        def make_source_review_text():
            return review_text.format_source(segments_copy)

        def make_translation_review_text():
            return review_text.format_translation(segments_copy)

        def parse_translation_review_text(text):
            return review_text.parse_translation(text, segments_copy)

        def apply_translation_review_text(text: str, parent_window) -> bool:
            updates = parse_translation_review_text(text)
            if not updates:
                messagebox.showerror(
                    "Не удалось прочитать TXT",
                    "Не нашёл блоки перевода. Проверьте, что строки ### 001 и ### END остались на месте.",
                    parent=parent_window,
                )
                return False

            missing_count = len(segments_copy) - len(updates)
            if missing_count > 0:
                if not messagebox.askyesno(
                    "Загружены не все сегменты",
                    f"В файле найдено {len(updates)} из {len(segments_copy)} сегментов.\n"
                    f"Обновить найденные, остальные оставить как есть?",
                    parent=parent_window,
                ):
                    return False

            for idx, value in updates.items():
                segments_copy[idx]["translated"] = value
            load_segment(current["idx"])
            messagebox.showinfo(
                "Перевод загружен",
                f"Обновлено сегментов: {len(updates)}",
                parent=parent_window,
            )
            return True

        def save_review_text_to_file(text, parent_window):
            return review_text.save_text(text, parent_window, input_path, target_info)

        def export_translation_txt():
            save_current()
            save_review_text_to_file(make_translation_review_text(), window)

        def import_translation_txt(parent_window=window, editor_widget=None):
            path = filedialog.askopenfilename(
                parent=parent_window,
                title="Загрузить исправленный текст перевода",
                initialdir=str(get_translated_texts_dir()),
                filetypes=[("Текстовый файл", "*.txt"), ("Все файлы", "*.*")],
            )
            if not path:
                return False
            with open(path, "r", encoding="utf-8-sig", errors="replace") as file:
                text = file.read()
            if editor_widget is not None:
                set_text(editor_widget, text, readonly=False)
            return apply_translation_review_text(text, parent_window)

        def open_full_text_editor():
            save_current()

            bulk = tk.Toplevel(window)
            bulk.title("Весь текст перевода")
            bulk.geometry(f"{min(1100, bulk.winfo_screenwidth()-40)}x{min(720, bulk.winfo_screenheight()-90)}")
            bulk.minsize(700, 450)
            bulk.transient(window)
            bulk.columnconfigure(0, weight=1)
            bulk.columnconfigure(1, weight=1)
            bulk.rowconfigure(1, weight=1)

            ttk.Label(
                bulk,
                text=f"{os.path.basename(input_path)}   ·   {source_label} → {target_name}",
                style="ZHeading.TLabel",
            ).grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 6))

            source_frame = ttk.Frame(bulk, style="ZCard.TFrame", padding=12)
            ttk.Label(source_frame, text="Исходный текст", style="ZSection.TLabel").grid(row=0, sticky="w")
            source_frame.grid(row=1, column=0, sticky="nsew", padx=(10, 5), pady=6)
            source_frame.rowconfigure(1, weight=1)
            source_frame.columnconfigure(0, weight=1)
            source_all = _editor_field(source_frame, 1)
            set_text(source_all, make_source_review_text(), readonly=True)

            translation_frame = ttk.Frame(bulk, style="ZCard.TFrame", padding=12)
            ttk.Label(translation_frame, text=f"Перевод ({target_name})", style="ZSection.TLabel").grid(row=0, sticky="w")
            translation_frame.grid(row=1, column=1, sticky="nsew", padx=(5, 10), pady=6)
            translation_frame.rowconfigure(1, weight=1)
            translation_frame.columnconfigure(0, weight=1)
            translation_all = _editor_field(translation_frame, 1)
            set_text(translation_all, make_translation_review_text(), readonly=False)

            bulk_buttons = ttk.Frame(bulk, style="ZCard.TFrame", padding=9)
            bulk_buttons.grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=(4, 10))
            bulk_buttons.columnconfigure(3, weight=1)

            def apply_bulk_text():
                return apply_translation_review_text(translation_all.get("1.0", tk.END), bulk)

            ttk.Button(bulk_buttons, text="Применить в сегменты", style="ZMain.TButton", command=apply_bulk_text).grid(row=0, column=0, sticky="w", padx=(0, 6))
            ttk.Button(
                bulk_buttons,
                text="Сохранить TXT",
                command=lambda: save_review_text_to_file(translation_all.get("1.0", tk.END), bulk),
            ).grid(row=0, column=1, sticky="w", padx=(0, 6))
            ttk.Button(
                bulk_buttons,
                text="Загрузить TXT",
                command=lambda: import_translation_txt(bulk, translation_all),
            ).grid(row=0, column=2, sticky="w")
            ttk.Button(bulk_buttons, text="Закрыть", command=bulk.destroy).grid(row=0, column=4, sticky="e")

            style_monitor(bulk, self.root)

        def load_segment(idx: int):
            idx = max(0, min(len(segments_copy) - 1, int(idx)))
            current["loading"] = True
            current["idx"] = idx
            segment_list.selection_clear(0, tk.END)
            segment_list.selection_set(idx)
            segment_list.see(idx)
            seg = segments_copy[idx]
            skip.set(bool(seg.get("skip_tts")))
            note = " · Проверьте " + ", ".join(flags[idx]) if flags[idx] else ""
            lbl_segment.config(
                text=f"Сегмент {idx + 1}/{len(segments_copy)}   "
                     f"{fmt_time(seg.get('start', 0.0))} → {fmt_time(seg.get('end', 0.0))}{note}"
            )
            context = [(seg.get("source") or "").strip()]
            if idx:
                context.insert(0, "← " + (segments_copy[idx-1].get("source") or "").strip())
            if idx + 1 < len(segments_copy):
                context.append("→ " + (segments_copy[idx+1].get("source") or "").strip())
            set_text(source_text, "\n\n".join(context), readonly=True)
            source_text.see("3.0" if idx else "1.0")
            set_text(translated_text, (seg.get("translated") or "").strip(), readonly=False)
            translated_text.focus_set()
            current["loading"] = False

        def on_select(_event=None):
            if current["loading"]:
                return
            selection = segment_list.curselection()
            if not selection:
                return
            save_current()
            load_segment(selection[0])

        def move(delta: int):
            save_current()
            load_segment(current["idx"] + delta)

        def next_issue():
            save_current()
            load_segment(next((i for i in issues if i > current["idx"]), issues[0]))

        def finish():
            save_current()
            empty = [str(i + 1) for i, seg in enumerate(segments_copy) if not (seg.get("translated") or "").strip()]
            if empty:
                load_segment(int(empty[0])-1)
                messagebox.showwarning("Пустой перевод", f"Введите текст в строке {empty[0]}. "
                    "Чтобы пропустить голос, оставьте текст и отметьте «Без озвучки».", parent=window)
                return
            if all(row.get("skip_tts") for row in segments_copy):
                messagebox.showwarning("Нет озвучки", "Оставьте голос хотя бы у одной фразы.", parent=window)
                return
            for original, row in zip(segments, segments_copy):
                if row["translated"] != original.get("translated") or row.get("skip_tts"):
                    row["manual"] = True
            result["segments"] = segments_copy
            close_window(cancelled=False)

        def cancel_editor():
            if messagebox.askyesno(
                "Отменить обработку?",
                "Закрыть проверку и отменить обработку текущего видео?",
                parent=window,
            ):
                self._cancel_event.set()
                result["segments"] = None
                close_window(cancelled=True)

        def close_window(cancelled: bool):
            if done.is_set():
                return
            if cancelled:
                result["segments"] = None
            for timer in timers.values():
                window.after_cancel(timer)
            timers.clear()
            try:
                window.grab_release()
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                pass
            done.set()

        def poll_cancel():
            timers.pop("cancel", None)
            if done.is_set():
                return
            if self._cancel_event.is_set() or self._closing:
                close_window(cancelled=True)
                return
            timers["cancel"] = window.after(300, poll_cancel)

        ttk.Button(navigation, text="← Назад", command=lambda: move(-1)).grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Button(navigation, text="Дальше →", command=lambda: move(1)).grid(row=0, column=1, sticky="w", padx=(0, 6))
        ttk.Button(files, text="Весь текст", command=open_full_text_editor).grid(row=0, column=2, sticky="w", padx=(0, 6))
        ttk.Button(files, text="Сохранить TXT", command=export_translation_txt).grid(row=0, column=3, sticky="w", padx=(0, 6))
        ttk.Button(files, text="Загрузить TXT", command=import_translation_txt).grid(row=0, column=4, sticky="w")
        ttk.Button(navigation, text="Применить и продолжить", style="ZMain.TButton", command=finish).grid(row=0, column=6, sticky="e", padx=(6, 6))
        ttk.Button(navigation, text="Отмена", command=cancel_editor).grid(row=0, column=7, sticky="e")

        segment_list.bind("<<ListboxSelect>>", on_select)
        window.protocol("WM_DELETE_WINDOW", cancel_editor)
        load_segment(issues[0] if issues else 0)
        style_monitor(window, self.root)
        poll_cancel()
