# Portable Storage — рабочий план P0–P5

Статус: кандидат P0/P1, не подключён к запуску программы. Не является релизом.
База: main d4fa69f3eafb9e322ff996fcf42c1ce8a943b78a (2027.01.01.48).
Нельзя объединять PR или переключать живые getters до миграции и полного gate.

## Проверенный исходный код

- core/paths.py: независимый выбор каждой категории в _get_runtime_subdir; проверка старого словаря имеет приоритет над явным runtime override.
- ui/app.py: settings в Path.home() / ".video_translator_max_quality_sync.json"; очередь загружается до отложенной установки моделей и диспетчера.
- models/manager_v8.py: отдельное хранилище ~/.video_translator_models или VIDEO_TRANSLATOR_MODELS_DIR.
- bootstrap.py + core/instance_lock.py: OS-backed lock по существующему пути контрольных точек; для миграции нужны блокировки прежних и нового корней, до создания состояния.
- recovery/tasks.py: translation_tasks.json, running + cancellation_requested становится cancelled.
- ui/settings.py: _on_close при подтверждённом выходе пишет cancellation_requested; ui/tasks.py и ui/batch_worker.py имеют отдельные worker/callback пути. Требуется явное различение close и cancel, проверка durable intent и гонок, а не переименование всех статусов.
- docs/RESTART_RECOVERY.md: уже есть scoped R7 fragment recovery и R8 acceptance. Не откатывать текущие проверки, не расширять доказательства на реальное двухчасовое задание.

## Кандидат

- core/paths.py: RuntimeStorageSelection и select_runtime_storage — выбор единого корня с проверкой записи в категории и явным режимом; не подменяют существующие getters.
- core/storage_migration.py: discover_legacy_storage — только предварительный список известных источников, состояния назначения, сохранённый explicit models override. Не копирует, не переносит, не сливает, не блокирует процессы. Занятые или несколько источников требуют review. Lock-only scaffolding, вложенные aliases, доступность, схемы, размер и контрольные суммы требуют отдельной проверки.
- tests/test_portable_storage_selection.py, tests/test_portable_storage_discovery.py: 15 целевых тестов (7+8) на временных синтетических папках в Linux. Старый split-root воспроизведён на локальной текстовой копии paths.py; кандидат прошёл 15/15. Полный checkout недоступен в текущей изолированной среде (DNS github.com); это не evidence Windows/EXE или CI на SHA.

## Следующая работа

P0: завершить инвентаризацию ASR/TTS/Whisper/Piper/Argos/Marian, SQLite, внешних заданий, пользовательских словарей, work/TEMP, абсолютных путей и сторонних кэшей. Проверить особые явные overrides, frozen/cwd и PyInstaller resources. Обновить ownership/task cards/navigation штатными скриптами.

P1: реализовать миграцию под детерминированным набором locks (существующий lock должен оставаться совместимым со старым EXE). До запуска App провести discover/review, проверить конфликты каталогов и вложенных целей, объём, integrity, SQLite backup API, staging, атомарный commit manifest, повторяемость и rollback. Не допускать запуска пустой очереди поверх неперенесённого состояния. Не удалять оригиналы. Только после этого зафиксировать selection в процессе, привязать все getters и владельцев данных. Explicit model override остаётся внешним. Реальная миграция многогигабайтных моделей и пользовательских данных не проверена.

P2: воспроизвести close/cancel race, записывать отдельный durable shutdown intent до сигнала отмены worker; сохранить явную отмену, принадлежность callback, валидные checkpoint/receipt, тестировать прерывание и обновление EXE. Перенос внутреннего состояния с абсолютными ссылками и проверка внешних источников.

P3: Storage UI в modern/classic, actual path/mode/reason, открытие папок, асинхронный inventory/import/size, прогресс и диагностическое редактирование путей.

P4: tools/find_owner.py, codex_context.py, change_surface.py, verify_task.py, verify_project.py, verify_changelog.py, test_verify_changelog.py; полный Windows CI/media tests, JS при UI, packaged self-test и модельные проверки, exact SHA evidence.

P5: обновить RUNTIME_DATA/RESTART_RECOVERY/ARCHITECTURE/VERIFICATION и навигацию; версия один раз на готового кандидата, единый русский CHANGELOG и RELEASE_NOTES_RU; не менять README и скриншоты. Merge только после gates, main package workflow и stable Latest release с SHA-256. До этого версия и релиз .48 не меняются.
