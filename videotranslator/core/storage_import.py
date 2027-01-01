"""Offline copy to a new, previously absent directory. Never merge live roots."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
import os
from pathlib import Path
import stat
import tempfile

from .paths import _validated_storage_path
from .storage_locks import QueueMigrationLocks, queue_lock_path
from .storage_migration import discover_legacy_storage
from .storage_schema import known_database_inventory, validate_import_formats
from .storage_staging import StagingError, _inventory
from .storage_startup import find_startup_transaction_blockers
from .storage_transaction import (
    _move_no_replace, prepare_migration, publish_prepared_migration,
    verify_committed_publication,
)


def _hold_read_only(path, stack):
    """Deny existing and new Windows writers/deletes for the entire snapshot."""
    import ctypes
    from ctypes import wintypes as w
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    create.restype = w.HANDLE
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == w.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(w.HANDLE(handle))
        raise
    stack.callback(os.close, fd)
    if not os.path.samestat(path.lstat(), os.fstat(fd)):
        raise StagingError("Изменился исходный файл.")


def import_queue(source, target, *, stop, progress=lambda message: None, settings=None, glossary=None,
                 models=None, cache=None):
    """Snapshot a trusted, stopped installation to a new sibling of private staging.

    An unfinished directory is never a published root. A retry builds a fresh
    snapshot from the original, never follows a path taken from a journal.
    """
    def check():
        if stop.is_set():
            raise StagingError("Копирование отменено.")

    check()
    source = _validated_storage_path(source)
    target = _validated_storage_path(target)
    if (source.is_relative_to(target) or target.is_relative_to(source)
            or source.name.startswith(".vt-import-") or target.name.startswith(".vt-import-")
            or target.exists() or not target.parent.is_dir()):
        raise StagingError("Нужна новая отдельная папка вне исходного хранилища.")
    stores = []
    for category, location in (("models", models), ("tts_cache", cache)):
        if location is None:
            continue
        path = _validated_storage_path(location)
        if (os.name != "nt" or path.name not in {category, ".video_translator_models" if category == "models" else category}
                or path.is_relative_to(target) or target.is_relative_to(path)):
            raise StagingError("Недопустимая папка локальных данных.")
        stores.append((category, path))
    if not _validated_storage_path(queue_lock_path(source).parent).is_dir():
        raise StagingError("Нет папки контрольных точек.")
    if find_startup_transaction_blockers([source]):
        raise StagingError("Обнаружена незавершённая миграция источника.")
    progress("Проверяем блокировки и список файлов…")
    private = Path(tempfile.mkdtemp(prefix=".vt-import-", dir=target.parent))
    backups = private / "backups"
    backups.mkdir()
    with ExitStack() as stack:
        locks = stack.enter_context(QueueMigrationLocks((source, private)))
        if locks.is_empty_queue_scaffold(source) or find_startup_transaction_blockers([source]):
            raise StagingError("Нет доступной очереди для импорта.")

        def discover():
            # Only the selected root is in scope. Never infer profile files
            # from an arbitrary folder or follow absolute paths in its JSON.
            found = discover_legacy_storage(destination=private, program_dir=source,
                fallback_dir=source, home_dir=source, queue_locks=locks)
            entries = [e for e in found if e.category == "translated_texts"]
            if len(entries) != 1 or entries[0].source_state != "present":
                raise StagingError("Не удалось определить исходную очередь.")
            if os.name == "nt":
                from .storage_migration import LegacyStorageEntry
                for category, path, name in (
                    ("settings", settings, ".video_translator_max_quality_sync.json"),
                    ("glossary", glossary, "translation_glossary.json"),
                ):
                    if path is None:
                        continue
                    file = _validated_storage_path(path, directory=False)
                    if file.name != name or file.is_relative_to(private):
                        raise StagingError("Недопустимый путь настроек.")
                    if file.exists():
                        entries.append(LegacyStorageEntry(file, private / "settings" / name,
                                                         category, "present", "missing"))
                for category, path in stores:
                    if path.exists() and any(path.iterdir()):
                        entries.append(LegacyStorageEntry(path, private / category, category, "present", "missing"))
            return tuple(entries)

        entries = discover()
        queue = entries[0]
        databases = known_database_inventory(queue, queue_locks=locks)
        groups = frozenset(Path(name + suffix) for name in databases
                           for suffix in ("", "-wal", "-shm", "-journal"))

        def inventory():
            result = {queue.source: _inventory(queue.source, queue_locks=locks, database_entries=groups)}
            for entry in entries[1:]:
                if entry.category in ("models", "tts_cache"):
                    result[entry.source] = _inventory(entry.source)
            return result

        for entry in entries[1:]:
            if entry.category == "models":
                # All manager transactions open this existing file for writing.
                # Deny that open before taking the first directory inventory.
                lock_file = _validated_storage_path(entry.source / ".manager.lock", directory=False)
                _hold_read_only(lock_file, stack)
            elif entry.category in ("settings", "glossary"):
                _hold_read_only(entry.source, stack)
        initial = inventory()
        if os.name == "nt":
            for folder, contents in initial.items():
                for relative, signature in contents.items():
                    check()
                    if stat.S_ISREG(signature[2]):
                        _hold_read_only(folder / relative, stack)
        elif databases:
            raise StagingError("Для копирования SQLite требуется блокировка Windows.")
        if initial != inventory():
            raise StagingError("Список файлов изменился.")

        def guard(entry):
            check()
            return (entry in entries and locks.owned_lock_path(source) == queue_lock_path(source)
                    and locks.owned_lock_path(private) == queue_lock_path(private))

        options = dict(destination=private, staging_parent=backups, owner_guard=guard,
                       database_inventory={queue.source: databases}, queue_locks=locks)
        progress("Копируем очередь и проверяем контрольные суммы…")
        plan = prepare_migration(entries, schema_validator=validate_import_formats, **options)
        progress("Сверяем копию с исходными данными…")
        if entries != discover() or initial != inventory():
            raise StagingError("Источник изменился.")
        publish_prepared_migration(plan.directory, entries, schema_validator=validate_import_formats, **options)
        result = verify_committed_publication(plan.directory, entries, **options)
        published = (replace(queue, destination_state="present"), *entries[1:])
        if result.state != "committed" or published != discover() or initial != inventory():
            raise StagingError("Не удалось подтвердить результат.")
        check()
        # Archive only this independently verified transaction. Never accept
        # an arbitrary 'committed' marker from a user-selected directory.
        _move_no_replace(plan.directory, backups / ("verified-" + plan.directory.name))
        if len(list(backups.iterdir())) != 1:
            raise StagingError("Неожиданный журнал миграции.")
        if not guard(queue):
            raise StagingError("Не удалось подтвердить блокировку.")
        identity = private.lstat()
        locks.seal_private_import(private)
        locks.owned_lock_path(source)
        if not os.path.samestat(identity, private.lstat()):
            raise StagingError("Подменена папка импорта.")
        _move_no_replace(private, target)
    return target
