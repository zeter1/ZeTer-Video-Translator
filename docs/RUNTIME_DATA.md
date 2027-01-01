# Данные ZeTer Video Translator

## Где искать данные

Откройте «Настройки» → «Хранение данных». В классическом режиме используйте одноимённую кнопку. В строках с фактическими путями показано, откуда программа читает и куда записывает данные. Известные прежние папки перечислены отдельно. Дважды щёлкните строку, чтобы открыть папку. Размеры вложенных папок пересекаются.

При чистом запуске в доступной для записи папке структура рядом с EXE такая.

| Путь | Назначение |
| --- | --- |
| `settings/.video_translator_max_quality_sync.json` | Настройки приложения |
| `settings/translation_glossary.json` | Словарь перевода |
| `translated_texts/` | Сохранённые тексты |
| `translated_texts/Контрольные точки/` | Очередь, состояние пакета, внешние задания ИИ, SQLite, переводы, распознавание, звук и фрагменты |
| `models/` | Локальные модели, голоса, манифесты, загружаемые компоненты и поддерживаемые кэши |
| `tts_cache/` | Кэш озвучки |
| `work/` | Рабочие файлы обработки, в том числе сохранённые при ошибке записи готовые кандидаты |
| `Логи проблем/YYYY-MM-DD/` | Отчёты и [диагностика](DIAGNOSTIC_EVIDENCE.md#session-diagnostics-schema-6) |
| `backups/` | Журнал проверенного импорта |

Некоторые файлы появятся только после использования функции. Путь исходного видео и выбранная папка вывода остаются внешними. Оставляйте свободное место для временных WAV, фрагментов и незавершённых копий.

## Правила выбора

До загрузки очереди [storage_startup.py](../videotranslator/core/storage_startup.py) проверяет папку программы, прежнее расположение в `%LOCALAPPDATA%\VideoTranslatorPRO` (вне Windows — `~/.video_translator`) и явный `VIDEO_TRANSLATOR_RUNTIME_DIR`. У существующей очереди приоритет перед чистым запуском. Если найдены две очереди, требуется выбор для текущего запуска. Явный путь имеет приоритет, но пустой путь при обнаруженной очереди вызывает остановку. Недоступная существующая очередь также останавливает запуск. Автоматического слияния нет.

Для чистой установки программа пробует запись в каталоги рядом с EXE. Если это невозможно, открывает резервную папку профиля и показывает окно хранения. В исходниках опорная папка определяется по модулю. Текущий рабочий каталог и каталог распаковки PyInstaller не определяют корень. Если EXE находится во временной папке, перенесите его и данные в постоянное место до очистки временных файлов.

[paths.py](../videotranslator/core/paths.py) закрепляет выбор под блокировкой очереди. Существующие настройки в профиле, прежний словарь рядом с программой, кэш и `~/.video_translator_models` могут продолжать использоваться на месте. Явный `VIDEO_TRANSLATOR_MODELS_DIR` задаёт отдельную папку менеджера моделей. Указывайте абсолютные пути. Для Whisper сохраняется приоритет `XDG_CACHE_HOME/whisper` и прежнего `~/.cache/whisper`. Учитываются настройки библиотек Argos, XDG, Hugging Face и Torch. Независимые системные кэши, временная распаковка EXE, WebView2 и общие ресурсы сторонних библиотек могут оставаться в профиле Windows. Старые `logs/` остаются на месте.

## Копирование в отдельную папку на Windows

1. Завершите текущую обработку и закройте другие экземпляры. При необходимости нажмите «Старая папка…», укажите каталог, содержащий `translated_texts`, и дождитесь оценки размеров. Предпросмотр ничего не переносит.
2. Для текущей очереди можно дополнительно включить локальные модели и кэш. Выбор выключен по умолчанию. Явно переопределённые модели и сторонние папки останутся по прежним путям. При копировании сторонней очереди данные текущего профиля не добавляются.
3. Выберите «Импорт копии…» и отдельное место вне источника, где ещё нет папки `ZeTer Data`. Проверьте пути. После подтверждения приложение закроется и начнёт копирование. Поддерживаются только собственные доверенные данные.
4. После сообщения об успехе поместите EXE в созданную папку или укажите её в `VIDEO_TRANSLATOR_RUNTIME_DIR` при следующем запуске. Сверьте задачи, модели и файлы. Не обрабатывайте одну задачу одновременно из двух копий. Для возврата закройте программу и запустите исходную копию с исходными настройками путей.

[storage_import.py](../videotranslator/core/storage_import.py) использует блокировки очередей, защиту файлов Windows от записи и повторную инвентаризацию. Проверяются свободное место, SHA-256, форматы и копии SQLite. Закрытая рабочая папка `.vt-import-*` становится `ZeTer Data` только после проверки результата. При отказе, отмене или сбое исходная очередь остаётся на месте. Устраните причину и начните новый импорт. Остатки прерванной попытки могут занимать место. Не запускайте их и не переименовывайте вручную. Неизвестные схемы, незавершённые транзакции, неподдерживаемые ссылки или активная запись могут заблокировать копирование. Если проблемы только с кэшем или моделями, снимите флажок и оставьте прежние файлы доступными. Журнал в `backups` не заменяет полную резервную копию.

Corrupt persistent JSON is no longer silently disposable: settings and glossary loading
preserve a timestamped `*.corrupt.*.json` copy before a later successful save can replace
the original. User-facing text/report exports changed in this pass use atomic temp + replace
so an interrupted/failed commit does not truncate an already existing output.

## Packaging hygiene (pass 5)

Source/refactor ZIP artifacts are produced without live `logs/`, `Логи проблем/`,
`translated_texts/`, `tts_cache/`, `work/`, `__pycache__/` and `.pytest_cache/` content.
Those directories are recreated by the application/tests when needed. This prevents an
upgrade archive from redistributing stale user diagnostics, checkpoints or cache as if they
were program source.

Normal `Логи проблем/YYYY-MM-DD/video_translator*.txt` files are now maintained with bounded retention by the
application. Cleanup is restricted to application-owned filenames; unrelated `.txt` files
in the directory are not part of that policy.

## Restart recovery (2026-12-18)

Under the existing translation checkpoints directory, stage-recovery-v1 contains completed ASR JSON and validated master WAV/Pause Sync manifests. It is runtime data, not source. Preserve it across restarts. Completed jobs remove only their exact checkpoints; interrupted jobs retain them. The 32 GiB admission limit and 1 GiB free-space reserve do not evict existing data. Do not mix these checkpoints with source archives or delete them during ordinary TTS cache cleanup. For MP4 fragment reuse see [RESTART_RECOVERY.md](RESTART_RECOVERY.md).

## Daily diagnostics

At midnight the next event rotates to the new local date. The session ID, processing attempt ID, sequence and cumulative counters continue. Recovery reads all dated chunks for the same session. If the new path is unavailable, the logger retains the old file and retries on subsequent events. See [storage and export](DIAGNOSTIC_EVIDENCE.md#storage-and-export) for retention and size limits.
