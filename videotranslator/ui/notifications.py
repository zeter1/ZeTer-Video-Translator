"""Persistent, nonmodal completion notices owned by the Tk main thread."""

from __future__ import annotations

import logging
import os
import threading
import tkinter as tk
from tkinter import ttk
from . import dialogs as messagebox
from .surfaces import palette, configure_styles, rounded, cross, badge


def _work_area(root) -> tuple[int, int, int, int]:
    """Primary desktop bounds excluding the Windows taskbar."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
        logging.getLogger(__name__).warning("Не удалось определить рабочую область Windows.")
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


class CompletionNotifications:
    """One scrollable window; each task remains until its own cross is clicked."""

    def __init__(self, root):
        self.root = root
        self.p = palette(root)
        configure_styles(root, self.p)
        self.cards = []
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.resizable(False, False)
        # No transient/grab: minimizing the app must not hide the notice or stop FIFO.
        self.window.protocol("WM_DELETE_WINDOW", lambda: None)
        self.window.bind("<Alt-F4>", lambda _event: "break")
        self.window.configure(background=self.p.line)
        self.canvas = tk.Canvas(self.window, background=self.p.bg, highlightthickness=0, yscrollincrement=12)
        self.scrollbar = ttk.Scrollbar(self.window, orient="vertical", command=self.canvas.yview,
                                       style="Z.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        self.content = tk.Frame(self.canvas, background=self.p.bg)
        self.content_id = self.canvas.create_window(0, 0, anchor="nw", window=self.content)
        self.window.bind("<MouseWheel>", self._wheel)

    def _wheel(self, event):
        if self.content.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-3 if event.delta > 0 else 3, "units")

    def refresh_theme(self):
        self.p = palette(self.root)
        configure_styles(self.root, self.p)
        self.window.configure(bg=self.p.line)
        self.content.configure(bg=self.p.bg)
        self.canvas.configure(bg=self.p.bg)
        for card, label, details in self.cards:
            card.configure(bg=self.p.bg)
            label.master.configure(bg=self.p.bg)
            label.configure(bg=self.p.bg, fg=self.p.fg)
            details.configure(bg=self.p.bg, fg=self.p.muted)
            card.rule.configure(bg=self.p.line)
            card.close.configure(bg=self.p.bg, fg=self.p.muted, activebackground=self.p.field,
                                 activeforeground=self.p.fg)
            card.symbol.destroy()
            card.symbol = badge(label.master, self.p, card.kind)
            card.symbol.pack(side="left", before=label, padx=(0, 10))

    def add(self, title: str, message: str, output_dir: str = "", *, action=None,
            kind="success", notice_id="") -> None:
        p = self.p
        card = tk.Frame(self.content, background=p.bg)
        card.pack(fill="x")
        card.notice_id, card.kind = notice_id, kind
        header = tk.Frame(card, background=p.bg)
        header.pack(fill="x", padx=(16, 11), pady=(11, 0))
        card.close = cross(header, p, lambda: self.dismiss(card))
        card.close.pack(side="right")
        card.symbol = badge(header, p, kind)
        card.symbol.pack(side="left", padx=(0, 10))
        label = tk.Label(header, text=title, font=("Segoe UI", 11, "bold"), background=p.bg,
                         foreground=p.fg, anchor="w", justify="left")
        label.pack(side="left", fill="x", expand=True)
        details = tk.Label(card, text=message, font=("Segoe UI", 10), background=p.bg,
                           foreground=p.muted, anchor="w", justify="left")
        details.pack(fill="x", padx=(50, 23), pady=(1, 7 if action or output_dir else 16))

        # Keep each action scoped to the task that created the card.
        if output_dir:
            folder = os.path.abspath(output_dir)
            ttk.Button(card, text="Открыть папку", command=lambda: self.open_folder(folder),
                       cursor="hand2", style="ZLink.TButton").pack(anchor="w", padx=51, pady=(0, 12))
        if action is not None:
            caption, callback = action
            def accept():
                button.state(["disabled"])
                callback()
                if card.winfo_exists():
                    self.dismiss(card)
            button = ttk.Button(card, text=caption, command=accept, style="ZLink.TButton", cursor="hand2")
            button.pack(anchor="w", padx=51, pady=(0, 12))
        card.rule = tk.Frame(card, bg=p.line, height=1)
        card.rule.pack(fill="x")
        self.cards.append((card, label, details))
        self.window.title(title)
        self._layout()
        self.window.deiconify()
        self.window.lift()
        self.canvas.yview_moveto(1.0)

    def _layout(self) -> None:
        left, top, right, bottom = _work_area(self.root)
        width = min(436, max(160, right - left - 32))
        for _card, label, details in self.cards:
            label.configure(wraplength=max(80, width - 113))
            details.configure(wraplength=max(100, width - 96))
        max_height = min(520, max(100, bottom - top - 32))
        self.canvas.itemconfigure(self.content_id, width=width - 2)
        self.window.update_idletasks()
        if self.content.winfo_reqheight()+2 > max_height:
            self.scrollbar.pack(side="right", before=self.canvas, fill="y", padx=(0, 2), pady=8)
            self.canvas.itemconfigure(self.content_id, width=width-self.scrollbar.winfo_reqwidth()-4)
        else:
            self.scrollbar.pack_forget()
        self.window.update_idletasks()
        height = min(self.content.winfo_reqheight() + 2, max_height)
        self.window.geometry(f"{width}x{height}+{right - width - 16}+{bottom - height - 16}")
        self.window.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        rounded(self.window, width, height)

    def dismiss(self, card) -> None:
        self.cards = [item for item in self.cards if item[0] is not card]
        card.destroy()
        if self.cards:
            self._layout()
        else:
            self.root._translation_notifications = None
            self.window.destroy()

    def open_folder(self, folder: str) -> None:
        try:
            if not os.path.isdir(folder):
                raise FileNotFoundError("Папка недоступна. Проверьте, подключён ли диск.")
            if os.name != "nt":
                raise OSError("Открытие папки этой кнопкой поддерживается в Windows.")
            os.startfile(folder)
        except OSError as exc:
            messagebox.showerror("Не удалось открыть папку", f"{folder}\n\n{exc}", parent=self.window)
        # Opening Explorer (including an error) never dismisses the notice.


def show_topmost_notification(root, title: str, message: str, *, output_dir: str = "", action=None, kind=None) -> None:
    """Show a notice on the GUI thread, never from a background worker."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Уведомление должно создаваться в главном потоке Tkinter.")
    view = getattr(root, "_vt_desktop", None)
    kind = kind or ("info" if action else "warning" if "ошиб" in title.lower() else "success")
    notice_id = ""
    if view and not view.closed:
        notice_id, action = view.notify(title, message, output_dir, kind, action)
        if not view.app.show_notifications:
            return
    try:
        notices = getattr(root, "_translation_notifications", None)
        if notices is None or not notices.window.winfo_exists():
            notices = CompletionNotifications(root)
            root._translation_notifications = notices
        notices.add(str(title), str(message), str(output_dir or ""), action=action, kind=kind, notice_id=notice_id)
    except tk.TclError:
        logging.getLogger(__name__).exception("Не удалось показать уведомление о завершении перевода.")
