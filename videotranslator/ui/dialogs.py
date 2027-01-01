"""Blocking prompts for the Tk owner thread, independent of WebView2 callbacks."""
from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from tkinter import ttk, messagebox as native

from .surfaces import palette, configure_styles, rounded, cross, badge


def _attach_native_owner(popup, owner):
    """Tk's borderless Windows wrappers can ignore wm transient ownership.

    Use a real HWND owner, not a global topmost flag: Windows then keeps the
    prompt above its application, including after switching applications.
    """
    if sys.platform != "win32":
        return
    user = ctypes.WinDLL("user32", use_last_error=True)
    ptr = ctypes.c_void_p
    user.GetAncestor.argtypes = [ptr, ctypes.c_uint]
    user.GetAncestor.restype = ptr
    user.GetWindow.argtypes = [ptr, ctypes.c_uint]
    user.GetWindow.restype = ptr
    hwnd = user.GetAncestor(popup.winfo_id(), 2)  # GA_ROOT: Tk wrapper
    parent = user.GetAncestor(owner.winfo_id(), 2)
    if not hwnd or not parent or hwnd == parent:
        raise OSError("Invalid modal window handles")
    if user.GetWindow(hwnd, 4) == parent:  # GW_OWNER
        return
    set_owner = getattr(user, "SetWindowLongPtrW", None) or user.SetWindowLongW
    set_owner.argtypes = [ptr, ctypes.c_int, ctypes.c_ssize_t]
    set_owner.restype = ctypes.c_ssize_t
    ctypes.set_last_error(0)
    set_owner(hwnd, -8, parent)  # GWLP_HWNDPARENT for a top-level window
    error = ctypes.get_last_error()
    if user.GetWindow(hwnd, 4) != parent:
        raise OSError(error, "Could not establish native modal ownership")


def _exists(window):
    try:
        return bool(window.winfo_exists())
    except tk.TclError:
        return False


def _open(method, kind, title, message, parent=None, **kw):
    root = getattr(tk, "_default_root", None)
    view = getattr(root, "_vt_desktop", None)
    desktop = bool(view and not view.closed)
    import_dialog = method == "askyesno" and title == "Импорт перевода"
    if not desktop and not import_dialog:
        if parent is not None:
            kw["parent"] = parent
        return getattr(native, method)(title, message, **kw)

    parent = parent or root
    owner = parent.winfo_toplevel()
    ask = method == "askyesno"
    p = palette(root)
    configure_styles(root, p)
    popup = tk.Toplevel(owner, bg=p.line)
    popup.withdraw()
    popup.title(str(title))
    popup.overrideredirect(desktop)
    if owner.state() == "iconic":
        owner.deiconify()
    if owner.winfo_viewable():
        popup.transient(owner)
    popup._zeter_prompt = kind
    screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
    width = min(820 if import_dialog else 492, screen_w - 40)
    chosen = False
    def done(accepted):
        nonlocal chosen
        chosen = accepted
        popup.destroy()

    panel = tk.Frame(popup, bg=p.bg, padx=22, pady=17)
    panel.pack(fill="both", expand=True, padx=1, pady=1)
    head = tk.Frame(panel, bg=p.bg)
    head.pack(fill="x")
    badge(head, p, kind).pack(side="left",padx=(0, 9))
    cross(head, p, lambda: done(False)).pack(side="right")
    tk.Label(head, text=title, font=("Segoe UI", 13, "bold"), anchor="w", justify="left",
             wraplength=width-130, bg=p.bg, fg=p.fg).pack(side="left", fill="x", expand=True)
    body = tk.Frame(panel, bg=p.bg)
    body.pack(fill="both", expand=True, pady=(13, 20))
    text = tk.Text(body, width=1, height=2, bg=p.bg, fg=p.muted, font=("Segoe UI", 11),
                   selectbackground="#6042ce", selectforeground="white", wrap="word", cursor="arrow",
                   bd=0, spacing3=3, relief="flat", highlightthickness=0, takefocus=False)
    text.insert("1.0", str(message))
    text.configure(state="disabled")
    text.pack(side="left", fill="both", expand=True)
    buttons = tk.Frame(panel, bg=p.bg)
    buttons.pack(side="bottom", fill="x")
    verbs = {"Удаление":"Удалить", "Выход":"Прервать и выйти", "Продолжить пакет":"Продолжить",
             "Подтверждение загрузки":"Загрузить", "Онлайн-озвучка Edge":"Отправить в Edge",
             "Установить после задачи?":"Запланировать", "Обновления локального AI":"Обновить",
             "Неполный текст":"Применить"}
    label = verbs.get(title, "Да") if ask else "Понятно"
    destructive = ask and title in {"Удаление", "Выход"}
    accept = ttk.Button(buttons, text=label, command=lambda: done(True), cursor="hand2",
                        style="ZDanger.TButton" if destructive else "ZMain.TButton")
    accept.pack(side="right")
    focus = accept
    if ask:
        focus = ttk.Button(buttons, text="Отмена" if label!="Да" else "Нет", command=lambda: done(False),
                           cursor="hand2", style="ZQuiet.TButton")
        focus.pack(side="right", padx=(0, 9))
    popup.bind("<Escape>", lambda event: done(False))
    popup.bind("<Return>", lambda event: done(event.widget is accept))
    popup.protocol("WM_DELETE_WINDOW", lambda: done(False))
    popup.geometry(f"{width}x260")
    probe = tk.Label(panel, text=message if not import_dialog else "", font=text["font"], wraplength=width-59, justify="left")
    popup.update_idletasks()
    # Measure the actual wrapped content at this DPI, with a scrollbar for long diagnostics.
    import tkinter.font as tkfont
    line = tkfont.Font(root=popup, font=text["font"]).metrics("linespace")+3
    # A withdrawn Tk Text can still report one character per line. Label requests are
    # already measured using the target wrap width, even before Windows maps the dialog.
    rows = max(1, round((probe.winfo_reqheight()-4) / (line-3)))
    probe.destroy()
    desired = max(2, rows)*line + head.winfo_reqheight()+buttons.winfo_reqheight()+78
    height = min(desired, max(180, int(screen_h*.72)))
    if import_dialog:
        height = max(180, int(screen_h * .72))
    if import_dialog or desired > height:
        scroll = ttk.Scrollbar(body, orient="vertical", command=text.yview, style="Z.Vertical.TScrollbar")
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
    if owner.winfo_viewable():
        x = owner.winfo_rootx()+(owner.winfo_width()-width)//2
        y = owner.winfo_rooty()+(owner.winfo_height()-height)//2
    else:
        x, y = (screen_w-width)//2, (screen_h-height)//2
    if not owner.winfo_viewable() or owner.winfo_width() < width or owner.winfo_height() < height:
        x = max(8,min(x,screen_w-width-8))
        y = max(8,min(y,screen_h-height-54))
    popup.geometry(f"{width}x{height}{x:+d}{y:+d}")
    popup.update_idletasks()
    if owner.attributes("-topmost"):
        popup.attributes("-topmost", True)
    previous = owner.grab_current()
    was_disabled = owner.attributes("-disabled") if desktop else False
    try:
        popup.deiconify()
        popup.update_idletasks()
        if desktop:
            try:
                _attach_native_owner(popup, owner)
            except (OSError, tk.TclError):
                # Never disable a window behind an unowned prompt.
                popup.destroy()
                return getattr(native, method)(title, message, parent=owner, **kw)
            owner.attributes("-disabled", True)
            rounded(popup, width, height)
        popup.lift()
        popup.grab_set()
        focus.focus_force()
        owner.wait_window(popup)
    finally:
        if _exists(popup):
            popup.destroy()
        if _exists(owner) and (not desktop or not view.app._closing):
            if desktop:
                owner.attributes("-disabled", was_disabled)
            if previous is not None and _exists(previous):
                previous.grab_set()
    return chosen if ask else "ok"


def askyesno(title, message, **kw):
    return _open("askyesno", "warning", title, message, **kw)


def showwarning(title, message, **kw):
    return _open("showwarning", "warning", title, message, **kw)


def showerror(title, message, **kw):
    return _open("showerror", "error", title, message, **kw)


def showinfo(title, message, **kw):
    return _open("showinfo", "info", title, message, **kw)
