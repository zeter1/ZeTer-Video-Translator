"""Real Windows Tk ownership regression; uses only synthetic windows."""
import ctypes
import gc
import sys
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from tkinter import ttk

from videotranslator.ui import dialogs


@unittest.skipUnless(sys.platform == "win32", "Windows HWND semantics")
class ModalOwnershipTests(unittest.TestCase):
    def tearDown(self):
        # Reclaim any widget/callback cycles on the creating thread.
        gc.collect()

    def test_import_confirmation_is_owned_and_cancel_unlocks_parent(self):
        root = tk.Tk()
        root.title("ZeTer synthetic modal regression")
        root.geometry("420x240+30+30")
        root._vt_desktop = SimpleNamespace(closed=False, app=SimpleNamespace(light_theme=True, _closing=False))
        user = ctypes.WinDLL("user32", use_last_error=True)
        ptr = ctypes.c_void_p
        user.GetAncestor.argtypes = [ptr, ctypes.c_uint]
        user.GetAncestor.restype = ptr
        user.GetWindow.argtypes = [ptr, ctypes.c_uint]
        user.GetWindow.restype = ptr
        user.IsWindowEnabled.argtypes = [ptr]
        user.IsWindowEnabled.restype = ctypes.c_int
        user.GetTopWindow.argtypes = [ptr]
        user.GetTopWindow.restype = ptr
        root.update()
        owner = user.GetAncestor(root.winfo_id(), 2)
        seen = {}

        def inspect_and_cancel():
            popup = next((w for w in root.winfo_children() if getattr(w, "_zeter_prompt", None)), None)
            if popup is None:
                root.after(30, inspect_and_cancel)
                return
            try:
                hwnd = user.GetAncestor(popup.winfo_id(), 2)
                seen["owner"] = user.GetWindow(hwnd, 4)
                seen["disabled"] = not bool(user.IsWindowEnabled(owner))
                seen["grab"] = root.grab_current() is popup
                # Exercise the owner/other-window stacking sequence without
                # synthesizing physical keystrokes in the user's session.
                other = tk.Toplevel(root)
                other.title("Synthetic switch target")
                other.geometry("140x80+480+30")
                other.update_idletasks()
                other.lift()
                root.lift()
                popup.update_idletasks()
                h = user.GetTopWindow(None)
                z = []
                while h and h not in z:
                    z.append(h)
                    h = user.GetWindow(h, 2)  # GW_HWNDNEXT
                seen["above"] = hwnd in z and owner in z and z.index(hwnd) < z.index(owner)
                other.destroy()
                # The default close path must not accept an import.
                popup.event_generate("<Escape>")
            finally:
                if popup.winfo_exists():
                    popup.destroy()

        def watchdog():
            for w in root.winfo_children():
                if getattr(w, "_zeter_prompt", None):
                    w.destroy()

        root.after(150, inspect_and_cancel)
        timeout = root.after(4000, watchdog)
        try:
            self.assertFalse(dialogs.askyesno("Import test", "608 rows", parent=root))
            self.assertEqual(seen.get("owner"), owner, "modal HWND must have the real owner")
            self.assertTrue(seen.get("disabled"))
            self.assertTrue(seen.get("grab"))
            self.assertTrue(seen.get("above"), "owner activation must not cover the modal")
            self.assertTrue(user.IsWindowEnabled(owner))
            self.assertIsNone(root.grab_current())
        finally:
            root.after_cancel(timeout)
            root.destroy()

    def test_confirm_and_native_fallback_keep_parent_usable(self):
        root = tk.Tk()
        root.title("ZeTer synthetic confirmation")
        root._vt_desktop = SimpleNamespace(closed=False, app=SimpleNamespace(light_theme=True, _closing=False))
        root.update()
        def confirm():
            popup = next((w for w in root.winfo_children() if getattr(w, "_zeter_prompt", None)), None)
            if popup is None:
                root.after(30, confirm)
                return
            pending = list(popup.winfo_children())
            button = None
            while pending:
                widget = pending.pop()
                if isinstance(widget, ttk.Button) and widget.cget("text") == "\u0414\u0430":
                    button = widget
                    break
                pending.extend(widget.winfo_children())
            self.assertIsNotNone(button)
            button.invoke()
        root.after(150, confirm)
        def watchdog():
            for w in root.winfo_children():
                if getattr(w, "_zeter_prompt", None):
                    w.destroy()
        timeout = root.after(4000, watchdog)
        try:
            self.assertTrue(dialogs.askyesno("Import test", "608 rows", parent=root))
            self.assertFalse(root.attributes("-disabled"))
            self.assertIsNone(root.grab_current())
            def safe_fallback(title, message, **kw):
                self.assertIs(kw["parent"], root)
                self.assertFalse(root.attributes("-disabled"))
                self.assertFalse(any(getattr(w, "_zeter_prompt", None) for w in root.winfo_children()))
                return False
            with patch.object(dialogs, "_attach_native_owner", side_effect=OSError("test")), patch.object(dialogs.native, "askyesno", side_effect=safe_fallback) as native:
                self.assertFalse(dialogs.askyesno("Import test", "608 rows", parent=root))
                native.assert_called_once()
            self.assertFalse(root.attributes("-disabled"))
        finally:
            root.after_cancel(timeout)
            root.destroy()
