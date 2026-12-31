import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile, ZipInfo

from videotranslator.translation.exchange import defaults, Profile, prepare, publish, preview, batches
from videotranslator.translation.external_store import ExternalStore, build_manifest
from videotranslator.translation.external_contract import _envelope


class ChatGPTZipTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.video = self.root / "source.mp4"
        self.video.write_bytes(b"synthetic")
        m = build_manifest(self.video, "en", "ru", [(i*1000, i*1000+900, "Test line.") for i in range(5)])
        self.store = ExternalStore(self.root / "job.db")
        self.store.create(m, self.video)
        self.jobs = {m.job_id: (self.store, self.video)}

    def responses(self, s):
        return [json.dumps(dict(_envelope(s.manifest, b.id), segments=[
            dict(id=k, translation="Строка "+k) for k in b.segment_ids]), ensure_ascii=False).encode()
                for b in batches(s).values()]

    def test_single_zip_export_and_import(self):
        s = prepare(self.store, self.video, 0, defaults("chatgpt"))
        self.assertEqual(len(batches(s)), 1)
        task = self.root / "task.zip"
        publish(s, task)
        with ZipFile(task) as z:
            self.assertIn("START_HERE.md", z.namelist())
            self.assertIn("RESULT.zip", z.read("START_HERE.md").decode())
            self.assertIn("part_001_of_001.md", z.namelist())
            part = z.read("part_001_of_001.md").decode()
            self.assertNotIn("No prose outside, raw reply, links or attachments", part)
        result = self.root / "result.zip"
        with ZipFile(result, "w") as z:
            z.writestr("part_001.json", self.responses(s)[0])
        pv = preview(self.jobs, [result])
        self.assertEqual(pv.errors, [])
        self.assertEqual(self.store.read(), s)
        pv.apply()
        self.assertEqual(self.store.read().status, "READY_FOR_REVIEW")
        self.assertEqual(preview(self.jobs, [result]).repeated, 5)

    def test_multiple_parts_and_missing(self):
        s = prepare(self.store, self.video, 0, Profile(rows=3, service="chatgpt"))
        responses = self.responses(s)
        self.assertGreater(len(responses), 1)
        result = self.root / "result.zip"
        with ZipFile(result, "w") as z:
            for i, raw in enumerate(responses[:-1]):
                z.writestr(f"folder/part_{i}.json", raw)
        pv = preview(self.jobs, [result])
        self.assertFalse(pv.errors)
        pv.apply()
        self.assertTrue(self.store.read().missing_ids)

    def test_unsafe_archives_are_rejected_without_writing(self):
        s = prepare(self.store, self.video, 0, defaults("chatgpt"))
        raw = self.responses(s)[0]
        for name, payload in [("../escape.json", raw), ("C:/escape.json", raw),
                              ("nested.zip", b"zip"), ("big.json", b"x"*2000001)]:
            with self.subTest(name=name):
                result = self.root / "bad.zip"
                with ZipFile(result, "w") as z:
                    z.writestr("valid.json", raw)
                    z.writestr(name, payload)
                pv = preview(self.jobs, [result])
                self.assertTrue(pv.errors)
                self.assertFalse(pv.changes)
                self.assertEqual(self.store.read(), s)
        self.assertFalse((self.root.parent / "escape.json").exists())

    def test_corrupt_duplicate_symlink_and_foreign_answers(self):
        import stat
        import warnings
        s = prepare(self.store, self.video, 0, defaults("chatgpt"))
        raw = self.responses(s)[0]
        result = self.root / "bad.zip"
        result.write_bytes(b"not zip")
        self.assertTrue(preview(self.jobs, [result]).errors)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with ZipFile(result, "w") as z:
                z.writestr("a.json", raw)
                z.writestr("a.json", raw)
        pv = preview(self.jobs, [result])
        self.assertTrue(pv.errors)
        self.assertFalse(pv.changes)
        link = ZipInfo("link.json")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with ZipFile(result, "w") as z:
            z.writestr(link, b"target")
        self.assertTrue(preview(self.jobs, [result]).errors)
        obj = json.loads(raw)
        obj["job_id"] = "foreign"
        with ZipFile(result, "w") as z:
            z.writestr("foreign.json", json.dumps(obj))
        pv = preview(self.jobs, [result])
        self.assertTrue(pv.errors)
        self.assertFalse(pv.changes)
        self.assertEqual(self.store.read(), s)


import os
import time
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch


@unittest.skipUnless(os.environ.get("CP76_GUI") == "1", "isolated GUI opt-in")
class ChatGPTZipGuiTests(unittest.TestCase):
    def test_buttons_export_and_import_archive(self):
        import tkinter as tk
        from videotranslator.ui.qwen import Panel, CHATGPT_ZIP_HELP
        from videotranslator.translation.workflow import Job
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "demo.mp4"
            video.write_bytes(b"synthetic")
            job = Job(base, video, "ru", 0, threading.Event().is_set)
            job.capture("en", [dict(start=i, end=i+1, text="word.") for i in range(5)], 5, base/"none")
            root = tk.Tk()
            root.withdraw()
            try:
                panel = Panel(SimpleNamespace(root=root, _problem=Mock(), _task_queue_state={"tasks": []}), base)
                def settle():
                    end = time.monotonic() + 8
                    while panel.busy and time.monotonic() < end:
                        root.update()
                        time.sleep(.01)
                    root.update()
                    self.assertFalse(panel.busy)
                settle()
                button = panel.buttons["Скачать задание на перевод ChatGPT/CODEX"]
                button.event_generate("<Enter>")
                root.update()
                self.assertEqual(panel.hint.cget("text"), CHATGPT_ZIP_HELP)
                self.assertIn("Не распаковывайте архив", CHATGPT_ZIP_HELP)
                task = base / "task.zip"
                panel.profiles["chatgpt"] = Profile(rows=3, service="chatgpt")
                with patch("videotranslator.ui.qwen.messagebox.showinfo") as info, patch(
                        "videotranslator.ui.qwen.filedialog.asksaveasfilename", return_value=str(task)) as save:
                    button.invoke()
                    settle()
                    self.assertEqual(save.call_args.kwargs["defaultextension"], ".zip")
                    self.assertIn("Не распаковывайте архив", info.call_args.args[1])
                self.assertTrue(task.exists())
                self.assertIn("Не распаковывайте архив", panel.tip.cget("text"))
                s = job.store.read()
                result = base / "answer.zip"
                with ZipFile(result, "w") as z:
                    for i, b in enumerate(batches(s).values()):
                        obj = dict(_envelope(s.manifest, b.id), segments=[
                            dict(id=k, translation="Строка") for k in b.segment_ids])
                        z.writestr(f"part_{i}.json", json.dumps(obj, ensure_ascii=False))
                with patch("videotranslator.ui.qwen.messagebox.showinfo"), patch(
                        "videotranslator.ui.qwen.messagebox.askyesno", return_value=True), patch(
                        "videotranslator.ui.qwen.filedialog.askopenfilenames", return_value=[str(result)]) as choose:
                    panel.buttons["Загрузить выполненное задание"].invoke()
                    settle()
                    self.assertIn("*.zip", str(choose.call_args.kwargs["filetypes"]))
                self.assertEqual(job.store.read().status, "READY_FOR_REVIEW")
                self.assertEqual([c.args[0] for c in panel.app._problem.call_args_list],
                                 ["external_ai_import_validated", "external_ai_import_applied"])
                self.assertIn("5 из 5", panel.table.item(panel.table.get_children()[0], "values"))
                panel.close()
            finally:
                root.destroy()
