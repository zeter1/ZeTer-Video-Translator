"""Embed one local WebView2 controller in the Tk owner thread. No listener or RPC."""
from __future__ import annotations

import ctypes
import importlib.util
import json
import logging
import os
from pathlib import Path
import platform
import queue
import secrets
import sys
import time
import tkinter as tk

LOG = logging.getLogger(__name__)
ASSETS = Path(__file__).with_name("assets")
ORIGIN = "https://preview.zeter.invalid/"
THEME = "#101115"
STARTUP_TIMEOUT_SEC = 60  # Cold WebView2/CLR startup; fallback remains bounded.


def document(key, scripts):
    def read(name):
        return (ASSETS / name).read_text(encoding="utf-8")
    style = "\n".join(read(f + ".css") for f in ("base", "views", "compact", "desktop"))
    js = "\n".join(read(f + ".js") for f in scripts)
    nonce = secrets.token_hex(18)
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; img-src data:; media-src {ORIGIN}; base-uri 'none'; form-action 'none'; frame-src 'none'">
    <title>ZeTer Video Translator</title><style>{style}</style></head>
    <body>{read("icons.svg")}<div id="shell"></div><dialog id="modal" aria-labelledby="boxTitle"></dialog>
    <div id="toast" role="status" hidden></div>
    <script nonce="{nonce}">(()=>{{'use strict';const channel="{key}";
    {js}
    }})();</script></body></html>"""


def load_runtime():
    # Load the SDK distributed by pywebview without starting its GUI or HTTP server.
    if getattr(sys, "frozen", False):
        lib = Path(sys._MEIPASS) / "webview" / "lib"
    else:
        spec = importlib.util.find_spec("webview")
        if not spec or not spec.origin:
            raise ImportError("pywebview")
        lib = Path(spec.origin).parent / "lib"
    arch = "x86" if sys.maxsize < 2**32 else ("arm64" if platform.machine().lower() == "arm64" else "x64")
    loader = ctypes.WinDLL(str(lib / "runtimes" / ("win-" + arch) / "native" / "WebView2Loader.dll"))
    import clr
    clr.AddReference("System.Drawing")
    clr.AddReference(str(lib / "Microsoft.Web.WebView2.Core.dll"))
    from Microsoft.Web.WebView2.Core import CoreWebView2Environment
    return loader, CoreWebView2Environment


class Window:
    """Only queue data in COM callbacks. Even Tk.after is unsafe in a nested window procedure."""
    def __init__(self, app):
        self.app, self.root = app, app.root
        self.view = tk.Frame(self.root, bg=THEME)
        self.splash = tk.Label(self.view, text="ZeTer Video Translator", bg=THEME,
                               fg="#b0a1ff", font=("Segoe UI", 18, "bold"))
        self.splash.pack(expand=True)
        self.view.place(x=0, y=0, relwidth=1, relheight=1)
        self.view.lift()
        self.view.bind("<Configure>", self._size)
        self.root.bind("<Destroy>", self._destroy, add="+")
        self.key = secrets.token_hex(24)
        self.inbox = queue.Queue(256)
        self.after_id = self.root.after_idle(self._begin)
        self.controller = self.core = self.handle = None
        self.active = self.closed = self.sta = self.loaded = self.painted = False
        self.pending = None
        self.rect = None
        self.failure = ""
        self.seq = 0
        self.startup_phase = "scheduled"
        self.started_at = time.monotonic()

    def _startup_phase(self, phase):
        self.startup_phase = phase
        self.app._problem("desktop_startup_phase", phase=phase,
                          elapsed_sec=round(time.monotonic() - self.started_at, 3))

    def _report_view_exception(self, exc):
        logger = getattr(self.app, "problem_logger", None)
        if logger:
            try:
                logger.write_exception("desktop_view_failed", exc, stage="interface",
                                       phase=self.startup_phase)
            except Exception:
                LOG.warning("Could not write WebView2 exception evidence")

    def _begin(self):
        self.after_id = None
        if self.closed or self.app._closing:
            return
        try:
            self.started_at = time.monotonic()
            self.deadline = self.started_at + STARTUP_TIMEOUT_SEC
            self._startup_phase("ole")
            if ctypes.windll.ole32.OleInitialize(None) not in (0, 1):
                raise RuntimeError("STA")
            self.sta = True
            self._startup_phase("runtime")
            self.handle, runtime = load_runtime()
            profile = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            self.profile = profile / "ZeTer Video Translator" / "WebView2"
            self._startup_phase("environment")
            self.pending = runtime.CreateAsync(None, str(self.profile), None)
            self._tick()
        except Exception as exc:
            self._report_view_exception(exc)
            self.fallback(type(exc).__name__)

    def _complete(self):
        from System import IntPtr
        from System.Drawing import Color
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext
        task = self.pending
        if task.IsCanceled:
            raise RuntimeError("WebView2 initialization cancelled")
        if task.IsFaulted:
            # Read the actual .NET exception instead of discarding its HRESULT.
            error = task.Exception.GetBaseException()
            raise RuntimeError(f"WebView2 {self.startup_phase}: {error}")
        if not hasattr(self, "env"):
            self.env = task.Result
            self._startup_phase("controller")
            self.pending = self.env.CreateCoreWebView2ControllerAsync(IntPtr(self.view.winfo_id()))
            return
        self.pending = None
        c = self.controller = task.Result
        c.DefaultBackgroundColor = Color.FromArgb(16, 17, 21)
        c.IsVisible = False
        if hasattr(c, "AllowExternalDrop"):
            c.AllowExternalDrop = False
        self._size()
        self.core = w = c.CoreWebView2
        w.Settings.AreHostObjectsAllowed = False
        w.Settings.AreDevToolsEnabled = False
        w.Settings.AreDefaultScriptDialogsEnabled = False
        w.Settings.AreBrowserAcceleratorKeysEnabled = False
        w.Settings.IsStatusBarEnabled = False
        w.Settings.IsZoomControlEnabled = True
        w.Settings.IsBuiltInErrorPageEnabled = False
        w.NavigationStarting += self._navigation
        w.FrameNavigationStarting += self._cancel
        w.NewWindowRequested += self._block
        w.DownloadStarting += self._cancel
        w.PermissionRequested += self._deny
        w.WebMessageReceived += self._receive
        w.ProcessFailed += self._failed
        w.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All)
        w.WebResourceRequested += self._resource
        self._startup_phase("navigation")
        w.NavigateToString(document(self.key, self.scripts))

    def _size(self, event=None):
        if self.controller is not None and not self.closed:
            from System.Drawing import Rectangle
            rect = (max(1, self.view.winfo_width()), max(1, self.view.winfo_height()))
            if rect != self.rect:
                self.rect = rect
                self.controller.Bounds = Rectangle(0, 0, *rect)

    def _navigation(self, _, e):
        # NavigateToString starts with a data: URI and commits about:blank.
        uri = str(e.Uri)
        if self.loaded or self.closed or not (uri == "about:blank" or uri.startswith("data:text/html;")):
            e.Cancel = True
        else:
            self.loaded = True

    def _cancel(self, _, e):
        e.Cancel = True

    def _block(self, _, e):
        e.Handled = True

    def _deny(self, _, e):
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState
        e.State = CoreWebView2PermissionState.Deny

    def _failed(self, _, e):
        if str(e.ProcessFailedKind) in ("BrowserProcessExited", "RenderProcessExited"):
            self.failure = "WebView2 process: " + str(e.ProcessFailedKind)

    def _resource(self, _, e):
        if str(e.Request.Uri).startswith(("data:", "about:")):
            return
        try:
            if not self.closed and str(e.Request.Method) == "GET":
                response = self.media.response(self.env, e.Request)
                if response is not None:
                    e.Response = response
                    return
            e.Response = self.env.CreateWebResourceResponse(None, 403, "Forbidden", "")
        except Exception as exc:
            LOG.warning("Preview request failed (%s)", type(exc).__name__)
            e.Response = self.env.CreateWebResourceResponse(None, 404, "Not Found", "")

    def _receive(self, _, e):
        if self.closed or str(e.Source) != "about:blank":
            return
        text = str(e.WebMessageAsJson)
        if len(text) > 16_000_000:
            self.failure = "message too large"
            return
        try:
            self.inbox.put_nowait(text)
        except queue.Full:
            self.failure = "event overflow"

    def post(self, kind, value=None):
        if self.active and not self.closed:
            self.core.PostWebMessageAsJson(json.dumps([kind, value], ensure_ascii=False, allow_nan=False))

    def _dispatch(self, raw):
        if self.closed or not self.loaded or self.core.Source != "about:blank":
            return
        packet = json.loads(raw)
        if not isinstance(packet, list) or len(packet) != 4:
            return
        key, seq, command, obj = packet
        if key != self.key or type(seq) is not int or seq <= self.seq or type(command) is not str:
            return
        self.seq = seq
        if command == "ready" and not self.active:
            self.active = True
            self._startup_phase("sync")
            self.sync()
        elif command == "paint" and self.active:
            self.splash.pack_forget()
            self.controller.IsVisible = True
            self.app.notebook.pack_forget()
            self.painted = True
            self._startup_phase("painted")
            self.app._problem("desktop_painted", interface="webview2")
        elif command == "uiError":
            metadata = obj if isinstance(obj, dict) else {}
            kind = metadata.get("kind")
            allowed = {"Error", "TypeError", "ReferenceError", "SyntaxError", "RangeError", "URIError", "EvalError"}
            details = {"kind": kind if isinstance(kind, str) and kind in allowed else "Unknown"}
            for field in ("line", "column"):
                value = metadata.get(field)
                details[field] = value if type(value) is int and 0 <= value <= 1000000 else 0
            self.app._problem("desktop_script_error", level="error", **details)
            self.failure = "Interface script"
        elif self.active:
            if command in {"exportDiagnostics", "clearLog", "qwen", "exchange", "launch", "task", "model", "resume", "pick", "pickFolder", "remove", "clear", "folder", "speechModels", "review", "mixReview"}:
                report = getattr(getattr(self, "app", None), "_problem", None)
                if callable(report):
                    try:
                        report("desktop_user_action", action=command)
                    except Exception:
                        pass
            self.on_command(command, obj)

    def _tick(self):
        self.after_id = None
        if self.app._closing or self.closed:
            return
        try:
            if self.failure:
                self.fallback(self.failure)
                return
            if not self.painted and time.monotonic() > self.deadline:
                self.fallback("WebView2 timeout")
                return
            if self.pending is not None and self.pending.IsCompleted:
                self._complete()
            for _ in range(24):
                if self.inbox.empty() or self.app._closing or self.closed:
                    break
                try:
                    self._dispatch(self.inbox.get_nowait())
                except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
                    LOG.warning("Rejected desktop action (%s)", type(exc).__name__)
                    if getattr(self.app, "problem_logger", None):
                        try:
                            self.app.problem_logger.write_exception("desktop_action_failed", exc, stage="interface")
                        except Exception:
                            pass
                    self.post("error", "Операция не выполнена. Проверьте данные и повторите.")
                    self.sync()
            if self.active and not self.closed:
                self.poll()
            if not self.closed and not self.app._closing:
                self.after_id = self.root.after(32, self._tick)
        except Exception as exc:
            LOG.exception("Desktop view failure: %s", type(exc).__name__)
            self._report_view_exception(exc)
            self.fallback(type(exc).__name__)

    def fallback(self, reason):
        if self.closed:
            return
        self.app._problem("desktop_fallback", level="warning", reason=reason,
                          phase=self.startup_phase, painted=self.painted,
                          elapsed_sec=round(time.monotonic() - self.started_at, 3))
        self.close(reopen=True)
        self.view.destroy()
        self.app.notebook.pack(fill="both", expand=True)
        self.app._log("⚠ Включён обычный интерфейс. Проверьте установку WebView2 и зависимостей. " + reason)

    def _destroy(self, e):
        if e.widget is self.root:
            self.close()

    def close(self, reopen=False):
        if self.closed:
            return
        self.closed = True
        self.active = False
        self.key = ""
        if self.after_id is not None:
            self.root.after_cancel(self.after_id)
            self.after_id = None
        self.shutdown(reopen)
        if self.controller is not None:
            try:
                self.controller.Close()
            except Exception as exc:
                LOG.warning("WebView2 close (%s)", type(exc).__name__)
        self.core = self.controller = self.pending = self.env = None
        if self.sta:
            ctypes.windll.ole32.OleUninitialize()
            self.sta = False
