"""Separate local translator/voice management tab for Hybrid AI v9."""
from __future__ import annotations

import threading
import traceback
import time
from videotranslator.core.diagnostics import classify_exception, compact_exception, exception_chain, redact_diagnostic_text
import re
from videotranslator.ui.notifications import show_topmost_notification
import sys
import tkinter as tk
from tkinter import ttk
from videotranslator.ui import dialogs as messagebox

from videotranslator.models.catalog import get_catalog, voice_choices
from videotranslator.models.manager_v8 import RuntimeModelManager


def _bind_translation_quality_controls(app, profile_button, consent):
    """Keep Tk and desktop mode changes on the same variable trace."""
    def update_quality_controls(*_):
        mode = app.var_translation_quality.get()
        profile_button.configure(state="disabled" if mode == "fast" else "normal")
        consent.configure(state="normal" if mode == "smart" else "disabled")
        if mode != "smart":
            app.var_translation_context_online_consent.set(False)
    app.var_translation_quality.trace_add("write", update_quality_controls)
    update_quality_controls()


class UIModelsMixin:
    def _suggest_model(self, model_id, language=""):
        """Only catalog entries or a detected language code may be installed."""
        if self._closing:
            return
        if getattr(self, "_external_only", False) and (model_id == "argos-route" or any(
                m["id"] == model_id and m["type"] == "translation" for m in get_catalog())):
            return
        key = (model_id, language)
        offered = self.__dict__.setdefault("_model_offers", set())
        if key in offered:
            return
        catalog = {row["id"]: row for row in get_catalog()}
        if model_id == "argos-route" and re.fullmatch("[a-z]{2,3}", language) and language != "ru":
            title = f"Локальный перевод {language.upper()} → RU"
            note = ("Argos проверит доступный языковой пакет, при необходимости через английский. "
                    "Размер заранее неизвестен. Возможна загрузка нескольких пакетов и зависимостей.")
        elif model_id in catalog and not language:
            row = catalog[model_id]
            title = row["name"]
            if row["type"] in ("voice", "voice_engine"):
                reason = "Локальный голос пригодится при недоступности сетевой озвучки."
            elif row.get("engine") == "argos":
                reason = "Резервный переводчик сможет проверить сомнительные места без сети."
            else:
                reason = "Дополнительная модель для перевода английской речи на русский на компьютере."
            note = reason + " " + (row.get("size_note") or f"Загрузка около {row['size_download_mb']:g} МБ.")
        else:
            return
        offered.add(key)
        def accept():
            if self._closing:
                return
            pending = self.__dict__.setdefault("_requested_model_installs", [])
            if key not in pending:
                pending.append(key)
            self.lbl_model_action.config(text="Установка запланирована на ближайший перерыв между заданиями.")
            self._log(f"   После текущего задания будет установлен компонент — {title}")
            if not self._processing:
                self._schedule_task_dispatch(10)

        show_topmost_notification(self.root, title, note + "\nТекущий перевод продолжится. "
            "Установка начнётся, когда переводчик освободится.",
            action=("Установить после задания", accept))

    def _start_requested_install(self):
        pending = getattr(self, "_requested_model_installs", [])
        if not pending or self._closing or self._processing or getattr(self, "_model_action_running", False):
            return False
        model_id, language = pending.pop(0)
        self._model_action("install", approved=(model_id, language))
        return True

    def _build_ai_models_panel(self, parent):
        self.runtime_model_manager = RuntimeModelManager()
        self._external_only = True
        self._model_updates = {}
        self._asr_updates = {}

        intro = ttk.LabelFrame(parent, text="Локальное распознавание и озвучка", padding=10)
        intro.pack(fill="x", padx=10, pady=(10, 5))
        ttk.Label(
            intro,
            text=(
                "Речь распознаётся на компьютере. Для перевода откройте «Перевод с ИИ». "
                "Вручную загрузите текст задания в чат и верните ответ в программу."
            ),
            wraplength=720,
            foreground="#1565c0",
        ).pack(anchor="w")
        if getattr(sys, "frozen", False):
            ttk.Label(
                intro,
                text=(
                    "EXE-режим: Python-движки должны быть встроены при сборке. "
                    "Из этой вкладки после этого устанавливаются/обновляются движок и голоса."
                ),
                wraplength=720,
                foreground="#6a1b9a",
            ).pack(anchor="w", pady=(4, 0))

        self.var_hybrid_local_first = tk.BooleanVar(value=True)
        self.var_translation_quality = tk.StringVar(value="fast")
        self.var_translation_profile = tk.StringVar(value="auto")
        self.var_translation_context_online_consent = tk.BooleanVar(value=False)
        self.var_auto_install_argos = tk.BooleanVar(value=True)
        self.var_local_piper_fallback = tk.BooleanVar(value=True)
        self.var_auto_update_local_ai = tk.BooleanVar(value=True)
        options = ttk.Frame(intro)
        options.pack(fill="x", pady=(8, 0))
        from .speech_models import show
        ttk.Button(options, text="Распознавание речи · Whisper и TinyASR",
                   command=lambda: show(self)).pack(anchor="w", pady=4)
        ttk.Checkbutton(
            options,
            text="При запуске проверять версию программы на GitHub, модели и голоса",
            variable=self.var_auto_update_local_ai,
            command=self.save_settings,
        ).pack(anchor="w")
        ttk.Label(
            options,
            text=f"Постоянное хранилище: {self.runtime_model_manager.root}",
            wraplength=720,
            foreground="#555",
        ).pack(anchor="w", pady=(3, 0))

        voice_row = ttk.Frame(intro)
        voice_row.pack(fill="x", pady=(6, 0))
        ttk.Label(voice_row, text="Предпочитаемый локальный голос:").pack(side="left")
        self._piper_voice_label_to_id = {
            label: key for row in get_catalog() for key, label in voice_choices(row).items()
        }
        self.combo_local_voice = ttk.Combobox(
            voice_row, values=list(self._piper_voice_label_to_id), state="readonly", width=42
        )
        if self._piper_voice_label_to_id:
            self.combo_local_voice.current(0)
        self.combo_local_voice.pack(side="left", padx=8)
        def choose_local(_event):
            self.voice_mode = "piper"
            self.save_settings()
        self.combo_local_voice.bind("<<ComboboxSelected>>", choose_local)
        from videotranslator.ui.voice_preview import voice_dialog
        ttk.Button(voice_row, text="Голос и произношение…",
                   command=lambda: voice_dialog(self)).pack(side="left")

        table_frame = ttk.LabelFrame(parent, text="Каталог — размер показывается до установки", padding=8)
        table_frame.pack(fill="both", expand=True, padx=10, pady=5)
        columns = ("name", "type", "quality", "download", "disk", "status", "license")
        self.ai_models_tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=11)
        headings = {
            "name": "Модель / голос",
            "type": "Тип",
            "quality": "Назначение",
            "download": "Загрузка",
            "disk": "На диске",
            "status": "Состояние",
            "license": "Лицензия / примечание",
        }
        widths = {"name": 230, "type": 105, "quality": 150, "download": 80, "disk": 80, "status": 110, "license": 260}
        for key in columns:
            self.ai_models_tree.heading(key, text=headings[key])
            self.ai_models_tree.column(key, width=widths[key], minwidth=65, stretch=key in {"name", "quality", "license"})
        scroll_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.ai_models_tree.yview)
        scroll_x = ttk.Scrollbar(table_frame, orient="horizontal", command=self.ai_models_tree.xview)
        self.ai_models_tree.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        self.ai_models_tree.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        controls = ttk.Frame(parent)
        controls.pack(fill="x", padx=10, pady=(3, 5))
        self.btn_model_install = ttk.Button(controls, text="Установить", command=lambda: self._model_action("install"))
        self.btn_model_remove = ttk.Button(controls, text="Удалить", command=lambda: self._model_action("remove"))
        self.btn_model_verify = ttk.Button(controls, text="Проверить", command=lambda: self._model_action("verify"))
        self.btn_model_update = ttk.Button(controls, text="Обновить", command=lambda: self._model_action("update"))
        self.btn_model_refresh = ttk.Button(controls, text="Обновить список", command=self.refresh_ai_models)
        for button in (self.btn_model_install, self.btn_model_remove, self.btn_model_verify, self.btn_model_update):
            button.pack(side="left", padx=(0, 5))
        self.btn_model_refresh.pack(side="right")

        self.lbl_model_action = ttk.Label(parent, text="Готово. Ничего не скачивается без команды пользователя.", foreground="#555")
        self.lbl_model_action.pack(fill="x", padx=12, pady=(0, 10))
        self.refresh_ai_models()

    def schedule_model_maintenance(self, manual=False):
        """At startup inspect installed AI components, then ask before any download."""
        if not hasattr(self, "runtime_model_manager") or not hasattr(self, "var_auto_update_local_ai"):
            return
        if not manual and not bool(self.var_auto_update_local_ai.get()):
            return
        if not manual and getattr(self, "_startup_model_check_started", False):
            return
        if getattr(self, "_processing", False) or getattr(self, "_model_action_running", False):
            self._safe_after(5_000, self.schedule_model_maintenance)
            return

        self._startup_model_check_started = True
        self._startup_scan_busy = True
        self._set_model_buttons_busy(True)
        self.lbl_model_action.config(text="Проверяю модели и версии компонентов. Установка только после подтверждения.")

        def run():
            try:
                result = self.runtime_model_manager.startup_scan_installed_updates()
                from .speech_models import check_updates
                result["asr"] = check_updates(threading.Event())
                from videotranslator.speech import node_runtime as node
                current = node.find()
                release = getattr(self, "_node_release", node.PIN)
                if manual or current:
                    try:
                        release = node.latest()
                    except (OSError, ValueError):
                        result["errors"] = list(result.get("errors") or []) + [
                            {"model_id":"node", "error":"Не удалось проверить версию на nodejs.org"}]
                result["node_release"] = release
                if current and current[0] < release.version:
                    result["asr"]["node"] = "update"
            except Exception as exc:
                result = {
                    "checked": False,
                    "items": [],
                    "errors": [{"model_id": "startup", "error": f"{type(exc).__name__}: {exc}"}],
                }
            self._safe_after(0, self._finish_startup_model_scan, result)

        worker = threading.Thread(target=run, daemon=True, name="local-ai-startup-check")
        try:
            worker.start()
        except Exception as exc:
            self._startup_model_check_started = False
            self._startup_scan_busy = False
            self._set_model_buttons_busy(False)
            message = f"Не удалось запустить фоновую проверку моделей: {type(exc).__name__}: {exc}"
            self.lbl_model_action.config(text=message)
            self._problem(
                "local_ai_startup_thread_failed",
                level="error",
                message=message,
            )

    def _finish_startup_model_scan(self, result: dict):
        self._startup_scan_busy = False
        excluded = {m["id"] for m in get_catalog() if m.get("type") == "translation"}
        items = [m for m in result.get("items") or [] if m.get("model_id") not in excluded]
        errors = list(result.get("errors") or [])
        scan_mode = str(result.get("scan_mode") or "full")
        actionable = [
            row for row in items
            if row.get("can_update", True) and row.get("action") in {"update_available", "repair_needed"}
        ]
        app_update = [row for row in items if row.get("action") == "app_update_required"]

        self._model_updates = {r["model_id"]:r["action"] for r in actionable}
        if "node_release" in result:
            self._node_release = result["node_release"]
        self._asr_updates = result.get("asr", {})
        if self._asr_updates and not self._closing:
            from .speech_models import MODELS, show
            names = ", ".join(MODELS[k][0] for k in self._asr_updates)
            show_topmost_notification(self.root, "Обновление распознавания",
                names+" · откройте «Модели» и нажмите «Обновить».",
                action=("Выбрать модель", lambda: show(self)))
        if app_update and not getattr(self, "_closing", False):
            show_topmost_notification(self.root, "Доступно обновление движка",
                                       "Для обновления Piper потребуется новая версия программы.")
        if errors:
            self._problem(
                "local_ai_startup_check_partial",
                level="warning",
                message="Проверка обновлений локальных моделей при запуске завершилась с отдельными ошибками.",
                errors=errors[:8],
            )

        if not actionable:
            if self._asr_updates:
                self.lbl_model_action.config(text="Есть обновления. Откройте «Модели» и нажмите «Обновить».")
            elif app_update:
                names = ", ".join(row.get("name", row.get("model_id", "")) for row in app_update[:4])
                self.lbl_model_action.config(
                    text=f"Для встроенного движка требуется новая версия программы: {names}. Модели/голоса останутся сохранены."
                )
            elif errors:
                self.lbl_model_action.config(
                    text=f"Проверка обновлений завершена с ошибками: {len(errors)}. Можно продолжать перевод."
                )
            else:
                installed = len(items)
                self.lbl_model_action.config(
                    text=(
                        (
                            f"Проверка при запуске завершена: установленных компонентов {installed}, "
                            f"обновления не требуются ({'полная проверка целостности' if scan_mode == 'full' else 'быстрая проверка'})."
                        )
                        if installed else "Проверка при запуске завершена: установленных локальных моделей/голосов пока нет."
                    )
                )
            self.refresh_ai_models()
            self._set_model_buttons_busy(False)
            return

        lines = []
        total_mb = 0.0
        for row in actionable:
            verb = "восстановить" if row.get("action") == "repair_needed" else "обновить"
            lines.append(f"• {row.get('name', row.get('model_id', ''))} — {verb}")
            total_mb += float(row.get("size_download_mb") or 0)
        if len(actionable) > 8:
            lines.append(f"• ещё: {len(actionable) - 8}")
        if app_update:
            lines.append("\nВстроенный Piper Engine обновляется только вместе с новой версией программы.")

        prompt = (
            "Перед переводом найдены обновления/восстановление для уже установленных компонентов:\n\n"
            + "\n".join(lines)
            + f"\n\nМаксимальная повторная загрузка: примерно {total_mb:g} МБ."
            + "\nУстановленные модели и голоса сохраняются между запусками.\n\nОбновить сейчас?"
        )
        if not messagebox.askyesno("Обновления моделей и голосов", prompt):
            self.lbl_model_action.config(text="Обновление отложено. Можно начинать перевод; компоненты не переустанавливались.")
            self.refresh_ai_models()
            self._set_model_buttons_busy(False)
            return

        self.lbl_model_action.config(text="Обновляю выбранные программой установленные компоненты…")
        plan = [(row.get("model_id", ""), row.get("action", "update_available")) for row in actionable]

        def progress(message: str):
            self._safe_after(0, lambda m=str(message): self.lbl_model_action.config(text=m))

        def run_updates():
            completed = []
            update_errors = []
            for model_id, action in plan:
                try:
                    status = self.runtime_model_manager.update(model_id, progress_cb=progress)
                    completed.append({"model_id": model_id, "action": action, "integrity": status.get("integrity")})
                except Exception as exc:
                    update_errors.append({"model_id": model_id, "error": f"{type(exc).__name__}: {exc}"})

            def finish():
                for completed_row in completed:
                    self._model_updates.pop(completed_row["model_id"], None)
                if update_errors:
                    self.lbl_model_action.config(
                        text=f"Обновление завершено частично: успешно {len(completed)}, ошибок {len(update_errors)}."
                    )
                    self._problem(
                        "local_ai_startup_update_partial",
                        level="warning",
                        message="Не все предложенные обновления локального AI удалось применить.",
                        completed=completed[:8],
                        errors=update_errors[:8],
                    )
                    messagebox.showwarning(
                        "Обновление локального AI",
                        f"Успешно: {len(completed)}. Ошибок: {len(update_errors)}.\n"
                        "Подробности сохранены в диагностике. Перевод можно запускать после проверки нужного компонента.",
                    )
                else:
                    self.lbl_model_action.config(
                        text=f"Обновление завершено: {len(completed)} компонент(ов). Можно начинать перевод."
                    )
                self.refresh_ai_models()
                self._set_model_buttons_busy(False)

            self._safe_after(0, finish)

        worker = threading.Thread(target=run_updates, daemon=True, name="local-ai-startup-update")
        try:
            worker.start()
        except Exception as exc:
            self._set_model_buttons_busy(False)
            message = f"Не удалось запустить фоновое обновление моделей: {type(exc).__name__}: {exc}"
            self.lbl_model_action.config(text=message)
            self._problem(
                "local_ai_update_thread_failed",
                level="error",
                message=message,
            )
            messagebox.showerror("Обновление локального AI", message)


    def _preferred_piper_voice_id(self) -> str:
        if not hasattr(self, "combo_local_voice"):
            return "piper-dmitri-ru"
        return self._piper_voice_label_to_id.get(self.combo_local_voice.get(), "piper-dmitri-ru")

    def _set_preferred_piper_voice_id(self, model_id: str):
        if not hasattr(self, "combo_local_voice"):
            return
        for label, value in self._piper_voice_label_to_id.items():
            if value == model_id:
                self.combo_local_voice.set(label)
                return

    def refresh_ai_models(self):
        desktop = getattr(self, "desktop", None)
        if desktop and not desktop.closed:
            desktop.models_dirty = True
        if not hasattr(self, "ai_models_tree"):
            return
        selected = self.ai_models_tree.selection()
        selected_id = selected[0] if selected else ""
        for row_id in self.ai_models_tree.get_children():
            self.ai_models_tree.delete(row_id)
        try:
            rows = self.runtime_model_manager.get_status()
        except Exception as exc:
            self.lbl_model_action.config(text=f"Не удалось прочитать состояние моделей: {type(exc).__name__}: {exc}")
            return
        if hasattr(self, "combo_local_voice"):
            engine_ready = any(r["id"] == "piper-engine" and r["installed"] for r in rows)
            self.combo_local_voice.configure(values=[
                label for row in rows if row["installed"] and row["integrity"] == "ok"
                and (row["engine"] != "piper" or engine_ready)
                for label in voice_choices(row).values()
            ])
        for item in rows:
            if item.get("type") == "translation":
                continue
            kind = {"translation": "Переводчик", "voice": "Голос", "voice_engine": "TTS движок"}.get(item.get("type"), item.get("type", ""))
            if item.get("installed") and item.get("id") in getattr(self, "_model_updates", {}):
                status = "Есть обновление"
            elif item.get("installed"):
                status = "Установлено" if item.get("integrity") == "ok" else f"Проблема: {item.get('integrity')}"
            else:
                status = "Не установлено"
            self.ai_models_tree.insert(
                "", "end", iid=item["id"],
                values=(
                    item["name"], kind, item.get("quality", ""),
                    item.get("size_note") or f"~{item.get('size_download_mb', 0):g} МБ",
                    f"~{item.get('size_disk_mb', 0):g} МБ",
                    status, item.get("license_note", ""),
                ),
            )
        if selected_id and self.ai_models_tree.exists(selected_id):
            self.ai_models_tree.selection_set(selected_id)

    def _selected_model_id(self) -> str:
        if not hasattr(self, "ai_models_tree"):
            return ""
        selected = self.ai_models_tree.selection()
        return selected[0] if selected else ""

    def _refresh_model_button_state(self):
        model_disabled = bool(getattr(self, "_model_action_running", False) or getattr(self, "_processing", False))
        state = "disabled" if model_disabled else "normal"
        for name in ("btn_model_install", "btn_model_remove", "btn_model_verify", "btn_model_update", "btn_model_refresh"):
            try:
                getattr(self, name).config(state=state)
            except Exception:
                pass
        try:
            start_disabled = bool(getattr(self, "_model_action_running", False)
                                  and not getattr(self, "_startup_scan_busy", False))
            if getattr(self, "_processing", False) and not hasattr(self, "_task_queue_state"):
                start_disabled = True
            self.btn_start.config(state="disabled" if start_disabled else "normal")
        except Exception:
            pass

    def _set_model_buttons_busy(self, busy: bool):
        self._model_action_running = bool(busy)
        self._refresh_model_button_state()

    def _model_action(self, action: str, *, approved=None, speech_key=None):
        if getattr(self, "_model_action_running", False) or getattr(self, "_asr_installing", False):
            return
        if getattr(self, "_processing", False):
            messagebox.showinfo(
                "Модели заняты",
                "Дождитесь завершения обработки видео. Установка, обновление и удаление моделей во время работы отключены.",
            )
            return
        model_id, language = approved or (speech_key or self._selected_model_id(), "")
        if not model_id:
            messagebox.showinfo("Выберите модель", "Сначала выберите переводчик, движок или голос в таблице.")
            return
        catalog = {row["id"]: row for row in get_catalog()}
        item = catalog.get(model_id) or {}
        if speech_key is not None:
            from videotranslator.ui import speech_models
            if action != "remove" or approved or speech_key not in (*speech_models.asr.WHISPER, "tiny"):
                raise ValueError("Недопустимая операция распознавания")
            item = {"name": speech_models.MODELS[speech_key][0], "engine": "asr"}
        if getattr(self, "_external_only", False) and (model_id == "argos-route" or item.get("type") == "translation"):
            return
        if model_id == "argos-route" and approved:
            item = {"name": f"Argos {language.upper()} → RU"}
        if action in {"install", "update"} and not approved:
            size = item.get("size_download_mb", 0)
            verb = "обновить" if action == "update" else "установить"
            if not messagebox.askyesno(
                "Подтверждение загрузки",
                f"{verb.capitalize()} «{item.get('name', model_id)}»?\n\n"
                f"Загрузка: примерно {size:g} МБ\n"
                f"Место на диске: примерно {item.get('size_disk_mb', 0):g} МБ\n\n"
                "Большие файлы будут скачаны только после этого подтверждения.",
            ):
                return
        if action == "remove":
            if item.get("type") == "voice_engine":
                messagebox.showinfo("Движок Piper", "Удалять можно отдельные голоса. Движок используется всеми голосами Piper.")
                return
            note = ""
            if speech_key and speech_key != "tiny":
                note = "\nФайл Whisper находится в общем кэше. Другим программам понадобится скачать его заново."
            elif item.get("engine") == "silero":
                note = "\nВсе пять голосов Silero будут удалены вместе."
            if not messagebox.askyesno("Удаление модели", f"Удалить «{item['name']}»?{note}\nМодель можно скачать снова. Видео и переводы сохранятся."):
                return
            if any(getattr(self, flag, False) for flag in ("_processing", "_model_action_running", "_asr_installing", "_closing")):
                return

        self._set_model_buttons_busy(True)
        self.lbl_model_action.config(text=f"{item.get('name', model_id)}: {action}…")

        def progress(message: str):
            self._safe_after(0, lambda m=str(message): self.lbl_model_action.config(text=m))

        def finish(message, success):
            if getattr(self, "_closing", False):
                return
            if success and action in ("install", "update", "remove"):
                getattr(self, "_asr_updates" if speech_key else "_model_updates", {}).pop(model_id, None)
                if action == "remove":
                    pending = getattr(self, "_requested_model_installs", [])
                    pending[:] = [p for p in pending if p[0] != model_id]
            self.lbl_model_action.config(text=message)
            self._set_model_buttons_busy(False)
            if approved:
                self._schedule_task_dispatch(100)
                show_topmost_notification(self.root, "Компонент готов" if success else "Установка не удалась",
                                          message)
            elif not success:
                messagebox.showerror("Менеджер моделей", message)
            self.refresh_ai_models()
            window = getattr(self, "_speech_window", None)
            if speech_key and window and window.winfo_exists():
                window.refresh_models()

        def run():
            started_at = time.monotonic()
            context = {"action": action, "model_id": model_id, "engine": item.get("engine"),
                       "source_revision": item.get("source_revision"), "expected_sha256": item.get("sha256"),
                       "config_sha256": item.get("config_sha256"),
                       "models_root_has_unicode": any(ord(ch) > 127 for ch in str(getattr(self.runtime_model_manager, "root", "")))}
            self._problem("local_ai_action_started", message="Начата операция с локальной моделью.", **context)
            try:
                if model_id == "argos-route" and approved:
                    if not self.runtime_model_manager.ensure_argos_pair(language, "ru", progress_cb=progress):
                        raise RuntimeError("Маршрут Argos недоступен")
                    message = f"Готов локальный перевод {language.upper()} → RU."
                elif action == "install":
                    status = self.runtime_model_manager.install(model_id, progress_cb=progress)
                    message = f"Установлено и проверено: {item.get('name', model_id)} ({status.get('size_mb', 0):g} МБ локально)."
                elif action == "update":
                    status = self.runtime_model_manager.update(model_id, progress_cb=progress)
                    message = f"Обновлено и проверено: {item.get('name', model_id)}."
                elif action == "remove":
                    removed = (speech_models.remove(speech_key) if speech_key
                               else self.runtime_model_manager.remove(model_id))
                    message = (
                        f"Удалено: {item.get('name', model_id)}."
                        if removed else f"Компонент уже отсутствует: {item.get('name', model_id)}."
                    )
                else:
                    status = self.runtime_model_manager.verify(model_id)
                    message = f"Проверка: {item.get('name', model_id)} — {status.get('integrity')} ({status.get('size_mb', 0):g} МБ)."
                self._problem("local_ai_action_finished", message=message, elapsed_sec=round(time.monotonic()-started_at, 3), **context)
                self._safe_after(0, finish, message, True)
            except Exception as exc:
                self._problem("local_ai_action_failed", level="error", message="Операция с локальной моделью не завершена.",
                              elapsed_sec=round(time.monotonic()-started_at, 3),
                              failure_kind=classify_exception(exc), evidence=getattr(exc, "evidence", {}),
                              exception={"type": type(exc).__name__, "category": classify_exception(exc),
                                         "message": compact_exception(exc, max_len=2000),
                                         "chain": exception_chain(exc), "traceback": redact_diagnostic_text(traceback.format_exc())},
                              **context)
                message = (f"Не удалось установить {item.get('name', model_id)} ({type(exc).__name__}). "
                           "Проверьте сеть и свободное место во вкладке «Модели и голоса»."
                           if approved else f"Ошибка {action}: {type(exc).__name__}: {exc}")
                self._safe_after(0, finish, message, False)

        try:
            worker = threading.Thread(target=run, daemon=True, name=f"local-ai-{action}")
            worker.start()
        except Exception as exc:
            message = f"Не удалось запустить операцию {action}: {type(exc).__name__}: {exc}"
            self._problem(
                "local_ai_action_thread_failed",
                level="error",
                message=message,
                action=action,
                model_id=model_id,
            )
            finish(message, False)
