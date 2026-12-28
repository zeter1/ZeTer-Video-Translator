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
from tkinter import ttk, simpledialog
from videotranslator.ui import dialogs as messagebox

from videotranslator.models.catalog import get_catalog
from videotranslator.models.local_packages import describe_local_candidates, is_local_candidate_id
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.ui.qwen_private import private_adapter, owner_model_action, cancel_private_operation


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


class _QwenRightsDialog(simpledialog.Dialog):
    """Select an existing receipt; the WebView never receives the receipt data."""
    def __init__(self, parent, selections):
        self.selections = selections
        super().__init__(parent, title="Права на голос Qwen Base")

    def body(self, master):
        ttk.Label(master, text="Выберите подтверждение для отзыва. SHA-256 образца и текста:").pack(anchor="w")
        frame = ttk.Frame(master)
        frame.pack(fill="both", expand=True, pady=8)
        self.listbox = tk.Listbox(frame, width=82, height=min(10, len(self.selections)), exportselection=False)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for row in self.selections:
            self.listbox.insert("end", f"{row['reference_sha256'][:20]}… / {row['transcript_sha256'][:12]}… / {row['generation'][:12]}…")
        return self.listbox

    def validate(self):
        return len(self.listbox.curselection()) == 1

    def apply(self):
        self.result = self.selections[self.listbox.curselection()[0]]


class UIModelsMixin:
    def _suggest_model(self, model_id, language=""):
        """Only catalog entries or a detected language code may be installed."""
        if self._closing:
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
        # The private acceptance startup has already bound the exact manager.
        # Ordinary startup creates the same default manager as before.
        if private_adapter(self) is None:
            self.runtime_model_manager = RuntimeModelManager(defer_local_recovery=True)
        self._local_package_recovery_pending = True

        intro = ttk.LabelFrame(parent, text="Hybrid AI v9 — локальные переводчики и голоса", padding=10)
        intro.pack(fill="x", padx=10, pady=(10, 5))
        ttk.Label(
            intro,
            text=(
                "Основной режим: локальный перевод → проверка качества → Google Repair только для "
                "подозрительных фрагментов. Первичная установка моделей и голосов выполняется вручную; "
                "после установки они сохраняются постоянно и повторно не скачиваются без необходимости."
            ),
            wraplength=720,
            foreground="#1565c0",
        ).pack(anchor="w")
        if getattr(sys, "frozen", False):
            ttk.Label(
                intro,
                text=(
                    "EXE-режим: Python-движки должны быть встроены при сборке. "
                    "Из этой вкладки после этого устанавливаются/обновляются модели, языковые пакеты и голоса."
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
        ttk.Label(options, text="Качество перевода текста: offline / fast / smart / max").pack(anchor="w")
        quality = ttk.Combobox(options, textvariable=self.var_translation_quality,
                               values=("offline", "fast", "smart", "max"), state="readonly")
        quality.pack(anchor="w")
        quality.bind("<<ComboboxSelected>>", lambda _event: self.save_settings())
        profile_labels = {"auto": "Автоматически", "general": "Общая",
                          "music": "Музыка", "it": "IT и технологии",
                          "education": "Образование", "business": "Бизнес",
                          "video-games": "Видеоигры"}
        profile_row = ttk.Frame(options)
        profile_row.pack(fill="x", pady=(3, 0))
        ttk.Label(profile_row, text="Тематика:").pack(side="left")
        profile_button = ttk.Menubutton(profile_row, text=profile_labels["auto"])
        profile_menu = tk.Menu(profile_button, tearoff=False)
        profile_button.configure(menu=profile_menu)
        profile_button.pack(side="left", padx=6)
        def select_profile(profile):
            self.var_translation_profile.set(profile)
            self.save_settings()
        for profile, label in profile_labels.items():
            profile_menu.add_command(label=label, command=lambda p=profile: select_profile(p))
        self.var_translation_profile.trace_add("write", lambda *_: profile_button.configure(
            text=profile_labels.get(self.var_translation_profile.get(), profile_labels["auto"])))
        consent = ttk.Checkbutton(options,
            text="Smart: разрешить отправку соседних реплик в Google",
            variable=self.var_translation_context_online_consent, command=self.save_settings)
        consent.pack(anchor="w")
        _bind_translation_quality_controls(self, profile_button, consent)
        ttk.Label(options, text="Fast сохраняет прежний перевод. Auto: для языков кроме английского — общая тема. "
                  "Без согласия Smart отправляет только нужные для исправления реплики. "
                  "Offline запрещает сетевой перевод текста, но не обязательно сеть для распознавания/озвучки.",
                  wraplength=720).pack(anchor="w")
        ttk.Checkbutton(
            options,
            text="Локальный перевод — основной; Google только чинит проблемные сегменты",
            variable=self.var_hybrid_local_first,
            command=self.save_settings,
        ).pack(anchor="w")
        ttk.Checkbutton(
            options,
            text="После определения языка автоматически ставить недостающий маршрут Argos (при необходимости через English)",
            variable=self.var_auto_install_argos,
            command=self.save_settings,
        ).pack(anchor="w")
        ttk.Checkbutton(
            options,
            text="При шторме Edge TTS использовать установленный локальный Piper до gTTS",
            variable=self.var_local_piper_fallback,
            command=self.save_settings,
        ).pack(anchor="w")
        ttk.Checkbutton(
            options,
            text="При запуске проверять установленные модели/голоса и предлагать обновление или восстановление",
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
        voice_rows = [row for row in get_catalog() if row.get("type") == "voice"]
        self._piper_voice_label_to_id = {row["name"]: row["id"] for row in voice_rows}
        self.combo_local_voice = ttk.Combobox(
            voice_row, values=list(self._piper_voice_label_to_id), state="readonly", width=42
        )
        if voice_rows:
            self.combo_local_voice.set(voice_rows[0]["name"])
        self.combo_local_voice.pack(side="left", padx=8)
        self.combo_local_voice.bind("<<ComboboxSelected>>", lambda _event: self.save_settings())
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
            "quality": "Качество",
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
        self.btn_model_rights = ttk.Button(controls, text="Права на голос", command=lambda: self._model_action("rights"))
        self.btn_model_rights.pack(side="left", padx=(0, 5))
        self.btn_qwen_select = ttk.Button(controls, text="Выбрать Qwen", command=lambda: self._model_action("select"))
        self.btn_qwen_preview = ttk.Button(controls, text="Прослушать Qwen", command=lambda: self._model_action("preview"))
        self.btn_qwen_clear = ttk.Button(controls, text="Снять выбор Qwen", command=lambda: self._model_action("clear"))
        self.btn_qwen_cancel = ttk.Button(controls, text="Отменить Qwen", command=lambda: cancel_private_operation(self, getattr(self, "_private_qwen_operation", "")))
        self.btn_model_refresh.pack(side="right")

        self.lbl_model_action = ttk.Label(parent, text="Готово. Ничего не скачивается без команды пользователя.", foreground="#555")
        self.lbl_model_action.pack(fill="x", padx=12, pady=(0, 10))
        self.ai_models_tree.bind("<<TreeviewSelect>>", lambda _event: self._refresh_model_selection_buttons(), add="+")
        self.ai_models_tree.bind("<Double-1>", self._show_local_candidate_info, add="+")
        self.refresh_ai_models()

    def schedule_model_maintenance(self, manual=False):
        """At startup inspect installed AI components, then ask before any download."""
        if not hasattr(self, "runtime_model_manager") or not hasattr(self, "var_auto_update_local_ai"):
            return
        recover_local = getattr(self, "_local_package_recovery_pending", False)
        scan_legacy = manual or (bool(self.var_auto_update_local_ai.get()) and
                                 not getattr(self, "_startup_model_check_started", False))
        if not recover_local and not scan_legacy:
            return
        if getattr(self, "_processing", False) or getattr(self, "_model_action_running", False):
            self._safe_after(5_000, self.schedule_model_maintenance)
            return

        if scan_legacy:
            self._startup_model_check_started = True
        self._startup_scan_busy = True
        self._set_model_buttons_busy(True)
        self.lbl_model_action.config(text="При запуске проверяю установленные модели и голоса. Ничего не скачиваю…")

        def run():
            recovery_errors = []
            recovery_completed = False
            if recover_local:
                try:
                    recovery_errors = [{"model_id": row["engine"], "error": row["code"]}
                        for row in self.runtime_model_manager.recover_local_packages(
                            cancelled=lambda: getattr(self, "_closing", False))]
                    recovery_completed = not recovery_errors
                except Exception as exc:
                    recovery_errors = [{"model_id": "local_tts_recovery", "error": type(exc).__name__}]
            if getattr(self, "_closing", False):
                return
            try:
                result = (self.runtime_model_manager.startup_scan_installed_updates() if scan_legacy
                          else {"checked": False, "items": [], "errors": []})
            except Exception as exc:
                result = {
                    "checked": False,
                    "items": [],
                    "errors": [{"model_id": "startup", "error": f"{type(exc).__name__}: {exc}"}],
                }
            result["errors"] = list(result.get("errors") or []) + recovery_errors
            result["local_recovery_completed"] = recovery_completed
            result["local_recovery_only"] = not scan_legacy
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
        if result.get("local_recovery_completed"):
            self._local_package_recovery_pending = False
        if result.get("local_recovery_only"):
            errors = list(result.get("errors") or [])
            if errors:
                self._problem("local_tts_recovery_partial", level="warning",
                              message="Восстановление локальных моделей требует повторной проверки.", errors=errors)
            self.lbl_model_action.config(text=("Локальные модели: требуется повторная проверка." if errors
                                               else "Восстановление локальных моделей завершено. Ничего не скачивалось."))
            self.refresh_ai_models()
            self._set_model_buttons_busy(False)
            return
        items = list(result.get("items") or [])
        errors = list(result.get("errors") or [])
        scan_mode = str(result.get("scan_mode") or "full")
        actionable = [
            row for row in items
            if row.get("can_update", True) and row.get("action") in {"update_available", "repair_needed"}
        ]
        app_update = [row for row in items if row.get("action") == "app_update_required"]

        if errors:
            self._problem(
                "local_ai_startup_check_partial",
                level="warning",
                message="Проверка обновлений локальных моделей при запуске завершилась с отдельными ошибками.",
                errors=errors[:8],
            )

        if not actionable:
            if app_update:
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
        for row in actionable[:8]:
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
        if hasattr(self, "var_auto_ru") and self.var_auto_ru.get():
            self.lbl_model_action.config(text=f"Доступно обновлений: {len(actionable)}. Их можно установить после перевода.")
            self.refresh_ai_models()
            self._set_model_buttons_busy(False)
            return
        if not messagebox.askyesno("Обновления локального AI", prompt):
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
            rows = self.runtime_model_manager.get_status() + describe_local_candidates()
        except Exception as exc:
            self.lbl_model_action.config(text=f"Не удалось прочитать состояние моделей: {type(exc).__name__}: {exc}")
            return
        for item in rows:
            kind = {"translation": "Переводчик", "voice": "Голос", "voice_engine": "TTS движок",
                    "local_tts_candidate": "TTS движок"}.get(item.get("type"), item.get("type", ""))
            if item.get("read_only"):
                status = item["status"]
                if private_adapter(self) is not None:
                    state = getattr(self, "_private_qwen_status", {}).get(item.get("engine"), {})
                    if state:
                        status = "Проверено (приватно)" if all(state.get(k) == "verified" for k in ("model_files", "runtime", "source")) and state.get("license_accepted") is True else "Требуется проверка (приватно)"
            elif item.get("installed"):
                status = "Установлено" if item.get("integrity") == "ok" else f"Проблема: {item.get('integrity')}"
            else:
                status = "Не установлено"
            self.ai_models_tree.insert(
                "", "end", iid=item["id"],
                values=(
                    item["name"], kind, item.get("quality", ""),
                    item.get("size_note") or f"~{item.get('size_download_mb', 0):g} МБ",
                    item.get("disk_note") or f"~{item.get('size_disk_mb', 0):g} МБ",
                    status, item.get("license_note", ""),
                ),
            )
        if selected_id and self.ai_models_tree.exists(selected_id):
            self.ai_models_tree.selection_set(selected_id)
        self._refresh_model_selection_buttons()

    def _show_local_candidate_info(self, event=None):
        model_id = self.ai_models_tree.identify_row(event.y) if event is not None else self._selected_model_id()
        for row in describe_local_candidates():
            if row["id"] == model_id:
                terms = "\n".join(f"{name}: {url}" for name, url in row["license_terms"])
                messagebox.showinfo(row["name"], f"{row['status']}\n{row['quality']}\n"
                                    f"{row['size_note']}\nНа диске: {row['disk_note']}\n\n"
                                    f"{row['license_note']}\n{terms}\n\n" +
                                    ("Приватная проверка из локальных закреплённых пакетов. Публичный выпуск закрыт."
                                     if private_adapter(self) is not None and row["engine"] in ("qwen_custom", "qwen_base")
                                     else "Установка и выбор голоса пока недоступны."))
                return

    def _selected_model_id(self) -> str:
        if not hasattr(self, "ai_models_tree"):
            return ""
        selected = self.ai_models_tree.selection()
        return selected[0] if selected else ""

    def _active_qwen_base_binding(self):
        """Read the exact live owner-side binding without acquiring the model store."""
        if not getattr(self, "_processing", False):
            return None
        from videotranslator.tts.qwen_bridge import PrivateQwenQueueController
        controller = getattr(self, "_private_qwen_queue", None)
        if (type(controller) is not PrivateQwenQueueController
                or controller.service.manager is not self.runtime_model_manager):
            return None
        return controller.active_reference_binding(
            getattr(self, "_active_task_id", None), getattr(self, "_cancel_event", None))

    def _refresh_model_selection_buttons(self):
        model_disabled = bool(getattr(self, "_model_action_running", False) or getattr(self, "_processing", False))
        selected = self._selected_model_id()
        read_only = is_local_candidate_id(selected)
        qwen = selected in ("local-tts-qwen_custom", "local-tts-qwen_base")
        adapter = private_adapter(self)
        if hasattr(self, "btn_qwen_select"):
            for name in ("btn_qwen_select", "btn_qwen_preview", "btn_qwen_clear", "btn_qwen_cancel"):
                button = getattr(self, name)
                if adapter is None:
                    button.pack_forget()
                    continue
                if not button.winfo_manager():
                    button.pack(side="left", padx=(0, 5))
                active = getattr(self, "_private_qwen_stop", None) is not None
                allowed = active if name == "btn_qwen_cancel" else qwen and not model_disabled
                if name in ("btn_qwen_preview", "btn_qwen_clear"):
                    allowed = allowed and (adapter.selection or {}).get("engine") == selected.removeprefix("local-tts-")
                button.config(state="normal" if allowed else "disabled")
        if hasattr(self, "btn_model_rights"):
            active = (selected == "local-tts-qwen_base" and not getattr(self, "_model_action_running", False)
                      and self._active_qwen_base_binding() is not None)
            self.btn_model_rights.config(state="normal" if selected == "local-tts-qwen_base" and (not model_disabled or active) else "disabled",
                                         text="Остановить и отозвать" if active else "Права на голос")
        for name in ("btn_model_install", "btn_model_remove", "btn_model_verify", "btn_model_update", "btn_model_refresh"):
            try:
                disabled = model_disabled or (read_only and name != "btn_model_refresh"
                                              and not (qwen and (name in ("btn_model_verify", "btn_model_remove")
                                                  or adapter is not None and name in ("btn_model_install", "btn_model_update"))))
                getattr(self, name).config(state="disabled" if disabled else "normal")
            except Exception:
                pass

    def _refresh_model_button_state(self):
        self._refresh_model_selection_buttons()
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

    def _qwen_model_action(self, action, model_id):
        """Shared maintenance route for both UIs; install/selection remain gated."""
        from videotranslator.tts.qwen_bridge import PrivateQwenBridge
        engine = model_id.removeprefix("local-tts-")
        if engine not in ("qwen_custom", "qwen_base") or action not in ("verify", "remove", "rights"):
            raise ValueError("qwen maintenance")
        if action == "rights" and engine != "qwen_base":
            raise ValueError("qwen rights")
        active_binding = None
        if getattr(self, "_processing", False):
            # Never enumerate the receipt store while the active worker owns it.
            if action != "rights" or engine != "qwen_base":
                return
            active_binding = self._active_qwen_base_binding()
            if active_binding is None:
                return
            dispatch, selection = active_binding
            if not messagebox.askyesno("Остановить и отозвать права",
                    f"Остановить активное задание {dispatch.task_id[:12]}… и отозвать права на голос Qwen Base "
                    f"(подтверждение {selection['generation'][:12]}…)?\n"
                    "Уже опубликованные файлы не удаляются. Для будущих заданий потребуется новое подтверждение."):
                return
        if action == "remove" and not messagebox.askyesno("Удаление", "Удалить файлы выбранной модели Qwen? Runtime и подтверждения прав останутся."):
            return
        service = PrivateQwenBridge(self.runtime_model_manager)
        self._set_model_buttons_busy(True)
        self.lbl_model_action.config(text="Qwen: операция с локальными данными…")

        def finish(message, success=True):
            if getattr(self, "_closing", False):
                return
            self._set_model_buttons_busy(False)
            self.lbl_model_action.config(text=message)
            if not success:
                messagebox.showerror("Qwen", message)
            self.refresh_ai_models()

        def launch(work, done):
            def run():
                try:
                    result = work()
                except Exception as exc:
                    self._safe_after(0, finish, f"Операция Qwen не выполнена: {type(exc).__name__}", False)
                    return
                self._safe_after(0, done, result)
            try:
                threading.Thread(target=run, daemon=True, name="qwen-model-maintenance").start()
            except Exception as exc:
                finish(f"Не удалось запустить операцию Qwen: {type(exc).__name__}", False)

        def verified(state):
            if private_adapter(self) is not None:
                self._private_qwen_status = {**getattr(self, "_private_qwen_status", {}), engine: dict(state)}
            labels = {"verified": "проверено", "missing": "отсутствует", "invalid": "повреждено", "unverified": "не подтверждено"}
            describe = lambda key: labels.get(state.get(key), "не подтверждено")
            finish(f"Qwen: модель — {describe('model_files')}; runtime — {describe('runtime')}; worker — {describe('source')}; "
                   f"лицензия — {'принята' if state.get('license_accepted') is True else 'не принята'}. Публичная озвучка закрыта.")

        def choose(selections):
            if getattr(self, "_closing", False):
                return
            if not selections:
                finish("Qwen Base: действующих подтверждений прав нет.")
                return
            try:
                selection = _QwenRightsDialog(self.root, selections).result
                if selection is None or not messagebox.askyesno("Отзыв прав на голос", "Отозвать выбранное подтверждение? Старые задания с ним больше не смогут использовать голос."):
                    finish("Qwen Base: отзыв отменён.")
                    return
            except Exception as exc:
                finish(f"Не удалось выбрать подтверждение: {type(exc).__name__}", False)
                return
            launch(lambda: service.revoke_reference(selection, confirmed=True),
                   lambda revoked: finish("Qwen Base: подтверждение отозвано." if revoked else "Qwen Base: подтверждение уже отсутствует или изменилось."))

        if active_binding is not None:
            # Revalidate the captured dispatch after confirmation, on the maintenance
            # thread; the controller rejects a job that changed while the dialog was open.
            def revoked_active(revoked):
                self._refresh_tasks_view()
                finish("Qwen Base: подтверждение отозвано; запрошена остановка задания." if revoked else
                       "Qwen Base: подтверждение уже отсутствует или изменилось; запрошена остановка задания.")
            launch(lambda: self._cancel_private_qwen_reference(selection, confirmed=True, expected_dispatch=dispatch),
                   revoked_active)
        elif action == "verify":
            launch(lambda: service.status(engine), verified)
        elif action == "remove":
            def removed_model(removed):
                adapter = private_adapter(self)
                if adapter is not None:
                    getattr(self, "_private_qwen_status", {}).pop(engine, None)
                    if (adapter.selection or {}).get("engine") == engine:
                        adapter.clear()
                finish("Файлы модели Qwen удалены." if removed else "Файлы модели Qwen отсутствуют.")
            launch(lambda: service.remove_model(engine, confirmed=True), removed_model)
        else:
            launch(service.reference_grants, choose)

    def _model_action(self, action: str, *, approved=None):
        if approved is None and action in ("install", "update", "select", "preview", "clear"):
            selected = self._selected_model_id()
            if private_adapter(self) is not None and selected in ("local-tts-qwen_custom", "local-tts-qwen_base"):
                owner_model_action(self, selected, action)
                return
        if getattr(self, "_model_action_running", False):
            return
        if getattr(self, "_processing", False):
            if (approved is None and action == "rights" and self._selected_model_id() == "local-tts-qwen_base"
                    and self._active_qwen_base_binding() is not None):
                self._qwen_model_action(action, "local-tts-qwen_base")
                return
            messagebox.showinfo(
                "Модели заняты",
                "Дождитесь завершения обработки видео. Установка, обновление и удаление моделей во время работы отключены.",
            )
            return
        model_id, language = approved or (self._selected_model_id(), "")
        if is_local_candidate_id(model_id):
            if (model_id in ("local-tts-qwen_custom", "local-tts-qwen_base") and action in ("verify", "remove")
                    or model_id == "local-tts-qwen_base" and action == "rights"):
                self._qwen_model_action(action, model_id)
                return
            from videotranslator.tts.local_contract import RETIRED_TTS_MODE, RETIRED_TTS_MESSAGE
            self.lbl_model_action.config(text=RETIRED_TTS_MESSAGE if model_id == "local-tts-" + RETIRED_TTS_MODE
                                         else "Локальный TTS: runtime ещё не проверен, установка недоступна.")
            return
        if not model_id:
            messagebox.showinfo("Выберите модель", "Сначала выберите переводчик, движок или голос в таблице.")
            return
        catalog = {row["id"]: row for row in get_catalog()}
        item = catalog.get(model_id) or {}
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
        if action == "remove" and not messagebox.askyesno("Удаление", f"Удалить «{item.get('name', model_id)}»?"):
            return

        self._set_model_buttons_busy(True)
        self.lbl_model_action.config(text=f"{item.get('name', model_id)}: {action}…")

        def progress(message: str):
            self._safe_after(0, lambda m=str(message): self.lbl_model_action.config(text=m))

        def finish(message, success):
            if getattr(self, "_closing", False):
                return
            self.lbl_model_action.config(text=message)
            self._set_model_buttons_busy(False)
            if approved:
                self._schedule_task_dispatch(100)
                show_topmost_notification(self.root, "Компонент готов" if success else "Установка не удалась",
                                          message)
            elif not success:
                messagebox.showerror("Менеджер моделей", message)
            self.refresh_ai_models()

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
                    removed = self.runtime_model_manager.remove(model_id)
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
                           "Проверьте сеть и свободное место во вкладке «Переводчики и голоса»."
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
