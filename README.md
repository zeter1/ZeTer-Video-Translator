<p align="center"><img src="docs/readme/banner.svg" alt="ZeTer Video Translator — Windows video translation and dubbing" width="100%"></p>

<p align="center">Русский · <a href="README_EN.md">English</a></p>

<p align="center">
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/releases/latest"><img alt="Latest release tag" src="https://img.shields.io/github/v/release/zeter1/ZeTer-Video-Translator?display_name=tag&amp;style=flat-square"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/actions/workflows/python-check.yml"><img alt="Python checks" src="https://img.shields.io/github/actions/workflow/status/zeter1/ZeTer-Video-Translator/python-check.yml?branch=main&amp;style=flat-square&amp;label=checks"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/releases"><img alt="Downloads" src="https://img.shields.io/github/downloads/zeter1/ZeTer-Video-Translator/total?style=flat-square"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/zeter1/ZeTer-Video-Translator?style=flat-square"></a>
  <img alt="Windows x64" src="https://img.shields.io/badge/Windows-x64-0078D4?style=flat-square">
</p>

<h1 align="center">ZeTer Video Translator</h1>
<p align="center"><strong>Смотрите видео на своём языке — с новой озвучкой и субтитрами.</strong></p>
<p align="center"><a href="https://github.com/zeter1/ZeTer-Video-Translator/releases/latest"><img alt="Скачать для Windows" src="https://img.shields.io/badge/Windows-%D0%A1%D0%BA%D0%B0%D1%87%D0%B0%D1%82%D1%8C_EXE-167D56?style=for-the-badge&amp;logo=windows&amp;logoColor=white"></a></p>
<p align="center"><a href="https://github.com/zeter1/ZeTer-Video-Translator/releases/latest/download/ZeTer-Video-Translator.exe">Прямая загрузка EXE</a> · <a href="https://github.com/zeter1/ZeTer-Video-Translator/releases/latest/download/ZeTer-Video-Translator.sha256.txt">SHA-256</a> · <a href="CHANGELOG.md">Что нового</a> · <a href="https://dkoles.com">Сайт автора</a> · <a href="https://dkoles.com/news/razrabotka_sajtov_programm_i_servisov_pod_vashi_zadachi/2026-11-11-101">Заказать разработку</a></p>

ZeTer Video Translator — приложение для Windows, которое превращает локальные видеозаписи в MP4 с переведённой речью. Распознавание выполняется на компьютере, перевод текста — в выбранной внешней нейросети, а озвучивание и сборка — в программе. Подходит для уроков, курсов, лекций, интервью и технических демонстраций.

> **Актуальный принцип работы:** программа не требует встроенного машинного переводчика для нового пользовательского сценария. Вы сами отправляете подготовленное задание в ChatGPT, Codex или Qwen и импортируете ответ. Подписка на внешний сервис или доступ к нему не входят в EXE.

[Возможности](#возможности) · [Как это работает](#как-это-работает) · [Быстрый старт](#быстрый-старт) · [Обновление](#обновление) · [Модели и требования](#модели-и-требования) · [FAQ](#faq)

## Возможности

| Функция | Что получает пользователь |
|---|---|
| 🎙️ Распознавание | Whisper или TinyASR; ручной выбор либо автовыбор с учётом CPU, RAM, VRAM, CUDA и установленных моделей |
| 🧠 Внешний перевод | ChatGPT / Codex / Qwen, выбор целевого языка, задания по частям для длинных записей |
| 📦 Обмен файлами | ZIP для ChatGPT/Codex, импорт ZIP/JSON с проверкой структуры, идентификаторов и полноты; отдельный профиль Qwen |
| 🔊 Озвучивание | Локальные Silero и Piper, сетевые голоса Microsoft Edge TTS с отдельным согласием |
| 🎬 Pause Sync | Согласование переведённой речи и происходящего на экране |
| 📝 Субтитры | Исходный и переведённый текст в SRT при соответствующем сценарии сборки |
| 📁 Очередь и история | Несколько видео, контроль этапов, сохранение переводов и восстановление совместимых контрольных точек |
| 🔄 Обновления | Проверка нового стабильного выпуска и уведомление; замена EXE выполняется пользователем |

## Как это работает

~~~mermaid
flowchart TD
    A["1. Добавьте видео"] --> B["2. Выберите параметры и модель ASR"]
    B --> C["3. Распознавание речи на ПК"]
    C --> D["4. Экспорт задания ZIP / MD"]
    D --> E["5. ChatGPT / Codex / Qwen: перевод текста"]
    E --> F["6. Импорт ZIP / JSON и проверка"]
    F --> G["7. Озвучивание"]
    G --> H["8. FFmpeg + Pause Sync"]
    H --> I["Готовый MP4 и субтитры"]
~~~

### Зачем нужен Pause Sync?

При переводе фраза может стать длиннее оригинала. Если просто наложить новую аудиодорожку, пояснения начнут отставать от действий на экране. Pause Sync сначала использует естественные паузы, затем ограниченное ускорение речи и, если нужно, временно останавливает видеоряд. Длительность итогового видео может измениться.

## Быстрый старт

**1. Скачайте и запустите.** Откройте [последний стабильный релиз](https://github.com/zeter1/ZeTer-Video-Translator/releases/latest), скачайте EXE, сохраните его в отдельную папку с правом записи и запустите. Python и FFmpeg отдельно для опубликованной сборки устанавливать не требуется; модели скачиваются отдельно. При отсутствии WebView2 может открыться классический интерфейс.

**2. Подготовьте модели.** Во вкладке «Модели» установите подходящую модель распознавания и локальный голос. Автовыбор использует установленные модели, а не скачивает их без вашего действия.

**3. Добавьте видео.** Выберите исходные файлы, папку результата, целевой язык, голос, параметры звука и модель распознавания. Запустите распознавание; за прогрессом можно наблюдать в задачах.

**4. Переведите текст через ИИ.** В списке переводов с ИИ выберите нужное видео и профиль сервиса.

| Сервис | Что скачать из программы | Что вернуть в программу |
|---|---|---|
| [ChatGPT](https://chatgpt.com/) / Codex | ZIP с START_HERE.md и заданиями | ZIP с готовыми JSON (либо поддерживаемый JSON) |
| [Qwen](https://chat.qwen.ai/) | MD или ZIP с частями | JSON-ответы по инструкции профиля |

Для ChatGPT/Codex отправьте архив в диалог с просьбой выполнить инструкцию внутри. Если задача не помещается в лимиты сервиса, обрабатывайте части отдельно, соблюдая их идентификаторы. Не меняйте служебные поля. В Qwen следуйте инструкции в каждом задании. Лимиты внешних сервисов меняются; экспортные профили не гарантируют, что любой ответ поместится в один диалог.

**5. Импортируйте и проверьте.** Загрузите полученный ZIP/JSON через программу, убедитесь в полноте перевода и подтвердите текст перед сборкой.

**6. Получите видео.** Запустите озвучивание и сборку; откройте папку результата после успешного завершения. Для первой проверки лучше выбрать короткий отрывок.

## Интерфейс

Снимки сделаны до обновления сценария внешнего перевода и могут не совпадать с текущим интерфейсом.

### Главное окно

<a href="docs/screenshots/home.png"><img src="docs/screenshots/home.png" alt="Главное окно" width="100%"></a>

### Редактор перевода

<a href="docs/screenshots/editor.png"><img src="docs/screenshots/editor.png" alt="Редактор перевода" width="100%"></a>

### Голоса

<a href="docs/screenshots/voices.png"><img src="docs/screenshots/voices.png" alt="Голоса" width="100%"></a>

### Светлая тема

<a href="docs/screenshots/light.png"><img src="docs/screenshots/light.png" alt="Светлая тема" width="100%"></a>

## Модели и требования

| Компонент | Назначение |
|---|---|
| Whisper Base / Small | Локальное распознавание; доступность и скорость зависят от модели и оборудования |
| TinyASR | Альтернативный локальный движок; проверяйте поддержку исходного языка |
| Silero / Piper | Локальная генерация речи с установленными голосами |
| Microsoft Edge TTS | Сетевая озвучка, требует интернета и согласия на передачу текста |
| FFmpeg / FFprobe | Извлечение аудио, сборка и проверка медиа |

- Windows x64; для нового интерфейса используется Microsoft Edge WebView2 Runtime.
- Достаточно свободного места для EXE, моделей, исходников, временного WAV и выходного MP4.
- GPU с CUDA может помочь при использовании совместимых моделей; приложение также учитывает CPU.
- Интернет нужен для загрузки моделей, внешнего перевода, сетевых голосов и проверки обновлений.

Фиксированные минимальные и рекомендуемые значения RAM/VRAM пока не заявлены: скорость зависит от записи, модели и оборудования. Лицензии отдельных голосов и моделей проверяйте перед коммерческим использованием.

## Обновление

1. Откройте «О программе» и выполните проверку обновлений либо перейдите в [Releases](https://github.com/zeter1/ZeTer-Video-Translator/releases/latest).
2. Скачайте новую версию EXE и её SHA-256. В PowerShell, находясь в папке скачивания:

~~~powershell
Get-FileHash .\ZeTer-Video-Translator.exe -Algorithm SHA256
~~~

Сравните полученный хеш с опубликованным файлом SHA-256.

3. Завершите задачи и закройте программу. Создайте резервную копию старого EXE и данных.
4. Замените только EXE, оставив модели, настройки, переводы, кэш и рабочие файлы на месте. Не удаляйте папку приложения целиком.
5. Запустите новую версию и проверьте список задач и моделей.

Модели обычно хранятся отдельно в ~/.video_translator_models; расположение данных зависит от конфигурации и прав записи. Подробнее: [данные программы](docs/RUNTIME_DATA.md). Уведомления не устанавливают EXE автоматически. Неподписанный файл может вызвать предупреждение Windows SmartScreen; перед запуском проверьте происхождение и контрольную сумму.

## Конфиденциальность

Распознавание и локальные голоса выполняются на компьютере. При ручном внешнем переводе вы передаёте подготовленный текст выбранному сервису; при выборе сетевого голоса текст отправляется провайдеру озвучивания. Не отправляйте конфиденциальные записи, задания или диагностические файлы без проверки их содержимого. Полный процесс не является полностью офлайн.

[Безопасность и приватность](SECURITY.md)

## FAQ

**Нужен ли API-ключ?** Для описанного ручного обмена файлами с внешним ИИ не требуется настраивать API-ключ в программе. Условия доступа к самому сервису зависят от его провайдера.

**Что делать, если нейросеть вернула неполный перевод?** Повторите недостающие части по инструкции экспорта; не изменяйте идентификаторы. Программа проверяет полноту и формат ответа.

**Нужно ли заново устанавливать модели после обновления?** Обычно нет, если вы сохранили модельное хранилище и конфигурацию.

**Можно ли перевести длинное видео?** Задания делятся на части; расход ресурсов и доступные лимиты сервиса зависят от длины и модели. Начните с короткого примера.

**Что делать при сбое?** Не удаляйте данные восстановления. Откройте [поддержку](SUPPORT.md) или [создайте issue](https://github.com/zeter1/ZeTer-Video-Translator/issues/new/choose) с версией, этапом и обезличенными логами.

## Разработка и проверка

<details>
<summary>Запуск из исходников, архитектура и тесты</summary>

Установите Python 3.10–3.13 (CI использует 3.12), клонируйте репозиторий и подготовьте зависимости:

~~~powershell
git clone https://github.com/zeter1/ZeTer-Video-Translator.git
cd ZeTer-Video-Translator
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install -r requirements-optional-ai.txt
python video_translator.py
~~~

Для Windows также доступны Установить_зависимости.bat и Запустить.bat. Подготовьте FFmpeg/FFprobe согласно [инструкции сборки](docs/WINDOWS_BUILD.md). Модели не включаются в EXE.

~~~text
video_translator.py    # запуск и совместимость
videotranslator/       # распознавание, UI, TTS, медиа, восстановление
tests/                 # регрессионные тесты
tools/                 # сборка и диагностика
docs/                  # документация
~~~

~~~powershell
python tools/verify_project.py
~~~

[Архитектура](docs/ARCHITECTURE.md) · [Проверка](docs/VERIFICATION.md) · [GitHub Actions](https://github.com/zeter1/ZeTer-Video-Translator/actions) · [Сборка Windows](docs/WINDOWS_BUILD.md)

Автоматические проверки не заменяют реальный end-to-end прогон на Windows с установленными моделями, длинным видео и внешними сервисами.
</details>

## Другие проекты ZeTer

| Проект | Назначение |
|---|---|
| [ZeTer Video Downloader](https://github.com/zeter1/ZeTer-Video-Downloader) | Скачивание видео |
| [ZeTer Media Converter](https://github.com/zeter1/ZeTer-Media-Converter) | Конвертация видео и аудио |
| [ZeTer Screen Recorder](https://github.com/zeter1/zeter-screen-recorder) | Запись экрана |
| [ZeTer Voice](https://github.com/zeter1/ZeTer-Voice) | Работа с голосом |
| [ZeTer VoiceFlow](https://github.com/zeter1/ZeTer-VoiceFlow) | Голосовые инструменты |

## Автор и лицензия

**Дмитрий Колесниченко** — разработчик программ для Windows и веб-сервисов. Проект опубликован для портфолио, изучения архитектуры и просмотра исходного кода; отдельная open-source лицензия не предоставляется. У сторонних компонентов собственные условия использования.

[Сайт](https://dkoles.com) · [GitHub](https://github.com/zeter1) · [Заказать разработку](https://dkoles.com/news/razrabotka_sajtov_programm_i_servisov_pod_vashi_zadachi/2026-11-11-101) · [Контакты](https://dkoles.com/news/dmitrij_kolesnichenko_obo_mne/2026-07-30-21#about-contact)

Если приложение оказалось полезным, поставьте звезду репозиторию или предложите улучшение через Issues.
