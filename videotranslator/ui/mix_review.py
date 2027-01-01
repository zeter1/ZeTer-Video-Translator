"""Task-scoped pre-export review shared by the desktop and classic UI."""
from __future__ import annotations

import ctypes
from pathlib import Path
import secrets
import tkinter as tk
from tkinter import ttk

from videotranslator.core.timefmt import fmt_time
from videotranslator.ui.mixer_settings import MIX_DUCK_LABELS


class MixReviewController:
    """Only a successful current mix render may be accepted."""

    def __init__(self, app, session, done, result, playback_format):
        self.app, self.session, self.done, self.result = app, session, done, result
        self.owner = str(app._active_task_id or "")
        self.token = session.task_id
        self.worker = session.worker(self.token)
        self.format = playback_format
        self.ticket = None
        self.ready = None

    def active(self):
        return (not self.done.is_set() and not self.app._closing
                and not self.app._cancel_event.is_set()
                and self.owner == str(self.app._active_task_id or ""))

    def settings(self):
        generation, plan, _ = self.session.snapshot(self.token)
        return dict(generation=generation, keep=plan.keep_original,
                    original=plan.original_volume_pct, voice=plan.voice_volume_pct,
                    duck=plan.requested_ducking, effective=plan.effective_ducking,
                    hasOriginal=plan.audio_stream_index is not None, duration=plan.final_duration)

    def request(self, mode="mix", changes=None):
        if not self.active():
            raise ValueError("inactive mix review")
        if mode not in ("mix", "original", "voice"):
            raise ValueError("invalid monitor mode")
        self.ready = None
        if changes:
            self.session.revise(self.token, **changes)
        self.ticket = self.worker.request(self.token, mode, playback_format=self.format)
        return self.ticket

    def poll(self):
        if not self.active() or self.ticket is None:
            return None
        result = self.worker.poll(self.token, self.ticket)
        if result is None or result is self.ready:
            return None
        self.ready = result
        return result

    def accept(self, ticket):
        result = self.ready
        if (not self.active() or type(ticket) is not int or ticket != self.ticket
                or result is None or result.ticket != ticket or result.mode != "mix"
                or result.error or not result.path):
            raise ValueError("current mix preview is not ready")
        # Never accept a stale generation even when the previous player was ready.
        return self.session.accept(self.token, result.generation)


class DesktopMixReview:
    def __init__(self, desktop, session, done, result):
        self.desktop = desktop
        self.controller = MixReviewController(desktop.app, session, done, result, "m4a")
        self.handle = None
        self.mode = "mix"
        self.request_id = 0
        desktop.media.begin_audio_task(self.controller.token, self.controller.worker.directory)

    def start(self):
        self.request("mix")

    def revoke(self):
        if self.handle:
            self.desktop.media.release_audio(self.controller.token, self.handle)
            self.handle = None

    def request(self, mode, changes=None):
        # JS has already stopped playback. Revoke capability before replacing files.
        self.revoke()
        self.mode = mode
        c = self.controller
        ticket = c.request(mode, changes)
        self.desktop.post("mixState", dict(token=c.token, ticket=ticket,
                          requestId=self.request_id, mode=mode, **c.settings()))

    def apply(self, obj):
        c = self.controller
        if not isinstance(obj, dict) or obj.get("token") != c.token or not c.active():
            raise ValueError("inactive mix command")
        action = obj.get("action")
        if action == "cancel":
            c.app._cancel_event.set()
            self.end()
        elif action == "render":
            request_id = obj.get("requestId")
            if type(request_id) is not int or request_id <= self.request_id:
                raise ValueError("stale render request")
            choices = obj.get("choices")
            if not isinstance(choices, dict) or set(choices) != {"keep", "original", "voice", "duck"}:
                raise ValueError("invalid mix controls")
            changes = dict(keep_original=choices["keep"], original_volume_pct=choices["original"],
                           voice_volume_pct=choices["voice"], requested_ducking=choices["duck"])
            self.request_id = request_id
            try:
                self.request(obj.get("mode"), changes)
            except (ValueError, OSError) as exc:
                c.ready = None
                c.ticket = None
                self.desktop.post("mixError", dict(token=c.token, requestId=self.request_id, message=str(exc)))
        elif action == "accept":
            if not self.handle or obj.get("requestId") != self.request_id:
                raise ValueError("preview playback is not registered")
            plan = c.accept(obj.get("ticket"))
            self.end(plan)
        else:
            raise ValueError("invalid mix action")

    def poll(self):
        c = self.controller
        if not c.active():
            self.end()
            return
        result = c.poll()
        if result is None:
            return
        if result.error:
            self.desktop.post("mixError", dict(token=c.token, requestId=self.request_id, message=result.error))
            return
        try:
            self.handle = self.desktop.media.register_audio(c.token, result.path)
            self.desktop.post("mixReady", dict(token=c.token, ticket=result.ticket,
                              requestId=self.request_id, id=self.handle, mode=result.mode))
        except (ValueError, OSError) as exc:
            c.ready = None
            c.ticket = None
            self.desktop.post("mixError", dict(token=c.token, requestId=self.request_id, message=str(exc)))

    def end(self, plan=None, reopen=False):
        c = self.controller
        self.revoke()
        self.desktop.media.release_audio_task(c.token)
        self.desktop.mix_review = None
        if reopen and c.active():
            try:
                TkMixReview(c.app, c.session, c.done, c.result)
                return
            except Exception as exc:
                c.result["error"] = exc
        c.result["plan"] = plan
        c.done.set()
        self.desktop.post("mixDone", c.token)


class WavePlayer:
    """Windows waveaudio via MCI; playback is seekable and has no extra dependency."""

    def __init__(self):
        self.alias = "vtmix" + secrets.token_hex(8)
        self.opened = False

    def _command(self, command):
        buffer = ctypes.create_unicode_buffer(256)
        code = ctypes.windll.winmm.mciSendStringW(command, buffer, len(buffer), None)
        if code:
            raise OSError("Windows audio playback error " + str(code))
        return buffer.value

    def load(self, path):
        self.close()
        path = str(Path(path).resolve(strict=True))
        if '"' in path or Path(path).suffix.lower() != ".wav":
            raise ValueError("invalid PCM preview path")
        self._command(f'open "{path}" type waveaudio alias {self.alias}')
        self.opened = True
        try:
            self._command(f"set {self.alias} time format milliseconds")
        except Exception:
            self.close()
            raise

    def status(self, name):
        return self._command(f"status {self.alias} {name}") if self.opened else ""

    def toggle(self):
        mode = self.status("mode")
        if mode == "playing":
            self._command(f"pause {self.alias}")
        elif mode == "paused":
            self._command(f"resume {self.alias}")
        elif self.opened:
            if int(self.status("position")) >= int(self.status("length")):
                self._command(f"seek {self.alias} to start")
            self._command(f"play {self.alias}")

    def seek(self, milliseconds):
        if not self.opened:
            return
        playing = self.status("mode") == "playing"
        value = max(0, min(int(self.status("length")), int(milliseconds)))
        self._command(f"seek {self.alias} to {value}")
        if playing:
            self._command(f"play {self.alias}")

    def close(self):
        if self.opened:
            try:
                self._command(f"close {self.alias}")
            finally:
                self.opened = False


class TkMixReview:
    def __init__(self, app, session, done, result):
        self.controller = MixReviewController(app, session, done, result, "wav")
        self.player = WavePlayer()
        self.window = tk.Toplevel(app.root)
        self.window.title("Предпрослушивание аудиомикса")
        self.window.transient(app.root)
        self.window.geometry("590x470")
        self.window.protocol("WM_DELETE_WINDOW", self.end)
        self.closed = False
        self.window.bind("<Destroy>", self.destroyed, add="+")
        self.dragging = False
        c = self.controller
        settings = c.settings()
        self.keep = tk.BooleanVar(self.window, settings["keep"])
        self.original = tk.IntVar(self.window, settings["original"])
        self.voice = tk.IntVar(self.window, settings["voice"])
        duck_key = "legacy" if settings["duck"] is None else ("on" if settings["duck"] else "off")
        self.duck = tk.StringVar(self.window, MIX_DUCK_LABELS[duck_key])
        self.has_original = settings["hasOriginal"]
        self.mode = tk.StringVar(self.window, "mix")
        self.status = tk.StringVar(self.window, "Подготовка аудио…")
        self.clock = tk.StringVar(self.window, "00:00 / " + fmt_time(settings["duration"]))
        body = ttk.Frame(self.window, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Checkbutton(body, text="Сохранить оригинал", variable=self.keep,
                        state="normal" if settings["hasOriginal"] else "disabled",
                        command=self.request).pack(anchor="w")
        for label, variable, lo, hi in (("Оригинал, %", self.original, 0, 100),
                                       ("Перевод, %", self.voice, 50, 150)):
            row = ttk.Frame(body)
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label).pack(side="left")
            spin = ttk.Spinbox(row, from_=lo, to=hi, textvariable=variable, width=6,
                               state="readonly", command=self.request)
            spin.pack(side="right")
            if variable is self.original:
                self.original_spin = spin
        self.duck_combo = ttk.Combobox(body, state="readonly", textvariable=self.duck,
                                      values=list(MIX_DUCK_LABELS.values()))
        self.duck_combo.pack(fill="x")
        self.duck_combo.bind("<<ComboboxSelected>>", lambda _: self.request())
        self.update_original_controls()
        modes = ttk.Frame(body)
        modes.pack(fill="x", pady=8)
        for label, value in (("Микс", "mix"), ("Оригинал", "original"), ("Перевод", "voice")):
            ttk.Radiobutton(modes, text=label, value=value, variable=self.mode,
                            state="disabled" if value == "original" and not self.has_original else "normal",
                            command=self.request).pack(side="left")
        self.seekbar = ttk.Scale(body, from_=0, to=max(1, settings["duration"] * 1000))
        self.seekbar.pack(fill="x")
        self.seekbar.bind("<ButtonPress-1>", lambda _: setattr(self, "dragging", True))
        self.seekbar.bind("<ButtonRelease-1>", self.seek)
        self.seekbar.bind("<KeyRelease>", self.seek)
        ttk.Label(body, textvariable=self.clock).pack(anchor="w")
        self.play = ttk.Button(body, text="Воспроизвести / пауза", command=self.toggle, state="disabled")
        self.play.pack(anchor="w")
        ttk.Label(body, textvariable=self.status, wraplength=500).pack(fill="x", pady=8)
        foot = ttk.Frame(body)
        foot.pack(fill="x", side="bottom")
        ttk.Button(foot, text="Отмена", command=self.end).pack(side="left")
        ttk.Button(foot, text="Обновить", command=self.request).pack(side="left", padx=8)
        self.accept = ttk.Button(foot, text="Собрать видео", style="ZMain.TButton", command=self.finish, state="disabled")
        self.accept.pack(side="right")
        from .surfaces import style_monitor
        style_monitor(self.window, app.root)
        self.window.grab_set()
        try:
            c.request("mix")
            self.tick()
        except Exception as exc:
            c.result["error"] = exc
            self.end()
            raise

    def update_original_controls(self):
        state = "readonly" if self.has_original and self.keep.get() else "disabled"
        self.original_spin.configure(state=state)
        self.duck_combo.configure(state=state)

    def request(self):
        try:
            self.update_original_controls()
            self.accept.configure(state="disabled")
            self.play.configure(state="disabled")
            self.player.close()
            self.controller.request(self.mode.get(), dict(
                keep_original=self.keep.get(), original_volume_pct=self.original.get(),
                voice_volume_pct=self.voice.get(), requested_ducking=(
                    None if self.duck.get() == MIX_DUCK_LABELS["legacy"] else
                    self.duck.get() == MIX_DUCK_LABELS["on"])))
            self.status.set("Подготовка аудио…")
            self.seekbar.set(0)
        except Exception as exc:
            self.status.set(str(exc))

    def tick(self):
        if self.closed:
            return
        c = self.controller
        if not c.active():
            self.end()
            return
        try:
            result = c.poll()
            if result is not None:
                if result.error:
                    self.status.set(result.error)
                else:
                    self.player.load(result.path)
                    self.status.set("Готово")
                    self.play.configure(state="normal")
                    if result.mode == "mix":
                        self.accept.configure(state="normal")
            if self.player.opened:
                position, duration = int(self.player.status("position")), int(self.player.status("length"))
                if not self.dragging:
                    self.seekbar.set(position)
                self.clock.set(fmt_time(position / 1000) + " / " + fmt_time(duration / 1000))
        except Exception as exc:
            self.status.set(str(exc))
            self.accept.configure(state="disabled")
            self.play.configure(state="disabled")
            try:
                self.player.close()
            except OSError:
                pass
        self.window.after(120, self.tick)

    def toggle(self):
        try:
            self.player.toggle()
        except OSError as exc:
            self.status.set(str(exc))

    def seek(self, event=None):
        self.dragging = False
        try:
            self.player.seek(self.seekbar.get())
        except OSError as exc:
            self.status.set(str(exc))

    def finish(self):
        try:
            if self.player.opened:
                self.end(self.controller.accept(self.controller.ticket))
        except (ValueError, OSError) as exc:
            self.status.set(str(exc))

    def destroyed(self, event):
        if event.widget is self.window and not self.closed:
            self.end(destroy=False)

    def end(self, plan=None, destroy=True):
        if self.closed:
            return
        if plan is None and self.controller.active():
            self.controller.app._cancel_event.set()
        self.closed = True
        try:
            self.player.close()
        except OSError as exc:
            self.controller.result["error"] = exc
            plan = None
        finally:
            self.controller.result["plan"] = plan
            self.controller.done.set()
            if destroy:
                self.window.destroy()
