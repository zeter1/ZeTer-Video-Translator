import os
from pathlib import Path
import tempfile
import threading
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import time

from videotranslator.ui.qwen import Panel
from videotranslator.translation.workflow import Job
from videotranslator.translation.exchange import prepare, Profile, batches
from videotranslator.translation.external_contract import _envelope
import json


@unittest.skipUnless(os.environ.get("CP76_GUI") == "1", "isolated GUI opt-in")
class QwenPanelTests(unittest.TestCase):
    def settle(self):
        end = time.monotonic()+8
        while self.panel.busy and time.monotonic() < end:
            self.root.update()
        self.root.update()
        self.assertFalse(self.panel.busy)

    def test_import(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        files = []
        stores = []
        for i in range(2):
            video = base/f"Пример {i}.mp4"
            video.write_bytes(b"synthetic")
            job = Job(base, video, "ru", 0, threading.Event().is_set)
            job.capture("en", [dict(start=k, end=k+1, text="word") for k in range(3)], 3, base/"none")
            stores.append(job.store)
            s = prepare(job.store, video, 0, Profile(rows=2))
            for b in batches(s).values():
                f = base/f"任意 {len(files)}.json"
                f.write_text(json.dumps(dict(_envelope(s.manifest, b.id),
                    segments=[dict(id=k, translation="Текст") for k in b.segment_ids])), encoding="utf8")
                files.append(str(f))
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        app = SimpleNamespace(root=self.root, _problem=Mock(), _task_queue_state={"tasks":[]})
        self.panel = p = Panel(app, base)
        self.settle()
        for key in ("Скачать задание на перевод Qwen", "Скачать задание на перевод ChatGPT/CODEX", "Вставить JSON из буфера обмена",
                    "Озвучить и собрать", "Загрузить выполненное задание"):
            self.assertEqual(p.buttons[key].cget("text"), key)
            self.assertTrue(p.buttons[key].winfo_ismapped())
        p.win.geometry("940x530")
        self.root.update()
        for name, button in p.buttons.items():
            self.assertTrue(button.winfo_ismapped(), name)
            self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight(), name)
        self.assertGreaterEqual(p.table.winfo_height(), 50)
        self.assertTrue(p.buttons["Озвучить и собрать"].instate(["disabled"]))
        with patch("videotranslator.ui.qwen.messagebox.showinfo"), patch("videotranslator.ui.qwen.filedialog.askopenfilenames", return_value=files[::-1]), patch(
                "videotranslator.ui.qwen.messagebox.askyesno", return_value=True):
            p.buttons["Загрузить выполненное задание"].invoke()
            self.settle()
        self.assertEqual([c.args[0] for c in app._problem.call_args_list],
                         ["external_ai_import_validated", "external_ai_import_applied"])
        self.assertEqual([x.read().status for x in stores], ["READY_FOR_REVIEW"]*2)
        self.assertTrue(all("3 из 3" in p.table.item(k, "values") for k in p.table.get_children()))
        p.refresh()
        p.close()
        self.root.update()
