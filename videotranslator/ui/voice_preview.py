"""Russian speech samples. The Tk thread only reads controls and polls results."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import queue
import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, ttk
import wave

from videotranslator.config import get_voice_options
from videotranslator.core.cancel import CancelledError
from videotranslator.media.audio import master_voice_audio, time_stretch_audio
from videotranslator.media.process import find_ffmpeg
from videotranslator.sync.pause import normalize_tts_text
from videotranslator.tts.pronunciation import parse_pronunciation, russian_speech


_MODES = {"Автоматически, с резервным голосом": "auto",
          "Только выбранный Edge": "edge",
          "Только выбранный Piper": "piper"}
_playing = threading.Lock()


def render_sample(directory, text, engine, voice, settings, speed, stop, *, _qwen_candidate=None):
    """Publish a persisted-reference preview only while its current grant is valid."""
    grant = _qwen_candidate.get("reference_grant") if _qwen_candidate is not None else None
    if grant is None and not (_qwen_candidate or {}).get("source_tree_sha256"):
        return _render_sample(directory, text, engine, voice, settings, speed, stop,
                              _qwen_candidate=_qwen_candidate)
    from videotranslator.tts.local_contract import LocalTTSError
    from videotranslator.tts.reference_rights import _check_reference_grant
    from videotranslator.tts.qwen_runtime import _verify_qwen_cache_trust, _verify_qwen_source
    context = _qwen_candidate
    manager, request = context["manager"], context["request"]
    try:
        _check_reference_grant(grant, manager, request)
        with tempfile.TemporaryDirectory(prefix=".qwen-preview-", dir=directory) as folder:
            candidate = _render_sample(folder, text, engine, voice, settings, speed, stop,
                                       _qwen_candidate=context)
            with manager._exclusive_model_operation():
                _verify_qwen_source(context["source_root"], context.get("source_tree_sha256"), stop.is_set)
                _verify_qwen_cache_trust(request, manager, context["reference_path"],
                                         context["runtime_root"], context["runtime_pin"],
                                         Path(folder), stop.is_set)
                _check_reference_grant(grant, manager, request)
                if stop.is_set():
                    raise CancelledError()
                output = Path(directory) / "sample.wav"
                os.replace(candidate, output)
                return str(output)
    except LocalTTSError as exc:
        if exc.code == "CANCELLED":
            raise CancelledError() from None
        raise


def _render_sample(directory, text, engine, voice, settings, speed, stop, *, _qwen_candidate=None):
    """No fallback or model download. Private Qwen context is trusted test code only.

    Never derive the context from settings, GUI messages or user-supplied runtime pins.
    """
    raw = Path(directory) / "speech.wav"
    if stop.is_set():
        raise CancelledError()
    if engine == "piper":
        from videotranslator.models.manager_v8 import RuntimeModelManager
        from videotranslator.tts.piper import PiperVoice
        models = dict(RuntimeModelManager().installed_piper_voices(voice, language="ru"))
        if voice not in models:
            raise FileNotFoundError("Piper")
        PiperVoice().synthesize(text, models[voice], raw)
    elif engine == "silero":
        import sys
        from videotranslator.models.manager_v8 import RuntimeModelManager
        from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest
        from videotranslator.tts.local_worker import synthesize_silero_worker

        if settings.get("silero_license_accepted") is not True:
            raise LocalTTSError("LICENSE_REQUIRED", "Необходимо принять условия Silero")
        if getattr(sys, "frozen", False):
            raise LocalTTSError("RUNTIME_MISSING", "Silero пока не проверен в EXE")
        if not isinstance(text, str) or not text.strip() or len(text) > 400:
            raise ValueError("Введите от 1 до 400 знаков для прослушивания.")
        try:
            model, record = RuntimeModelManager().resolve_installed_silero(
                voice, license_accepted=True, cancelled=stop.is_set)
            request = LocalTTSRequest(text, "ru", "silero", voice, record.sha256,
                                      "v5_6_ru", license_accepted=True, device="cpu")
            synthesize_silero_worker(request, model, raw, timeout=120, cancelled=stop.is_set)
        except LocalTTSError as exc:
            if exc.code == "CANCELLED":
                raise CancelledError() from None
            raise
    elif engine in ("qwen_custom", "qwen_base"):
        from videotranslator.tts.local_contract import LocalTTSError
        from videotranslator.tts.qwen_runtime import _validate_qwen_request, synthesize_qwen_external
        if _qwen_candidate is None:
            raise LocalTTSError("RUNTIME_MISSING", "Qwen пока не принят для публичного использования")
        if not isinstance(text, str) or not text.strip() or len(text) > 400:
            raise ValueError("Введите от 1 до 400 знаков для прослушивания.")
        request = _qwen_candidate["request"]
        reference = _qwen_candidate["reference_path"]
        import unicodedata
        if (request.engine != engine or request.voice != voice or
                request.normalized_text != unicodedata.normalize("NFC", text.strip())):
            raise LocalTTSError("UNSUPPORTED", "Запрос не соответствует образцу Qwen")
        try:
            _validate_qwen_request(request, reference)
            synthesize_qwen_external(request, _qwen_candidate["manager"], reference, raw,
                                     runtime_root=_qwen_candidate["runtime_root"],
                                     runtime_pin=_qwen_candidate["runtime_pin"],
                                     source_root=_qwen_candidate["source_root"],
                                     timeout=600, cancelled=stop.is_set,
                                     **({"source_tree_sha256": _qwen_candidate["source_tree_sha256"]} if _qwen_candidate.get("source_tree_sha256") else {}),
                                     **({"reference_grant": _qwen_candidate["reference_grant"]}
                                        if _qwen_candidate.get("reference_grant") is not None else {}))
        except LocalTTSError as exc:
            if exc.code == "CANCELLED":
                raise CancelledError() from None
            raise
    elif engine == "edge" and voice.startswith("ru-"):
        import edge_tts
        raw = raw.with_suffix(".mp3")
        async def generate():
            await asyncio.wait_for(edge_tts.Communicate(text, voice).save(str(raw)), timeout=18)
        asyncio.run(generate())
    else:
        from videotranslator.tts.local_contract import RETIRED_TTS_MODE, RETIRED_TTS_MESSAGE
        if engine == RETIRED_TTS_MODE:
            raise ValueError(RETIRED_TTS_MESSAGE)
        raise ValueError("Не выбран русский голос")
    if stop.is_set():
        raise CancelledError()
    ffmpeg = find_ffmpeg()
    if speed > 1:
        fast = Path(directory) / "fast.wav"
        ok, _ = time_stretch_audio(ffmpeg, str(raw), str(fast), speed, cancel_event=stop, timeout=20)
        if not ok:
            raise RuntimeError("tempo")
        raw = fast
    output = str(Path(directory) / "sample.wav")
    if master_voice_audio(ffmpeg, str(raw), output, cancel_event=stop, timeout=20,
                          audio_settings=settings) != output:
        raise RuntimeError("master")
    return output


def _play(reply, stop, *params):
    if not _playing.acquire(blocking=False):
        reply.put("Дождитесь окончания другого образца.")
        return
    try:
        import winsound
        with tempfile.TemporaryDirectory(prefix="vt_sample_") as folder:
            audio = render_sample(folder, *params, stop)
            with wave.open(audio, "rb") as wav:
                seconds = wav.getnframes() / wav.getframerate()
            if not stop.is_set():
                winsound.PlaySound(audio, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                try:
                    stop.wait(seconds + .25)
                finally:
                    winsound.PlaySound(None, 0)
        reply.put("Остановлено" if stop.is_set() else "Готово")
    except CancelledError:
        reply.put("Остановлено")
    except Exception as exc:
        hint = {"piper": "Проверьте установку голоса Piper",
                "silero": "Проверьте установку и условия Silero"}.get(params[1], "Проверьте доступ к Edge")
        reply.put(f"{hint} и звук ({type(exc).__name__})")
    finally:
        _playing.release()


def preview_bar(parent, text_fn, edge, settings_fn, speed_fn=lambda: 1.0):
    frame = ttk.Frame(parent)
    status = ttk.Label(frame, wraplength=480)
    status.grid(row=1, column=0, columnspan=4, sticky="w")
    pending = None
    stop = threading.Event()
    reply = queue.SimpleQueue()

    def poll():
        nonlocal pending
        pending = None
        try:
            status.config(text=reply.get_nowait())
        except queue.Empty:
            pending = frame.after(100, poll)
            return
        local_btn.config(state="normal")
        online_btn.config(state="normal" if edge.startswith("ru-") else "disabled")
        cancel.config(state="disabled")

    def start(engine):
        nonlocal pending
        if pending is not None:
            return
        try:
            settings = dict(settings_fn())
            text = normalize_tts_text(russian_speech(text_fn().strip(), settings.get("pronunciation", "")))
            if not text or len(text) > 400:
                raise ValueError("Введите от 1 до 400 знаков для прослушивания.")
            speed = float(speed_fn())
        except ValueError as exc:
            status.config(text=str(exc))
            return
        voice = edge if engine == "edge" else settings.get("preferred_piper_voice", "piper-dmitri-ru")
        stop.clear()
        status.config(text=f"Прослушивание · {voice}")
        local_btn.config(state="disabled")
        online_btn.config(state="disabled")
        cancel.config(state="normal")
        threading.Thread(target=_play, args=(reply, stop, text, engine, voice, settings, speed),
                         daemon=True, name="tts-preview").start()
        pending = frame.after(100, poll)

    def close(event):
        if event.widget is frame:
            stop.set()
            if pending is not None:
                frame.after_cancel(pending)

    local_btn = ttk.Button(frame, text="Слушать Piper", command=lambda: start("piper"))
    online_btn = ttk.Button(frame, text="Отправить в Edge и слушать", command=lambda: start("edge"),
                            state="normal" if edge.startswith("ru-") else "disabled")
    cancel = ttk.Button(frame, text="Стоп", state="disabled", command=stop.set)
    local_btn.grid(row=0, column=0)
    online_btn.grid(row=0, column=1, padx=6)
    cancel.grid(row=0, column=2)
    frame.bind("<Destroy>", close, add="+")
    return frame


def voice_dialog(app):
    edge = get_voice_options(app.combo_language.get()).get(app.combo_voice.get(), "")
    dialog = tk.Toplevel(app.root)
    dialog.title("Русская озвучка")
    dialog.transient(app.root)
    dialog.minsize(510, 420)
    panel = ttk.Frame(dialog, padding=14)
    panel.pack(fill="both", expand=True)
    ttk.Label(panel, text="Голос для новых заданий", font=("Segoe UI", 11, "bold")).pack(anchor="w")
    mode = ttk.Combobox(panel, state="readonly", values=list(_MODES))
    mode.pack(fill="x", pady=6)
    current_mode = getattr(app, "voice_mode", "auto")
    if current_mode in _MODES.values():
        mode.current(list(_MODES.values()).index(current_mode))
    else:
        mode.set("Сохранённый движок недоступен — выберите другой")
    ttk.Label(panel, text="При автоматическом переводе программа сначала проверяет установленный Piper. "
              "В режиме «Только» при недоступности голоса обработка остановится. "
              "Готовые реплики сохранятся. Выбор не меняет задания в очереди.",
              wraplength=480).pack(anchor="w")
    ttk.Label(panel, text="Произношение · по одной строке, например  CRM = си эр эм").pack(anchor="w", pady=(14, 3))
    words = tk.Text(panel, height=5, width=62, wrap="word", undo=True)
    words.insert("1.0", getattr(app, "pronunciation", ""))
    words.pack(fill="both", expand=True)
    ttk.Label(panel, text="Пример для сравнения · Edge работает онлайн, Piper на компьютере").pack(
        anchor="w", pady=(12, 4))
    sample = tk.Text(panel, height=3, width=62, wrap="word", undo=True)
    sample.insert("1.0", "Сравните KPI двух кампаний. Бюджет — 20–30 долларов, рост — 15%.")
    sample.pack(fill="x")
    speed = ttk.Combobox(panel, values=["1.00", "1.15", "1.20", "1.25"], width=6, state="readonly")
    speed.current(0)
    ttk.Label(panel, text="Темп образца").pack(anchor="w", pady=(6, 2))
    speed.pack(anchor="w")

    def options():
        custom = words.get("1.0", "end-1c").strip()
        parse_pronunciation(custom)
        return {**app._get_audio_settings(), "pronunciation": custom}

    def save():
        try:
            app.pronunciation = options()["pronunciation"]
        except ValueError as exc:
            messagebox.showwarning("Проверьте словарь", str(exc), parent=dialog)
            return
        if mode.get() in _MODES:
            app.voice_mode = _MODES[mode.get()]
        app.save_settings()
        dialog.destroy()

    preview_bar(panel, lambda: sample.get("1.0", "end-1c"), edge, options, speed.get).pack(anchor="w", pady=8)
    ttk.Button(panel, text="Сохранить", command=save).pack(side="right")
    ttk.Button(panel, text="Отмена", command=dialog.destroy).pack(side="right", padx=8)
    dialog.grab_set()
