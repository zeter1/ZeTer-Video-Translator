from collections import deque
from io import BytesIO
import json
import os
from queue import Queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from videotranslator.ui import app_updates as updates
from videotranslator.ui.desktop import Desktop


def release(**fields):
    data = dict(name="ZeTer Video Translator — Windows-сборка 2980969", tag_name="build-2980969",
                draft=False, prerelease=False, body="# Windows x64\r\n\r\n## 2026.12.30.31 — Исправления\r\n",
                assets=[dict(name=updates.EXE, state="uploaded", size=123)])
    return dict(data, **fields)


class ReleaseTests(unittest.TestCase):
    def test_title_precedes_outdated_notes_and_hash(self):
        new = release(name="ZeTer Video Translator 2027.01.01.10 — Windows-сборка 12abc34")
        with patch.object(updates, "urlopen", return_value=BytesIO(json.dumps(new).encode())) as get:
            self.assertEqual(updates.latest_version(), "2027.01.01.10")
        self.assertEqual(get.call_args.args[0].full_url, updates.LATEST)
        self.assertEqual(get.call_args.kwargs["timeout"], 8)
        self.assertEqual(updates.release_version(release()), "2026.12.30.31")
        self.assertEqual(updates.release_version(release(tag_name="v2027.01.02.1")), "2027.01.02.1")
        self.assertLess(updates.version_key("2026.12.30.9"), updates.version_key("2026.12.30.10"))
        self.assertLess(updates.version_key("2026.12.31.999"), updates.version_key("2027.01.01.1"))

    def test_incomplete_or_unusable_release_does_not_trigger_install_advice(self):
        for data in [None, {}, release(draft=True), release(prerelease=True),
                     release(body="## 2026.02.31.1"), release(body="## Нет версии\n## 2099.01.01.1"),
                     release(assets=[]), release(assets=[dict(name=updates.EXE, state="starter", size=50)]),
                     release(assets=[dict(name=updates.EXE, state="uploaded", size=0)]),
                     release(assets=[dict(name=updates.EXE+".txt", state="uploaded", size=50)])]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                updates.release_version(data)
        for payload in [b"invalid", b" " * updates._MAX_BYTES + b"{}"]:
            with patch.object(updates, "urlopen", return_value=BytesIO(payload)), self.assertRaises(ValueError):
                updates.latest_version()


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.events = Queue()
        self.app = SimpleNamespace(_closing=False, root=SimpleNamespace(),
                                   var_auto_update_local_ai=Mock(), show_notifications=False,
                                   _safe_after=lambda delay, fn, v: self.events.put((fn, v)))
        self.view = Desktop.__new__(Desktop)
        self.view.app = self.app
        self.view.root = self.app.root
        self.app.root._vt_desktop = self.view
        self.view.closed = False
        self.view.notices = deque(maxlen=60)
        self.view.notice_actions = {}
        self.view.post = Mock()
        self.app.var_auto_update_local_ai.get.return_value = True

    def complete(self):
        fn, result = self.events.get(timeout=3)
        fn(result)

    def test_opt_out_manual_check_single_flight_and_bell_without_popup(self):
        self.app.var_auto_update_local_ai.get.return_value = False
        with patch.object(updates, "latest_version", return_value="2099.01.01.1") as get:
            updates.check_for_updates(self.app)
            get.assert_not_called()
            self.view.on_command("checkRelease", None)
            self.view.on_command("checkRelease", None)
            self.assertTrue(self.app._checking_release)
            self.assertFalse(self.view.notices)
            self.complete()
            get.assert_called_once()
        self.assertFalse(self.app._checking_release)
        notice, = self.view.notices
        self.assertEqual(notice[5], "update")
        for part in ("2099.01.01.1", updates.APP_DIAGNOSTIC_VERSION, "Assets", updates.EXE,
                     "резервную копию", "полностью закройте", "Замените", "модели"):
            self.assertIn(part, notice[1])
        with patch.object(os, "startfile", create=True) as start:
            self.view.on_command("acceptNotice", notice[4])
            start.assert_called_once_with("https://github.com/zeter1/ZeTer-Video-Translator/releases")
            self.view.on_command("acceptNotice", notice[4])
            self.assertEqual(start.call_count, 2)
        with patch.object(updates, "latest_version", return_value="2099.01.01.1"):
            self.view.on_command("checkRelease", None)
            self.complete()
            self.assertEqual(len(self.view.notices), 1)
            self.view.on_command("dismiss", notice[4])
            self.view.on_command("checkRelease", None)
            self.complete()
            self.assertEqual(len(self.view.notices), 1)
            self.assertNotEqual(self.view.notices[0][4], notice[4])

    def test_old_equal_network_failure_and_closing(self):
        for version in ("2020.01.01.1", updates.APP_DIAGNOSTIC_VERSION, TimeoutError()):
            with patch.object(updates, "latest_version", side_effect=[version]):
                updates.check_for_updates(self.app, manual=True)
                self.complete()
            self.assertFalse(self.view.notices)
            self.assertFalse(self.app._checking_release)
            self.assertIn("Не удалось" if isinstance(version, Exception) else "Новых версий нет",
                          self.app._release_status)
        with patch.object(updates, "latest_version", return_value="2099.01.01.1"):
            updates.check_for_updates(self.app, manual=True)
            self.app._closing = True
            self.complete()
            self.assertFalse(self.view.notices)

    @unittest.skipUnless(os.name == "nt", "Windows Tk")
    def test_startup_popup_action(self):
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.app.root = root
        with patch.object(updates, "latest_version", return_value="2099.01.01.1"):
            updates.check_for_updates(self.app)
            self.complete()
        root.update()
        group = root._translation_notifications
        (card, title, details), = group.cards
        self.assertTrue(group.window.winfo_viewable())
        self.assertIn("обновление", title.cget("text"))
        self.assertIn(updates.EXE, details.cget("text"))
        button, = [w for w in card.winfo_children() if isinstance(w, ttk.Button)]
        self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
        with patch.object(os, "startfile") as start:
            button.invoke()
            start.assert_called_once_with(updates.RELEASES)
        self.assertIsNone(root._translation_notifications)
