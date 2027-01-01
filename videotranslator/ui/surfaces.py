"""Shared ZeTer colours and controls for native Windows notices and dialogs."""
from __future__ import annotations

import ctypes
import os
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace


def palette(root):
    view = getattr(root, "_vt_desktop", None)
    light = view.app.light_theme if view else getattr(root, "_vt_light", True)
    if light:
        return SimpleNamespace(base="#f3f4f9", bg="#ffffff", field="#f7f7fc", line="#dbdce8",
                               fg="#181929", muted="#525569", accent="#6042ce", soft="#ede9ff",
                               green="#077452", red="#c23449", amber="#9a5508")
    return SimpleNamespace(base="#101115", bg="#1a1b22", field="#23242d", line="#30313c",
                           fg="#f4f4fa", muted="#b1b2c2", accent="#b0a1ff", soft="#292540",
                           green="#73deb4", red="#ff939c", amber="#f9c378")


def configure_styles(root, p):
    s = ttk.Style(root)
    s.configure("ZLink.TButton", font=("Segoe UI", 10, "bold"), anchor="w", padding=(0, 3),
                foreground=p.accent, background=p.bg, borderwidth=0, relief="flat", focuscolor=p.accent)
    s.map("ZLink.TButton", foreground=[("disabled", p.muted), ("active", p.fg)],
          background=[("active", p.bg), ("pressed", p.bg)])
    for name, normal, hover, text in (("Main","#6335df","#5126c6","#ffffff"),
                                      ("Quiet",p.field,p.soft,p.fg),
                                      ("Danger","#b63854","#cc425f","#ffffff")):
        style = "Z" + name + ".TButton"
        s.configure(style, font=("Segoe UI", 10, "bold"), background=normal, foreground=text,
                    padding=(11, 7), width=0, borderwidth=0, relief="flat", focuscolor=text)
        s.map(style, background=[("disabled", p.field), ("pressed", hover), ("active", hover)],
              foreground=[("disabled", p.muted), ("active", text)])
    for axis in ("Horizontal", "Vertical"):
        s.configure(f"Z.{axis}.TScrollbar", background=p.line, troughcolor=p.bg, bordercolor=p.bg,
                    lightcolor=p.line, darkcolor=p.line, arrowcolor=p.muted,
                    arrowsize=11, gripcount=0, borderwidth=0)
        s.map(f"Z.{axis}.TScrollbar", background=[("disabled", p.field), ("active", p.muted)],
              arrowcolor=[("disabled", p.line)], troughcolor=[("disabled", p.field)])


def badge(parent, p, kind):
    c = tk.Canvas(parent, width=24, height=24, bg=p.bg, bd=0, highlightthickness=0, takefocus=0)
    color = {"success":p.green, "error":p.red, "warning":p.amber}.get(kind, p.accent)
    c.create_oval(3, 3, 21, 21, outline=color, width=2)
    if kind == "success":
        c.create_line(8, 12, 11, 15, 16, 9, fill=color, width=2, joinstyle="round", capstyle="round")
    elif kind in ("info", "update"):
        c.create_line(12, 11, 12, 16, fill=color, width=2, capstyle="round")
        c.create_oval(11, 7, 13, 9, fill=color, outline=color)
    else:
        c.create_line(12, 7, 12, 13, fill=color, width=2, capstyle="round")
        c.create_oval(11, 16, 13, 18, fill=color, outline=color)
    return c


def cross(parent, p, close):
    return tk.Button(parent, text="×", command=close, font=("Segoe UI", 14),
                     background=p.bg, foreground=p.muted, activebackground=p.field,
                     activeforeground=p.fg, relief="flat", borderwidth=0, cursor="hand2",
                     padx=5, pady=0, takefocus=True, highlightcolor=p.accent)


def rounded(window, width, height):
    """Clip an undecorated popup. Windows takes ownership only after SetWindowRgn succeeds."""
    if os.name != "nt":
        return
    ptr = ctypes.c_void_p
    user = ctypes.WinDLL("user32")
    gdi = ctypes.WinDLL("gdi32")
    user.GetParent.restype = gdi.CreateRoundRectRgn.restype = ptr
    hwnd = user.GetParent(ptr(window.winfo_id()))
    if hwnd:
        mask = gdi.CreateRoundRectRgn(0, 0, width + 1, height + 1, 26, 26)
        if mask and not user.SetWindowRgn(ptr(hwnd), ptr(mask), 1):
            gdi.DeleteObject(ptr(mask))


def style_monitor(window, root):
    """Use scoped ttk styles so the compatibility notebook is unaffected."""
    p = palette(root)
    configure_styles(root, p)
    s = ttk.Style(root)
    window.configure(bg=p.base)
    for name in ("TFrame", "TLabelframe", "TLabelframe.Label", "TLabel"):
        s.configure("Z."+name, background=p.bg, foreground=p.fg, bordercolor=p.line,
                    lightcolor=p.line, darkcolor=p.line, font=("Segoe UI",10))
    s.configure("Z.TLabelframe.Label", foreground=p.accent, font=("Segoe UI", 10, "bold"))
    s.configure("ZCard.TFrame", background=p.bg)
    s.configure("ZSection.TLabel", foreground=p.fg, background=p.bg, font=("Segoe UI", 11, "bold"))
    s.configure("ZHeading.TLabel", foreground=p.fg, background=p.base, font=("Segoe UI", 16, "bold"))
    s.configure("ZTime.TLabel", foreground=p.accent, background=p.soft, font=("Segoe UI", 10, "bold"),
                padding=(10, 5))
    s.configure("ZBase.TFrame", background=p.base)
    for name in ("Z.TCheckbutton", "Z.TRadiobutton"):
        s.configure(name, background=p.bg, foreground=p.fg, font=("Segoe UI", 10),
                    indicatorbackground=p.field, indicatorforeground=p.accent)
        s.map(name, background=[("active", p.soft)], foreground=[("disabled", p.muted)],
              indicatorbackground=[("selected", p.soft)])
    for name in ("Z.TEntry", "Z.TCombobox", "Z.TSpinbox"):
        s.configure(name, fieldbackground=p.field, foreground=p.fg, background=p.bg,
                    bordercolor=p.line, lightcolor=p.line, darkcolor=p.line, padding=6,
                    insertcolor=p.fg, arrowcolor=p.muted)
        s.map(name, fieldbackground=[("readonly", p.field)], foreground=[("readonly", p.fg)],
              bordercolor=[("focus", p.accent)], background=[("active", p.soft)])
    s.configure("Z.Horizontal.TScale", background=p.accent, troughcolor=p.field, bordercolor=p.line)
    s.configure("Z.Treeview", background=p.field, fieldbackground=p.field, foreground=p.fg,
                bordercolor=p.line, rowheight=29, font=("Segoe UI",10))
    s.configure("Z.Treeview.Heading", foreground=p.muted, background=p.bg,
                font=("Segoe UI",10,"bold"), relief="flat")
    s.map("Z.Treeview", background=[("selected", "#6042ce")], foreground=[("selected", "#ffffff")])
    s.map("Z.Treeview.Heading", background=[("active",p.soft)])
    s.configure("Z.Horizontal.TProgressbar", background="#8065ff", troughcolor=p.line,
                lightcolor="#8065ff", darkcolor="#8065ff", bordercolor=p.line)
    def visit(w):
        if isinstance(w, ttk.Button):
            if not str(w.cget("style")):
                w.configure(style="ZQuiet.TButton")
        elif isinstance(w, (ttk.Frame, ttk.LabelFrame, ttk.Label, ttk.Progressbar, ttk.Scrollbar,
                            ttk.Treeview, ttk.Entry, ttk.Checkbutton, ttk.Radiobutton, ttk.Scale)):
            name = w.winfo_class()
            if isinstance(w, (ttk.Progressbar, ttk.Scrollbar, ttk.Scale)):
                name = str(w.cget("orient")).title()+"."+name
            if not str(w.cget("style")):
                w.configure(style="Z."+name)
            if isinstance(w,ttk.Label) and str(w.cget("foreground")):
                w.configure(foreground=p.muted)
            if isinstance(w,ttk.Treeview):
                w.tag_configure("current",background=p.soft,foreground=p.accent)
                w.tag_configure("error",background=p.field,foreground=p.red)
        elif isinstance(w, (tk.Text, tk.Listbox)):
            w.configure(bg=p.field, fg=p.fg, selectbackground="#6042ce", selectforeground="white",
                        font=("Segoe UI", 11), relief="flat", bd=0, highlightthickness=1,
                        highlightcolor=p.accent, highlightbackground=p.line)
            if isinstance(w, tk.Text):
                w.configure(insertbackground=p.fg, padx=12, pady=9, spacing2=3, spacing3=3)
            else:
                w.configure(selectborderwidth=0, activestyle="none")
        for child in w.winfo_children():
            if not isinstance(child, tk.Toplevel):
                visit(child)
    visit(window)
    titlebar(window, light=p.bg == "#ffffff")


def titlebar(window, *, light):
    """Match the native caption when Windows supports immersive dark mode."""
    if os.name != "nt":
        return
    window.update_idletasks()
    user = ctypes.WinDLL("user32")
    user.GetParent.restype = ctypes.c_void_p
    handle = user.GetParent(ctypes.c_void_p(window.winfo_id()))
    if handle:
        mode = ctypes.c_int(not light)
        ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(
            ctypes.c_void_p(handle), 20, ctypes.byref(mode), ctypes.sizeof(mode))


def app_icon(root):
    """The play/voice mark also identifies taskbar and owned windows."""
    icon = tk.PhotoImage(master=root, width=42, height=42)
    for x in range(5, 40):
        rounding = max(0, 10 - x)
        half = max(1, min(18 - rounding*rounding//4, round((40-x)*.59)))
        icon.put("#8668fc", to=(x, 21-half, x+1, 21+half))
    for x, h in ((12,3),(17,9),(22,6),(27,3),(32,1)):
        icon.put("white", to=(x-1, 21-h, x+2, 21+h))
    root.iconphoto(True, icon)
    root._zeter_icon = icon
