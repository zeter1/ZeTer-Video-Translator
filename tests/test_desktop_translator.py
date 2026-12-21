"""Desktop invariants without importing a browser or loading a real user profile."""
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from videotranslator.ui import review_text
from videotranslator.ui.desktop import Desktop
from videotranslator.ui.desktop.host import document
from videotranslator.ui.desktop.options import Samples, set_option
from videotranslator.ui.desktop.preview import Media, video_range
from videotranslator.ui.desktop.review import Review
from videotranslator.ui.tasks import UITasksMixin


class DesktopBindings(unittest.TestCase):
    def test_self_contained_document(self):
        page = document("test_nonce", Desktop.scripts)
        self.assertIn("ZeTer Video Translator", page)
        self.assertLess(len(page.encode("utf-8")), 2_000_000)
        self.assertIn("default-src 'none'", page)
        self.assertNotIn("<script src=", page)
        self.assertIn("send('ready')", page)
        self.assertNotIn("Демо", page)

    def test_wrong_document_duplicate_and_unknown_channel_never_dispatch(self):
        d = object.__new__(Desktop)
        d.closed, d.loaded, d.active = False, True, True
        d.core = SimpleNamespace(Source="https://invalid.invalid")
        d.seq, d.key, d.on_command = 0, "test-key", Mock()
        ok = json.dumps([d.key, 1, "pick", None])
        d._dispatch(ok)
        d.core.Source = "about:blank"
        d._dispatch(json.dumps(["other", 2, "launch", None]))
        d._dispatch(ok)
        d._dispatch(ok)
        d.on_command.assert_called_once_with("pick", None)

    def test_ranges(self):
        self.assertEqual(video_range("", 50), (0, 49))
        self.assertEqual(video_range("bytes=10-", 50), (10, 49))
        self.assertEqual(video_range("bytes=-12", 50), (38, 49))
        self.assertEqual(video_range("bytes=1-150", 50), (1, 49))
        for bad in ("bytes=50-", "bytes=-0", "bytes=-", "bytes=3-1", "bytes=0-1,4-7"):
            self.assertIsNone(video_range(bad, 50))

    def test_removed_source_gets_new_preview(self):
        d = object.__new__(Desktop)
        d.app = SimpleNamespace(video_files=["Тест 1.mp4"])
        d.files, d.task_paths, d.review, d.media = [], set(), None, Media()
        first = d.sources()[0]["id"]
        d.app.video_files.clear()
        d.sources()
        self.assertNotIn(first, d.media.by_id)
        d.app.video_files.append("Тест 1.mp4")
        self.assertNotEqual(first, d.sources()[0]["id"])

    def test_setting_constraints_are_checked_before_writes(self):
        app = Mock()
        for item in (["speed","2.00"], ["keep","false"], ["bg",-1], ["dub",151], ["pron","ошибка"]):
            with self.assertRaises(ValueError):
                set_option(app, item)
        app.save_settings.assert_not_called()
        app._schedule_settings_save.assert_not_called()
        app.var_volume.set.assert_not_called()

    def test_edge_consent_shows_substituted_text_and_decline_does_not_start_worker(self):
        d = Samples()
        d.app = Mock()
        d.post = Mock()
        d.app._get_audio_settings.return_value = {"pronunciation": "CRM = си эр эм"}
        with patch("videotranslator.ui.desktop.options.get_voice_options", return_value={"Голос":"ru-Voice"}), \
                patch("tkinter.messagebox.askyesno", return_value=False) as confirm, \
                patch("threading.Thread") as thread:
            d.play_audio(dict(text="CRM", key="Голос", engine="edge", speed="1.00"))
            self.assertIn("си эр эм", confirm.call_args.args[1])
            thread.assert_not_called()

    def test_failed_enqueue_preserves_files(self):
        d = object.__new__(Desktop)
        d.launched = False
        d.app = Mock(_task_queue_lock=threading.RLock(), video_files=["a.mp4"], _task_queue_state={"tasks":[]})
        d.post = Mock()
        d.form = Mock()
        d.launch()
        d.app.start.assert_called_once()
        d.app.clear_all.assert_not_called()
        d.post.assert_not_called()

    def test_completed_only_and_rollback(self):
        a = Mock(_task_queue_lock=threading.RLock(), _task_queue_dirty=False)
        a._task_queue_state = {"tasks":[{"status":v} for v in ("failed","running","cancelled","completed")]}
        a._persist_task_queue_safely.return_value = True
        UITasksMixin._clear_finished_tasks(a, only_completed=True)
        self.assertEqual([x["status"] for x in a._task_queue_state["tasks"]], ["failed","running","cancelled"])
        a._persist_task_queue_safely.return_value = False
        UITasksMixin._clear_finished_tasks(a)
        self.assertEqual(len(a._task_queue_state["tasks"]), 3)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.d = Mock()
        self.d.app._active_task_id = "task"
        self.d.app._cancel_event = threading.Event()
        self.rows = [dict(source="Source\nline",translated="Перевод",start=1,end=2)]
        self.done = threading.Event()
        self.result = {}
        self.review = Review(self.d,self.rows,"тест.mp4","en",{"code":"ru"},self.done,self.result,[[]])

    def send(self, action, **kw):
        self.review.apply(dict(action=action,token=self.review.token,**kw))

    def test_review_blocks_empty_and_silent_and_rejects_late_updates(self):
        for text,skip in ((" ",False),("Текст",True)):
            self.send("edit",index=0,text=text,skip=skip)
            self.send("finish")
            self.assertFalse(self.done.is_set())
        self.send("edit",index=0,text="Правка",skip=False)
        self.send("finish")
        self.assertTrue(self.done.is_set())
        self.assertTrue(self.result["segments"][0]["manual"])
        self.assertEqual(self.result["segments"][0]["translated"],"Правка")
        self.assertEqual(self.rows[0]["translated"],"Перевод")
        with self.assertRaises(ValueError):
            self.send("edit",index=0,text="Поздно",skip=False)

    def test_multiline_review_round_trip_and_cancel(self):
        body = review_text.format_translation(self.rows).replace("Перевод","Один\nДва")
        self.send("applyBulk",text=body)
        self.assertEqual(self.review.rows[0]["translated"],"Один\nДва")
        self.d.app._cancel_event.set()
        self.send("finish")
        self.review.end()
        self.assertTrue(self.done.is_set())
        self.assertIsNone(self.result["segments"])
