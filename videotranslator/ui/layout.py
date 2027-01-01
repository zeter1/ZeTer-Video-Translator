"""Method owner for App: _build_ui."""

from __future__ import annotations

from tkinter import scrolledtext
import tkinter as tk
from tkinter import ttk
from videotranslator.config import DEFAULT_TARGET_LANGUAGE, MODELS_MAP, SPEECH_SPEED_LIMITS, TOTAL_MAX_SPEECH_SPEED, get_language_labels, get_voice_options
from videotranslator.ui.mixer_settings import MIX_PRESET_LABELS, MIX_DUCK_LABELS, set_mixer_option


class UILayoutMixin:
    """Behavior-preserving methods extracted from the legacy monolith."""

    def _show_translation_mode(self, save=False):
        automatic = self.var_auto_ru.get()
        self.manual_options.pack_forget()
        self.auto_summary.pack_forget()
        self.files_frame.pack_configure(expand=automatic)
        if automatic:
            self.auto_summary.pack(fill="x", padx=12, pady=(0, 6), before=self.files_frame)
        else:
            self.manual_options.pack(fill="both", expand=True, padx=10, pady=4)
        if save:
            self.save_settings()

    def _build_ui(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Start.TButton", font=("Arial", 13, "bold"), foreground="white", background="#1b5e20")
        style.map("Start.TButton", background=[("disabled", "#888"), ("active", "#2e7d32")])
        style.configure("Cancel.TButton", foreground="white", background="#b71c1c")
        style.map("Cancel.TButton", background=[("disabled", "#888"), ("active", "#c62828")])

        pad = dict(padx=10, pady=4)

        # Separate the main workflow from the runtime AI catalog.  The second
        # tab can manage large local models without cluttering the translation form.
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True)
        main_tab = ttk.Frame(self.notebook)
        self.tasks_tab = ttk.Frame(self.notebook)
        self.log_tab = ttk.Frame(self.notebook)
        models_tab = ttk.Frame(self.notebook)
        self.notebook.add(main_tab, text="Перевод видео")
        self.notebook.add(self.tasks_tab, text="Задачи")
        self.notebook.add(self.log_tab, text="Журнал")
        self.notebook.add(models_tab, text="Модели и голоса")
        self._build_tasks_panel(self.tasks_tab)

        # Reserve the primary action bar before packing the long form. Pack's
        # geometry algorithm then keeps this bar visible at the bottom even when the
        # settings form is taller than the current window.
        action_frame = ttk.Frame(main_tab, padding=(0, 4))
        action_frame.pack(side="bottom", fill="x", padx=10, pady=8)
        self.btn_start = ttk.Button(
            action_frame,
            text="Распознать речь",
            style="Start.TButton",
            command=self.start,
        )
        self.btn_start.pack(side="left", fill="x", expand=True, ipady=12, padx=(0, 8))
        from .qwen import show
        ttk.Button(action_frame, text="Перевод с ИИ", command=lambda: show(self)).pack(
            side="left", ipady=12, padx=(0, 8))
        ttk.Button(action_frame, text="Добавить папку", command=lambda: self.add_files(folder=True)).pack(
            side="left", ipady=12, padx=(0, 8))
        self.btn_cancel = ttk.Button(
            action_frame,
            text="⏹ Отмена",
            style="Cancel.TButton",
            command=self.cancel,
            state="disabled",
        )
        self.btn_cancel.pack(side="left", ipady=12, ipadx=18)

        progress_frame = ttk.LabelFrame(main_tab, text="Прогресс", padding=7)
        progress_frame.pack(side="bottom", fill="x", **pad)
        self.var_auto_ru = tk.BooleanVar(self.root, value=True)
        mode_bar = ttk.Frame(main_tab)
        mode_bar.pack(fill="x", padx=12, pady=(12, 8))
        style.configure("Mode.Toolbutton", padding=(14, 7), font=("Segoe UI", 10))
        style.map("Mode.Toolbutton", background=[("selected", "#22536c")],
                  foreground=[("selected", "white")])
        for label, automatic in (("На русский · Авто", True), ("Ручная настройка", False)):
            ttk.Radiobutton(mode_bar, text=label, variable=self.var_auto_ru, value=automatic,
                            style="Mode.Toolbutton", command=lambda: self._show_translation_mode(True)).pack(side="left")
        from .storage_info import show as show_storage
        ttk.Button(mode_bar, text="Хранение данных", command=lambda: show_storage(self)).pack(side="right")
        self.auto_summary = ttk.Label(main_tab, foreground="#29546b", wraplength=630,
            text="Выберите видео и нажмите «Распознать речь». Затем откроется окно перевода. "
                 "Сохраните задание для Qwen или ChatGPT/CODEX, загрузите ответ и проверьте текст.")
        files_frame = self.files_frame = ttk.LabelFrame(main_tab, text="1. Видео для перевода", padding=10)
        files_frame.pack(fill="both", expand=True, **pad)

        buttons_frame = ttk.Frame(files_frame)
        buttons_frame.pack(fill="x", pady=(0, 4))
        self.btn_add = ttk.Button(buttons_frame, text="Выбрать видео…", command=self.add_files)
        self.btn_add.pack(side="left", padx=2)
        self.btn_remove = ttk.Button(buttons_frame, text="Убрать из списка", command=self.remove_selected)
        self.btn_remove.pack(side="left", padx=2)
        self.btn_clear = ttk.Button(buttons_frame, text="Очистить список", command=self.clear_all)
        self.btn_clear.pack(side="left", padx=2)
        self.lbl_count = ttk.Label(buttons_frame, text="Файлов: 0", foreground="#666")
        self.lbl_count.pack(side="right")

        list_frame = ttk.Frame(files_frame)
        list_frame.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(list_frame)
        scrollbar.pack(side="right", fill="y")
        self.listbox = tk.Listbox(
            list_frame,
            height=4,
            yscrollcommand=scrollbar.set,
            selectmode=tk.EXTENDED,
            font=("Consolas", 9),
        )
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.listbox.yview)

        output_frame = ttk.Frame(files_frame)
        output_frame.pack(fill="x", pady=(7, 0))
        ttk.Label(output_frame, text="2. Куда сохранить").pack(side="left")
        self.var_output_dir = tk.StringVar(value="")
        self.entry_output_dir = ttk.Entry(output_frame, textvariable=self.var_output_dir, state="readonly")
        self.entry_output_dir.pack(side="left", fill="x", expand=True, padx=(8, 6))
        self.btn_output_dir = ttk.Button(output_frame, text="Выбрать папку…", command=self._choose_output_folder)
        self.btn_output_dir.pack(side="left")
        ttk.Label(
            files_frame,
            text="Готовые видео появятся в этой папке. Уже существующие файлы сохранятся.",
            foreground="#666",
            font=("Arial", 8),
        ).pack(fill="x", pady=(3, 0))

        self.manual_options = ttk.Notebook(main_tab)
        recog_frame = ttk.Frame(self.manual_options, padding=8)
        self.manual_options.add(recog_frame, text="Язык, точность и голос")
        recog_frame.columnconfigure(1, weight=1)

        ttk.Label(recog_frame, text="Перевести на:").grid(row=0, column=0, sticky="w", pady=2)
        self.combo_language = ttk.Combobox(recog_frame, values=get_language_labels(), state="readonly")
        self.combo_language.set(DEFAULT_TARGET_LANGUAGE)
        self.combo_language.grid(row=0, column=1, sticky="ew", padx=8, pady=2)
        self.combo_language.bind("<<ComboboxSelected>>", self._on_language_changed)

        ttk.Label(recog_frame, text="Диктор:").grid(row=1, column=0, sticky="w", pady=2)
        self.combo_voice = ttk.Combobox(recog_frame, values=list(get_voice_options(DEFAULT_TARGET_LANGUAGE).keys()), state="readonly")
        self.combo_voice.current(0)
        self.combo_voice.grid(row=1, column=1, sticky="ew", padx=8, pady=2)
        self.combo_voice.bind("<<ComboboxSelected>>", lambda _event: self.save_settings())

        ttk.Label(recog_frame, text="Точность:").grid(row=2, column=0, sticky="w", pady=2)
        self.combo_model = ttk.Combobox(recog_frame, values=list(MODELS_MAP.keys()), state="readonly")
        self.combo_model.current(1)
        self.combo_model.grid(row=2, column=1, sticky="ew", padx=8, pady=2)
        self.combo_model.bind("<<ComboboxSelected>>", lambda _event: self.save_settings())

        self.var_review = tk.BooleanVar(value=True)
        self.chk_review = ttk.Checkbutton(
            recog_frame,
            text="Перед озвучкой подкорректировать перевод",
            variable=self.var_review,
            command=self.save_settings,
        )
        self.chk_review.grid(row=3, column=0, columnspan=2, sticky="w", pady=(5, 0))

        audio_frame = ttk.Frame(self.manual_options, padding=8)
        self.manual_options.add(audio_frame, text="Звук и темп речи")
        self.var_keep = tk.BooleanVar(value=False)
        self.chk_keep = ttk.Checkbutton(
            audio_frame,
            text="Перевод + оригинал (снять — только перевод)",
            variable=self.var_keep,
            command=lambda: self._apply_keep_state(save=True),
        )
        self.chk_keep.pack(anchor="w")

        volume_frame = ttk.Frame(audio_frame)
        volume_frame.pack(fill="x", pady=(4, 0))
        self.lbl_vol = ttk.Label(volume_frame, text="Громкость оригинала: 15%", width=26)
        self.lbl_vol.pack(side="left")
        self.var_volume = tk.IntVar(value=15)
        self.scale_vol = ttk.Scale(
            volume_frame,
            from_=0,
            to=100,
            orient="horizontal",
            variable=self.var_volume,
            command=self._on_vol_changed,
        )
        self.scale_vol.pack(side="left", fill="x", expand=True, padx=6)

        voice_volume_frame = ttk.Frame(audio_frame)
        voice_volume_frame.pack(fill="x", pady=(6, 0))
        self.lbl_voice_vol = ttk.Label(voice_volume_frame, text="Громкость новой озвучки: 100%", width=30)
        self.lbl_voice_vol.pack(side="left")
        self.var_voice_volume = tk.IntVar(value=100)
        self.scale_voice_volume = ttk.Scale(
            voice_volume_frame,
            from_=50,
            to=150,
            orient="horizontal",
            variable=self.var_voice_volume,
            command=self._on_voice_volume_changed,
        )
        self.scale_voice_volume.pack(side="left", fill="x", expand=True, padx=6)

        self.var_mix_preview = tk.BooleanVar(value=False)
        self.var_mix_preset = tk.StringVar(value="custom")
        self.var_mix_duck = tk.StringVar(value="legacy")
        self.var_mix_preset_label = tk.StringVar(value=MIX_PRESET_LABELS["custom"])
        self.var_mix_duck_label = tk.StringVar(value=MIX_DUCK_LABELS["legacy"])
        def choose_mix(key, label_var, labels):
            value = next((k for k, text in labels.items() if text == label_var.get()), None)
            if value is not None:
                set_mixer_option(self, key, value)
                self.save_settings()

        preset_frame = ttk.Frame(audio_frame)
        preset_frame.pack(fill="x", pady=(5, 0))
        ttk.Label(preset_frame, text="Баланс звука:", width=26).pack(side="left")
        self.combo_mix_preset = ttk.Combobox(preset_frame, state="readonly",
            textvariable=self.var_mix_preset_label, values=list(MIX_PRESET_LABELS.values()))
        self.combo_mix_preset.pack(side="left", fill="x", expand=True)
        self.combo_mix_preset.bind("<<ComboboxSelected>>", lambda _event: choose_mix(
            "mixPreset", self.var_mix_preset_label, MIX_PRESET_LABELS))
        duck_frame = ttk.Frame(audio_frame)
        duck_frame.pack(fill="x", pady=(4, 0))
        ttk.Label(duck_frame, text="Приглушение фона:", width=26).pack(side="left")
        self.combo_mix_duck = ttk.Combobox(duck_frame, state="disabled",
            textvariable=self.var_mix_duck_label, values=list(MIX_DUCK_LABELS.values()))
        self.combo_mix_duck.pack(side="left", fill="x", expand=True)
        self.combo_mix_duck.bind("<<ComboboxSelected>>", lambda _event: choose_mix(
            "mixDuck", self.var_mix_duck_label, MIX_DUCK_LABELS))
        self.chk_mix_preview = ttk.Checkbutton(audio_frame,
            text="Прослушать микс перед сборкой MP4 (одно видео, ручной режим)",
            variable=self.var_mix_preview, command=self.save_settings)
        self.chk_mix_preview.pack(anchor="w", pady=(4, 0))

        highpass_frame = ttk.Frame(audio_frame)
        highpass_frame.pack(fill="x", pady=(6, 0))
        self.lbl_highpass = ttk.Label(highpass_frame, text="Убрать гул ниже: 55 Гц", width=30)
        self.lbl_highpass.pack(side="left")
        self.var_highpass = tk.IntVar(value=55)
        self.scale_highpass = ttk.Scale(
            highpass_frame,
            from_=0,
            to=220,
            orient="horizontal",
            variable=self.var_highpass,
            command=self._on_highpass_changed,
        )
        self.scale_highpass.pack(side="left", fill="x", expand=True, padx=6)

        lowpass_frame = ttk.Frame(audio_frame)
        lowpass_frame.pack(fill="x", pady=(6, 0))
        self.lbl_lowpass = ttk.Label(lowpass_frame, text="Смягчить верх: выкл", width=30)
        self.lbl_lowpass.pack(side="left")
        self.var_lowpass = tk.IntVar(value=0)
        self.scale_lowpass = ttk.Scale(
            lowpass_frame,
            from_=0,
            to=16000,
            orient="horizontal",
            variable=self.var_lowpass,
            command=self._on_lowpass_changed,
        )
        self.scale_lowpass.pack(side="left", fill="x", expand=True, padx=6)

        loudness_frame = ttk.Frame(audio_frame)
        loudness_frame.pack(fill="x", pady=(6, 0))
        self.lbl_loudness = ttk.Label(loudness_frame, text="Итоговая громкость: -16 LUFS", width=30)
        self.lbl_loudness.pack(side="left")
        self.var_loudness = tk.IntVar(value=-16)
        self.scale_loudness = ttk.Scale(
            loudness_frame,
            from_=-24,
            to=-12,
            orient="horizontal",
            variable=self.var_loudness,
            command=self._on_loudness_changed,
        )
        self.scale_loudness.pack(side="left", fill="x", expand=True, padx=6)

        self.var_denoise = tk.BooleanVar(value=False)
        self.chk_denoise = ttk.Checkbutton(
            audio_frame,
            text="Лёгкое шумоподавление перед озвучкой",
            variable=self.var_denoise,
            command=self.save_settings,
        )
        self.chk_denoise.pack(anchor="w", pady=(6, 0))

        speed_frame = ttk.Frame(audio_frame)
        speed_frame.pack(fill="x", pady=(6, 0))
        ttk.Label(speed_frame, text="Максимальное ускорение речи:", width=30).pack(side="left")
        self.combo_speed = ttk.Combobox(
            speed_frame,
            values=[f"{value:.2f}" for value in SPEECH_SPEED_LIMITS],
            state="readonly",
            width=8,
        )
        self.combo_speed.set(f"{TOTAL_MAX_SPEECH_SPEED:.2f}")
        self.combo_speed.pack(side="left", padx=6)
        self.combo_speed.bind("<<ComboboxSelected>>", lambda _event: self.save_settings())
        ttk.Label(speed_frame, text="x (выше — меньше стоп-кадров)", foreground="#666").pack(side="left")

        self._build_ai_models_panel(models_tab)

        self._show_translation_mode()
        self.var_prog = tk.IntVar(value=0)
        ttk.Progressbar(progress_frame, variable=self.var_prog, maximum=100).pack(fill="x", pady=(0, 3))
        self.lbl_status = ttk.Label(progress_frame, text="Выберите видео и папку для результата", foreground="#555", font=("Arial", 9))
        self.lbl_status.pack(anchor="w")

        # The journal owns its own tab so it can grow freely without pushing the
        # primary Start action below the visible part of the translation form.
        log_header = ttk.Frame(self.log_tab, padding=(10, 10, 10, 4))
        log_header.pack(fill="x")
        ttk.Label(log_header, text="Журнал выполнения", font=("Arial", 12, "bold")).pack(side="left")
        self.btn_clear_log = ttk.Button(log_header, text="Очистить журнал", command=self._clear_log)
        self.btn_clear_log.pack(side="right")
        ttk.Button(log_header, text="Сохранить диагностику ZIP", command=self._export_diagnostics).pack(side="right", padx=6)
        ttk.Label(
            self.log_tab,
            text="Текущие сообщения программы. Подробные диагностические файлы продолжают сохраняться на диск.",
            foreground="#666",
            padding=(10, 0, 10, 6),
        ).pack(fill="x")
        log_frame = ttk.Frame(self.log_tab, padding=(10, 0, 10, 10))
        log_frame.pack(fill="both", expand=True)
        self.txt_log = scrolledtext.ScrolledText(
            log_frame,
            state="disabled",
            font=("Consolas", 9),
            wrap="word",
        )
        self.txt_log.pack(fill="both", expand=True)
