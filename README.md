**Язык / Language:** **Русский** · [English](README_EN.md)

# ZeTer Video Translator

**Следите за действиями преподавателя на экране и слушайте объяснения на русском.** ZeTer Video Translator для Windows распознаёт речь, переводит её и собирает MP4 с новой озвучкой. Можно оставить на фоне оригинальный звук и сохранить субтитры отдельным файлом SRT.

<a href="docs/screenshots/home.png"><img src="docs/screenshots/home.png" alt="Перевод видео" width="100%"></a>

<a href="docs/screenshots/editor.png"><img src="docs/screenshots/editor.png" alt="Редактор перевода" width="100%"></a>

<a href="docs/screenshots/voices.png"><img src="docs/screenshots/voices.png" alt="Выбор голоса" width="100%"></a>

<a href="docs/screenshots/light.png"><img src="docs/screenshots/light.png" alt="Светлая тема" width="100%"></a>

[Скачать для Windows](https://github.com/zeter1/ZeTer-Video-Translator/releases) · [Что нового](CHANGELOG.md) · [Получить помощь](SUPPORT.md)

## Попробуйте на минутном фрагменте

Выберите отрывок, где преподаватель называет инструмент, объясняет действие и делает паузу. Так вы услышите, как звучат термины и успевает ли голос за происходящим на экране.

1. Добавьте видео и укажите папку результата. Для перевода на русский оставьте режим **«Автоматически»**. Для другого языка или точной настройки выберите **«Вручную»**.
2. В разделе **«Голоса»** прослушайте образец. В ручном режиме можно включить проверку текста, сравнить реплики с оригиналом и поправить имена до озвучки.
3. Запустите перевод. В разделе **«Задачи»** виден ход работы. Когда появится уведомление, нажмите **«Открыть папку»** и посмотрите готовый MP4.

### Что пригодится в работе

- **Урок по программе.** Просмотрите спорную реплику вместе с фрагментом видео. В словаре произношения можно указать, как читать аббревиатуру, сохранив её написание в субтитрах.
- **Интервью.** Приглушите оригинальную дорожку, чтобы за переводом оставались слышны голос собеседника и звуки места съёмки.
- **Целый курс.** Поставьте уроки в очередь. Она сохранится после перезапуска, а совместимые контрольные точки позволят использовать уже готовые части прерванного перевода.

## Какую версию скачать

На странице [выпусков](https://github.com/zeter1/ZeTer-Video-Translator/releases) раскройте **Assets** и найдите EXE и файл контрольной суммы SHA-256. Сверьте дату и описание выпуска. В ранних сборках интерфейс может отличаться от показанного выше. На снимках показана версия из исходников этой ветки. Для неподписанного файла Windows SmartScreen может вывести предупреждение.

Для работы без интернета заранее установите модель распознавания, доступную языковую пару и локальный голос Piper. В автоматическом режиме отдельные фразы могут отправляться онлайн. Если запись конфиденциальна, проверьте выбранные службы и работайте без подключения к сети. Новый интерфейс использует Microsoft Edge WebView2. Если он недоступен, откроется классическое окно.

## Установка из исходников

1. Установите Python 3.10–3.13 для Windows.
2. Установите FFmpeg и FFprobe и добавьте их в `PATH` либо положите рядом с `video_translator.py`.
3. Скачайте проект:

```bash
git clone https://github.com/zeter1/ZeTer-Video-Translator.git
cd ZeTer-Video-Translator
```

4. Создайте окружение и установите зависимости:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install --upgrade pip
py -m pip install -r requirements.txt
```

Для локальных движков выполните `py -m pip install -r requirements-optional-ai.txt`. При первом использовании Whisper может загрузить выбранную модель.

### Запуск

```powershell
py video_translator.py
```

Также можно использовать `Запустить.bat`.

## Pause Sync

1. Используется естественная пауза после исходной реплики.
2. При необходимости перевод умеренно ускоряется в пределах лимита.
3. Если фраза всё ещё не помещается, видеоряд временно останавливается до завершения перевода.

## Архитектура

Whisper распознаёт речь и поддерживает подсказки из словаря. Для перевода доступны MarianMT, Argos и сетевые службы. За озвучку отвечают Piper, Edge TTS и gTTS. FFmpeg собирает видео, а ffprobe помогает проверить результат.

```text
video_translator.py        # compatibility launcher
videotranslator/
├── pipeline/              # orchestration, translation, TTS, timeline
├── media/                 # FFmpeg/FFprobe, audio/video operations
├── speech/                # Whisper loading
├── network/               # retries / network-storm protection
├── recovery/              # checkpoints and batch recovery
├── diagnostics/           # structured diagnostics
├── sync/                  # Pause Sync
├── reports/
├── tts/
└── ui/
tests/                     # regression tests
tools/                     # project tooling
docs/                      # documentation
legacy/                    # historical implementation
```

## Надёжность

- атомарные checkpoints;
- восстановление незавершённых задач;
- повторное использование TTS-фрагментов;
- ограниченные retry;
- network-storm protection;
- heartbeat длительных Whisper/FFmpeg этапов;
- проверка финального MP4;
- ограничение cache/diagnostics.

## Проверка

```powershell
python -m compileall -q video_translator.py videotranslator tests tools
python -m unittest discover -s tests -v
```

GitHub Actions выполняет compile и offline regression suite. Полный end-to-end перевод с реальными Whisper/TTS/FFmpeg сценариями требует Windows и соответствующего runtime-окружения.

## Ограничения

- качество перевода зависит от распознавания исходной речи;
- сильно заглушённые слова могут быть пропущены Whisper;
- Edge TTS, gTTS и сетевые переводчики требуют доступа в интернет;
- полный медиапайплайн зависит от FFmpeg/FFprobe;
- CI не загружает реальные модели Whisper и не заменяет end-to-end runtime проверку.

## Диагностика и поддержка

- [Поддержка и диагностика](SUPPORT.md)
- [Security / privacy](SECURITY.md)
- `docs/` — архитектура и эксплуатационная документация;
- `.github/ISSUE_TEMPLATE/bug_report.yml` — структурированный bug report.

## Лицензия

Проект опубликован для портфолио, изучения архитектуры и просмотра исходного кода. Отдельная open-source лицензия в настоящее время не предоставляется.

## Об авторе

Меня зовут **Дмитрий Колесниченко**. Я разрабатываю программы для Windows и веб-сервисы. В этом проекте я решал две задачи, знакомые каждому, кто работал с длинными видео. Как дать диктору договорить, если на экране уже начался следующий шаг? Как сохранить часы работы, если перевод прервался?

Для первой задачи я разработал [синхронизацию речи с видео](videotranslator/sync/). Для второй добавил [сохранение и восстановление заданий](videotranslator/recovery/). В [описании архитектуры](docs/ARCHITECTURE.md) и [тестах](tests/) можно посмотреть, как устроены эти решения.

Если вы часто повторяете одни и те же действия с видео или звуком, расскажите, что получаете на входе и какой результат нужен. Я помогу разобраться, что можно автоматизировать.

[Посмотреть мои проекты](https://dkoles.com/news/razrabotka_sajtov_programm_i_servisov_pod_vashi_zadachi/2026-11-11-101#development-projects) · [Обсудить задачу](https://dkoles.com/news/dmitrij_kolesnichenko_obo_mne/2026-07-30-21#about-contact)
