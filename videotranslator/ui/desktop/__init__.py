"""Main-thread bindings for the local Windows front end."""
from __future__ import annotations

from collections import deque
from datetime import datetime
import os
import time
import secrets

from videotranslator.core.paths import get_translated_texts_dir
from videotranslator.ui.task_details import build_task_details_snapshot
from videotranslator.core.diagnostics import redact_diagnostic_text
from videotranslator.tts.pronunciation import parse_pronunciation, russian_speech
from ..app_updates import check_for_updates, open_releases
from .host import Window
from .preview import Media
from .review import Review
from videotranslator.ui.mix_review import DesktopMixReview
from .options import Samples, model_action, read_catalog, read_form, set_option

# The renderer cannot supply arbitrary paths, schemes or shell commands.
LINKS = {
    "mailto:zeter11@gmail.com",
    "https://t.me/zeter1",
    "https://t.me/zeterchat",
    "https://dkoles.com/",
    "https://www.linkedin.com/in/zeter/",
    "https://www.facebook.com/zeter1",
    "https://vk.ru/zeter1",
    "https://www.instagram.com/zeter1992/",
    "https://tenchat.ru/zeter",
    "https://x.com/zeter1",
    "https://www.threads.com/@zeter1992",
    "https://ok.ru/zeter1",
    "https://github.com/zeter1"
}


def open_dir(path):
    if not path or not os.path.isabs(path) or not os.path.isdir(path):
        raise ValueError("directory")
    os.startfile(os.path.abspath(path))


class Desktop(Window, Samples):
    scripts = ("ui", "main", "media", "captions", "home", "queue", "editor", "library", "models", "more", "exchange", "events")

    def __init__(self, app):
        self.media = Media()
        self.review = None
        self.mix_review = None
        self.queue_dirty = self.models_dirty = self.files_dirty = True
        self.events = deque(maxlen=2000)
        self.notices = deque(maxlen=60)
        self.notice_actions = {}
        self.sent_status = self.last_form = None
        self.next_sync = 0
        self.files = []
        self.task_paths = set()
        self.pending_logs = []
        self.launched = False
        super().__init__(app)

    def stop_previews(self):
        self.stop_audio()
        self.media.close()

    def preview_running(self):
        thread = self.media.thread
        return bool((thread and thread.is_alive()) or (self.audio and self.audio[0].empty()))

    def shutdown(self, reopen):
        if getattr(self, "mix_review", None):
            self.mix_review.end(reopen=reopen)
        self.stop_previews()
        if self.review:
            self.review.end(reopen=reopen)

    def begin_mix_review(self, session, done, result):
        if self.review or self.mix_review:
            raise ValueError("another review is active")
        review = DesktopMixReview(self, session, done, result)
        self.mix_review = review
        try:
            review.start()
        except Exception as exc:
            result["error"] = exc
            review.end()
            raise

    def begin_review(self, *args):
        self.review = Review(self, *args)
        self.review.send()
        self.queue_dirty = True

    def record(self, text, task_id):
        message = redact_diagnostic_text(text)
        level = "error" if any(k in text.lower() for k in ("❌", "ошиб", "traceback")) else (
            "warn" if "⚠" in text else "good" if "✅" in text else "info")
        item = [datetime.now().strftime("%H:%M:%S"), level, message, task_id or ""]
        self.events.append(item)
        self.pending_logs.append(item)

    def notify(self, title, message, output_dir, kind, action):
        key = secrets.token_hex(12)
        notice = [title, message, datetime.now().strftime("%H:%M"), output_dir, key, kind,
                  action[0] if action else ""]
        if len(self.notices) == self.notices.maxlen:
            self.notice_actions.pop(self.notices[-1][4], None)
        self.notices.appendleft(notice)
        if action:
            caption, callback = action
            def accept():
                if not notice[6] or self.closed or self.app._closing:
                    return
                if kind == "update":
                    callback()  # The release link stays available in the notification history.
                    return
                notice[6] = ""
                self.notice_actions.pop(key, None)
                callback()
                self.post("notices", list(self.notices))
            self.notice_actions[key] = accept
            action = (caption, accept)
        self.post("notices", list(self.notices))
        return key, action

    def notice_action(self, command, key):
        item = next((n for n in self.notices if n[4] == key), None)
        if not item:
            return
        if command == "noticeDir":
            open_dir(item[3])
        elif command == "dismiss":
            self.notices.remove(item)
            self.notice_actions.pop(key, None)
            self.post("notices", list(self.notices))
        elif command == "acceptNotice" and key in self.notice_actions:
            self.notice_actions[key]()
            group = getattr(self.root, "_translation_notifications", None)
            if group:
                for card, _, _ in group.cards:
                    if card.notice_id == key:
                        group.dismiss(card)
                        break

    def status(self):
        a = self.app
        return dict(running=a._processing, cancel=a._processing and a._cancel_event.is_set(),
                    blocked=a.btn_start.instate(["disabled"]),
                    busy=bool(getattr(a, "_model_action_running", False) or getattr(a, "_asr_installing", False)),
                    model=str(a.lbl_model_action.cget("text")),
                    planned=[p[0] for p in getattr(a, "_requested_model_installs", [])],
                    message=str(a.lbl_tasks_status.cget("text")),
                    checkingRelease=getattr(a, "_checking_release", False),
                    releaseStatus=getattr(a, "_release_status", ""),
                    saveError=bool(getattr(a, "_settings_failed", False)))

    def form(self):
        self.last_form = read_form(self.app)
        self.post("form", self.last_form)

    def sources(self):
        self.files_dirty = False
        new = list(self.app.video_files)
        for path in set(self.files).difference(new):
            if path not in self.task_paths and (not self.review or self.review.path != path):
                self.media.release(path)
        # Re-adding a replaced input needs a new handle even if an old task references its path.
        for path in set(new).difference(self.files).intersection(self.task_paths):
            if not self.review or self.review.path != path:
                self.media.release(path)
                self.queue_dirty = True
        self.files = new
        return [dict(id=self.media.identify(path), name=os.path.basename(path), path=path)
                for path in self.files]

    def tasks(self):
        self.queue_dirty = False
        a = self.app
        with a._task_queue_lock:
            snapshots = [build_task_details_snapshot(t) for t in a._task_queue_state.get("tasks", [])]
        paths = {r[k] for t in snapshots for r in t["rows"] for k in ("input_path", "output_path") if r[k]}
        for path in self.task_paths.difference(paths, self.app.video_files):
            if not self.review or self.review.path != path:
                self.media.release(path)
        self.task_paths = paths
        for task in snapshots:
            for row in task["rows"]:
                row["id"] = self.media.identify(row["input_path"])
                row["out"] = self.media.identify(row["output_path"]) if row["status"] == "succeeded" else ""
        return snapshots

    def sync(self):
        if self.app.var_auto_ru.get() is True:
            set_option(self.app, ["auto", False])
        self.last_form = read_form(self.app)
        self.sent_status = self.status()
        self.models_dirty = False
        self.pending_logs.clear()
        self.post("state", dict(form=self.last_form, status=self.sent_status, catalog=read_catalog(self.app),
                  files=self.sources(), tasks=self.tasks(), logs=list(self.events), notices=list(self.notices)))
        if self.review:
            self.review.send()

    def poll(self):
        a = self.app
        if self.review and a._cancel_event.is_set():
            self.review.end()
        if getattr(self, "mix_review", None):
            self.mix_review.poll()
        self.sample_tick()
        for key, data in self.media.collect():
            self.post("clip", [key, data])
        if self.files_dirty:
            self.post("files", self.sources())
            self.form()
        now = time.monotonic()
        if now < self.next_sync:
            return
        self.next_sync = now + .16
        status = self.status()
        if status != self.sent_status:
            self.sent_status = status
            self.post("status", status)
        if self.models_dirty:
            self.models_dirty = False
            self.post("catalog", read_catalog(a))
        if self.queue_dirty:
            self.post("tasks", self.tasks())
        if self.pending_logs:
            self.post("logs", self.pending_logs[-2000:])
            self.pending_logs.clear()

    def task_action(self, data):
        if isinstance(data, list) and len(data) == 6 and data[0] == "switchVoice":
            _, key, status, index, voice, mode = data
            if self.app._switch_task_voice(key, index, voice, mode, expected_status=status):
                self.post("note", "Смена голоса сохранена. Озвучка продолжится.")
            else:
                self.post("note", "Смена голоса не выполнена: проверьте состояние задачи и выбранную модель.")
            self.queue_dirty = True
            return
        op, key, status = data
        a = self.app
        task = a._task_snapshot(key)
        if not task or task["status"] != status:
            self.queue_dirty = True
            self.post("note", "Состояние задания изменилось. Проверьте очередь.")
            return
        if op == "folder":
            open_dir(task["batch_state"]["output_dir"])
        elif op == "details":
            a._open_task_details(key)
        elif op == "cancel" and key == a._active_task_id and status == "running":
            a.cancel()
        elif op == "pauseEdge" and status == "waiting_edge_tts":
            a._pause_edge_waiting_task(key)
        elif op in ("retry", "remove") and status != "running" and a.tasks_tree.exists(key):
            a.tasks_tree.selection_set(key)
            if op == "retry":
                a._retry_selected_task()
            else:
                a._remove_selected_task()
        else:
            raise ValueError("task action")

    def launch(self):
        a = self.app
        if not a.video_files or self.launched:
            return
        self.launched = True
        try:
            with a._task_queue_lock:
                ids = {x["task_id"] for x in a._task_queue_state["tasks"]}
            if a.var_auto_ru.get() is True:
                set_option(a, ["auto", False])
            a.start()
            with a._task_queue_lock:
                saved = any(x["task_id"] not in ids for x in a._task_queue_state["tasks"])
            if saved:
                a.clear_all()
                self.post("tasks", self.tasks())
                self.post("queued")
            self.form()
        finally:
            self.launched = False

    def on_command(self, command, obj):
        a = self.app
        if command == "pick":
            a.add_files()
        elif command == "remove":
            path = self.media.by_id.get(obj)
            if path in a.video_files:
                a.listbox.selection_clear(0, "end")
                a.listbox.selection_set(a.video_files.index(path))
                a.remove_selected()
        elif command == "clear":
            a.clear_all()
        elif command == "folder":
            a._choose_output_folder()
            self.form()
        elif command == "option":
            if obj[0] == "pron":
                try:
                    parse_pronunciation(obj[1])
                except ValueError as exc:
                    self.post("pronError", str(exc))
                    return
            set_option(a, obj)
            if obj[0] != "subtitles":
                self.form()
        elif command == "say" and isinstance(obj, str) and len(obj) <= 400:
            self.post("say", russian_speech(obj, a.pronunciation))
        elif command in ("preview", "player"):
            self.media.request(obj, player=command == "player")
        elif command == "subtitles":
            open_dir(str(get_translated_texts_dir()))
        elif command == "removeSpeech":
            if isinstance(obj, str) and obj in ("base", "small", "tiny"):
                a._model_action("remove", speech_key=obj)
        elif command == "storageInfo" and obj is None:
            # No path or shell operation is accepted from the renderer.
            from ..storage_info import show
            show(a)
        elif command == "speechModels":
            from ..speech_models import MODELS, show
            show(a, obj if isinstance(obj, str) and obj in MODELS else None)
        elif command == "exchange":
            panel = getattr(a, "_qwen", None)
            if panel and panel.win.winfo_exists():
                panel.command(obj)
        elif command == "qwen":
            from ..qwen import show
            panel = show(a)
            if panel and isinstance(obj, list) and len(obj)==2 and type(obj[1]) is int:
                task = a._task_snapshot(obj[0])
                rows = (task or {}).get("batch_state", {}).get("files", [])
                if (0 <= obj[1] < len(rows) and rows[obj[1]].get("external_job")
                        and rows[obj[1]].get("status") == "succeeded"):
                    panel.replay_source = (obj[0], obj[1], rows[obj[1]]["external_job"])
                    panel.history = True
                    panel.requested = [rows[obj[1]]["external_job"]]
                    panel.buttons["Показать завершённые"].configure(text="Показать активные")
        elif command == "pickFolder":
            a.add_files(folder=True)
        elif command == "launch":
            self.launch()
        elif command == "task":
            self.task_action(obj)
        elif command == "resume":
            a._schedule_task_dispatch(10)
        elif command == "history" and obj in ("completed", "all"):
            a._clear_finished_tasks(only_completed=obj=="completed")
        elif command == "review" and self.review:
            self.review.apply(obj)
        elif command == "mixReview" and self.mix_review:
            self.mix_review.apply(obj)
        elif command == "model":
            model_action(a, obj)
            self.models_dirty = True
        elif command == "scan" and not a._processing and not getattr(a, "_model_action_running", False):
            a.schedule_model_maintenance(manual=True)
        elif command == "checkRelease":
            check_for_updates(a, manual=True)
        elif command == "releases":
            open_releases(self.root)
        elif command == "refresh":
            a.refresh_ai_models()
        elif command == "sample":
            self.play_audio(obj)
        elif command == "stop":
            self.stop_audio()
        elif command == "exportDiagnostics":
            if obj is None:
                a._export_diagnostics()
            elif isinstance(obj, str) and 0 < len(obj) <= 256:
                a._export_diagnostics(task_id=obj)
        elif command == "clearLog":
            a._clear_log()
            self.events.clear()
            self.pending_logs.clear()
            self.post("cleared")
        elif command == "read":
            self.notices.clear()
            self.notice_actions.clear()
            self.post("notices", [])
        elif command in ("noticeDir", "dismiss", "acceptNotice"):
            self.notice_action(command, obj)
        elif command == "link" and obj in LINKS:
            os.startfile(obj)
        else:
            raise ValueError("action")
