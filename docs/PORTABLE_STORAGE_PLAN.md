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

## 2027-01-01 — промежуточная подготовка данных P1

- Python checks #244 (53167150365) на предыдущем head 1772eb9d3b2b5cebdcf881189906d0ff97cf2f24: success; offline regression/compile/changelog выполнены, media/navigation/package/publish skipped. Это не полный release gate.
- Новый core/storage_staging.py: stage_directory инвентаризирует обычные каталоги, отклоняет reparse/symlinks, специальные файлы, вложенные пути, SQLite/sidecars и .application.lock; проверяет свободное место с резервом 1 GiB, копирует блоками 1 MiB, fsync, повторный SHA-256 и размер, сверяет сигнатуры источника, сохраняет пустые каталоги. При обработанной ошибке удаляет только собственный stage. Не публикует данные.
- stage_sqlite_database: требует quiescent source под внешними locks; копирует DB и WAL в приватный scratch, проверяет сигнатуры до/после, реконструирует SHM только в scratch, использует SQLite backup API, quick_check, standalone DELETE journal, SHA-256; не открывает SQLite на исходном пути. Rollback journal и SHM без WAL блокируют операцию. Резервируется место для двух копий DB/WAL. Не доказывает совместимость конкретной схемы или отсутствие повреждённых WAL frames, не заменяет проверку владельцев и блокировки.
- RED: отсутствовали API staging/SQLite; GREEN: 9/9 unittest на Linux с синтетическими временными данными, включая реальные SQLite WAL rows/user_version, Unicode, вложенные пути, алиасы, нехватку места, ошибку копирования, повреждённый DB и rollback journal. Git blob SHA совпадают с локально проверенными: storage_staging.py 2f35e2205cfba783506eab4a2091e477038f1c75, test_portable_storage_staging.py 7cf4b306b3fc5cd55ffcd3de4fb050e7b5a994cd. Это не полный checkout и не Windows.
- Код НЕ подключён к startup. До интеграции необходимы совместимые locks всех известных queue roots и отдельное доказательство отсутствия других владельцев settings/models/SQLite; исключать .application.lock только после подтверждения владения, учесть lock-only scaffold. Нужен единый manifest/transaction coordinator, конфликтный выбор, проверка фактических схем и внутренних путей, атомарное завершение и безопасный restart/rollback после аварии. Staging parent должен быть приватным; проверки сигнатур не гарантируют защиту от враждебной гонки подмены путей. Реальные Windows ACL/junction/отказ диска/принудительное завершение не проверены.
- HEAD исходников cdeed4442e705b4e250dbc900f9fd5548cfb691e: Python checks #248 (53168221875) in_progress при проверке. После документационного коммита проверить CI точного нового head. Main, версия, README, CHANGELOG, релиз остаются неизменными.

## 2027-01-01 — блокировки очередей, discovery и Windows WAL

- Python checks #249 (53168418829), head e1c13dd1e5229b3855695be5f4a2ef1ed7b75b93: FAIL, 954 tests / 905 pass / 48 skipped / 1 error. Windows test_sqlite_backup_retains_committed_wal_rows: Source changed while opening. Старый fixture держал открытый SQLite writer; это противоречит контракту quiescent source. Возможное расхождение write metadata при открытом handle, конкретное поле старого сбоя неизвестно. Новый fixture создаёт committed WAL отдельным процессом, os._exit(0), затем проверяет сохранённые rows/user_version/quick_check/хеш и неизменность источника. Строгие проверки не ослаблены; подтверждение Windows ещё требуется.
- core/storage_locks.py: QueueMigrationLocks захватывает существующий OS-backed ApplicationInstanceLock во всех явно переданных queue roots в детерминированном порядке, исключает вложенность, reparse/symlink и hardlinked lock, освобождает все захваченные locks при отказе. Сверяет identity открытого handle и пути; при отсутствии identity fail closed. Не удаляет lock files. Может создать lock-only scaffold; не доказывает отсутствие других писателей shared settings/models/SQLite и не является hostile race protection. Использует внутренний handle существующего lock; Windows identity/junction/ACL ещё проверяются.
- core/storage_migration.py: optional queue_locks проверяет владение всеми исходными/целевым queue roots до и после discovery; только точный owned lock-only scaffold считается пустым, обычное discovery без scope не игнорирует lock. Никакой startup activation. Пока не подключён к stage_directory; оно всё ещё отклоняет .application.lock. Проверка внешних писателей обязательна.
- core/storage_staging.py: diagnostic mismatch перечисляет поля сигнатуры, не значения; cleanup OSError добавляется к исходной ошибке, не маскируя её. Проверки идентичности/размера/хешей остались.
- Изолированный Linux/Python 3.13 RED: отсутствующий storage_locks, затем unexpected queue_locks kwarg (4 ошибки). GREEN: единый прогон 20/20 (7 locks, 4 locked discovery, 9 staging), синтетические данные, реальный отдельный процесс со старым lock и отдельный writer с WAL. Точная копия существующего instance_lock.py (blob 6bede272d24be5ca483b53b2777a731f0f6e136c), stub paths запрещает implicit paths; это не полный checkout. Blob hashes новых/изменённых файлов: storage_locks 62d83cc916449f4c8e40d11b255b48bfe90f922c, tests locks 65020d35ff2d45601de67035628fed03a28dcd83, storage_staging 1cb812223e71e00ccf8e3fc0b96a8909327518a7, tests staging 2fb24c3930829d2b22050e4cb172cbadb1faf60a, storage_migration 6551189a0e4ea4cf47ee627cce48d55bc6faa6e8, tests locked discovery 1a27f623c9a0cd1d72ffb9e2d9fff6eedefcc95b. Полный checkout недоступен: DNS github.com снова проверен. Full Windows, media, package, navigation NOT RUN/PENDING; старые cancelled runs не PASS.
- Head исходников 00e592f529529677694b091c4e19e87ce676f7b4; после этого документационного коммита проверить точный новый head/CI. P0/P1/P4 PARTIAL, P2 AUDIT ONLY, P3/P5 TODO. Main/README/версия/релиз без изменений. Следующий шаг: CI, затем staged queue data only under held exact lock, proof of writer exclusion for all categories and durable transaction/restart coordinator. Не подключать getters и bootstrap преждевременно.

## Следующая работа

P0: завершить инвентаризацию ASR/TTS/Whisper/Piper/Argos/Marian, SQLite, внешних заданий, пользовательских словарей, work/TEMP, абсолютных путей и сторонних кэшей. Проверить особые явные overrides, frozen/cwd и PyInstaller resources. Обновить ownership/task cards/navigation штатными скриптами.

P1: реализовать миграцию под детерминированным набором locks (существующий lock должен оставаться совместимым со старым EXE). До запуска App провести discover/review, проверить конфликты каталогов и вложенных целей, объём, integrity, SQLite backup API, staging, атомарный commit manifest, повторяемость и rollback. Не допускать запуска пустой очереди поверх неперенесённого состояния. Не удалять оригиналы. Только после этого зафиксировать selection в процессе, привязать все getters и владельцев данных. Explicit model override остаётся внешним. Реальная миграция многогигабайтных моделей и пользовательских данных не проверена.

P2: воспроизвести close/cancel race, записывать отдельный durable shutdown intent до сигнала отмены worker; сохранить явную отмену, принадлежность callback, валидные checkpoint/receipt, тестировать прерывание и обновление EXE. Перенос внутреннего состояния с абсолютными ссылками и проверка внешних источников.

P3: Storage UI в modern/classic, actual path/mode/reason, открытие папок, асинхронный inventory/import/size, прогресс и диагностическое редактирование путей.

P4: tools/find_owner.py, codex_context.py, change_surface.py, verify_task.py, verify_project.py, verify_changelog.py, test_verify_changelog.py; полный Windows CI/media tests, JS при UI, packaged self-test и модельные проверки, exact SHA evidence.

P5: обновить RUNTIME_DATA/RESTART_RECOVERY/ARCHITECTURE/VERIFICATION и навигацию; версия один раз на готового кандидата, единый русский CHANGELOG и RELEASE_NOTES_RU; не менять README и скриншоты. Merge только после gates, main package workflow и stable Latest release с SHA-256. До этого версия и релиз .48 не меняются.
