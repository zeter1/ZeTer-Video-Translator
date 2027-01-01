"""Read-only, conservative startup barrier for portable migration artifacts.

No transaction is certified for activation yet. Even a committed byte marker
requires real application ownership/schema proof before the queue is loaded.
This scan neither migrates data nor creates any runtime directory.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import stat

from videotranslator.core import paths

from videotranslator.core.paths import known_runtime_roots, _validated_storage_path
from videotranslator.core.storage_transaction import _PREFIX


@dataclass(frozen=True)
class StorageStartupBlocker:
    path: Path | None
    reason: str


def find_startup_transaction_blockers(roots=None) -> tuple[StorageStartupBlocker, ...]:
    """Inspect only known roots' immediate backups entries, not stage bytes.

    An unresolved candidate, even an empty directory or a committed marker,
    blocks startup; no manifest is treated as permission to activate. A
    redirected/unreadable backups location cannot establish safe absence.
    """
    if roots is None:
        try:
            roots = known_runtime_roots()
        except (OSError, RuntimeError, ValueError):
            return (StorageStartupBlocker(None, "неизвестный корень хранения"),)
    blockers = []
    seen = set()
    for candidate in roots:
        backup = None
        try:
            backup = Path(candidate).expanduser().absolute() / "backups"
            root = _validated_storage_path(candidate)
            if any(part.casefold().startswith(".vt-import-") for part in root.parts):
                blockers.append(StorageStartupBlocker(root, "временная папка импорта"))
                continue
            backup = root / "backups"
            if backup in seen:
                continue
            seen.add(backup)
            try:
                info = backup.lstat()
            except FileNotFoundError:
                continue
            _validated_storage_path(backup)
            if not stat.S_ISDIR(info.st_mode):
                raise OSError("Backup location is not a directory")
            for child in backup.iterdir():
                if child.name.casefold().startswith(_PREFIX.casefold()):
                    blockers.append(StorageStartupBlocker(
                        child, "транзакция миграции требует проверки"))
        except (OSError, RuntimeError, ValueError):
            blockers.append(StorageStartupBlocker(
                backup, "невозможно безопасно проверить хранилище"))
    return tuple(blockers)


@dataclass(frozen=True)
class LegacyQueueSelection:
    """Retained legacy queue, not a portable migration activation token."""
    root: Path
    reason: str
    known_roots: tuple[Path, ...]
    override: Path | None
    manual: bool = False

    @property
    def translated(self):
        return self.root / "translated_texts"

    @property
    def lock_path(self):
        return self.translated / "Контрольные точки" / ".application.lock"


class LegacyQueueSelectionError(RuntimeError):
    pass


class QueueConflict(LegacyQueueSelectionError):
    def __init__(self, roots):
        self.roots = roots
        super().__init__("Найдены разные папки с данными переводов. Автоматическое объединение запрещено:\n" +
                         "\n".join(str(root) for root in roots))


def _startup_queue_roots():
    raw = str(os.environ.get("VIDEO_TRANSLATOR_RUNTIME_DIR") or "").strip()
    override = _validated_storage_path(raw) if raw else None
    roots = tuple(dict.fromkeys(_validated_storage_path(p) for p in (
        paths.get_program_dir(), paths._default_runtime_root(), override
    ) if p is not None))
    for index, root in enumerate(roots):
        if any(part.lower().startswith(".vt-import-") for part in root.parts):
            raise LegacyQueueSelectionError("Рабочую копию незавершённого импорта запускать нельзя.")
        queue = root / "translated_texts"
        for other in roots[index + 1:]:
            other_queue = other / "translated_texts"
            if queue.is_relative_to(other_queue) or other_queue.is_relative_to(queue):
                raise LegacyQueueSelectionError("Пересекающиеся папки очереди переводов.")
    return roots, override


def _queue_has_state(root):
    """Known immediate entries only; a lock-only scaffold is not task data.

    The lock's mere presence never proves that another process has exited.
    This inspection neither acquires the lock nor reads queue/checkpoint bytes.
    """
    translated = _validated_storage_path(root / "translated_texts")
    checkpoints = _validated_storage_path(translated / "Контрольные точки")
    lock_path = checkpoints / ".application.lock"
    try:
        info = lock_path.lstat()
    except FileNotFoundError:
        pass
    else:
        _validated_storage_path(lock_path, directory=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Unsafe legacy queue lock")
    try:
        other_data = any(child != checkpoints for child in translated.iterdir())
    except FileNotFoundError:
        return False
    try:
        checkpoint_data = any(child != lock_path for child in checkpoints.iterdir())
    except FileNotFoundError:
        checkpoint_data = False
    return other_data or checkpoint_data


def _existing_queue_choice(roots, override):
    populated = tuple(root for root in roots if _queue_has_state(root))
    if override is not None:
        if override not in populated and populated:
            raise LegacyQueueSelectionError(
                "Явно заданная папка очереди пуста, но найдены прежние данные:\n" +
                "\n".join(str(root) for root in populated))
        return override, "explicit_override"
    if len(populated) > 1:
        raise QueueConflict(populated)
    if populated:
        return populated[0], "existing_legacy_queue"
    return None, None


def _probe_queue(root):
    translated = _validated_storage_path(root / "translated_texts")
    checkpoints = _validated_storage_path(translated / "Контрольные точки")
    return (paths._directory_is_writable(translated)
            and paths._directory_is_writable(checkpoints))


def select_startup_queue(*, manual=None) -> LegacyQueueSelection:
    """Select and retain an existing queue, or choose a writable clean queue.

    No bytes are imported or moved. Only the chosen queue's writable scaffold
    may be created (or an empty failed portable probe before fallback).
    """
    roots, override = _startup_queue_roots()
    if manual is not None:
        if override is not None or manual not in roots or not _queue_has_state(manual):
            raise LegacyQueueSelectionError("Выбранная очередь больше недоступна.")
        chosen, reason = manual, "manual_choice"
    else:
        chosen, reason = _existing_queue_choice(roots, override)
    if chosen is not None:
        if not _probe_queue(chosen):
            raise LegacyQueueSelectionError(
                f"Существующая или явно заданная очередь недоступна для записи: {chosen}. "
                "Пустая очередь в другом месте не будет создана.")
        return LegacyQueueSelection(chosen, reason, roots, override, manual is not None)
    try:
        storage = paths.select_runtime_storage(roots[0], paths._default_runtime_root(),
            models_override=os.environ.get("VIDEO_TRANSLATOR_MODELS_DIR"))
    except OSError as exc:
        raise LegacyQueueSelectionError("Нет доступной для записи папки данных.") from exc
    return LegacyQueueSelection(storage.root,
        "portable_queue" if storage.mode == "portable" else "fallback_queue", roots, override)


def verify_startup_queue(selection: LegacyQueueSelection, lock):
    """Recheck discovery and the selected OS handle before App loads the queue."""
    roots, override = _startup_queue_roots()
    if (roots, override) != (selection.known_roots, selection.override):
        raise LegacyQueueSelectionError("Расположение очередей изменилось во время запуска.")
    if selection.manual and (override is not None or selection.root not in roots
                             or not _queue_has_state(selection.root)):
        raise LegacyQueueSelectionError("Выбранная очередь изменилась.")
    chosen, _ = _existing_queue_choice(roots, selection.root if selection.manual else override)
    if chosen is not None and chosen != selection.root:
        raise LegacyQueueSelectionError("Во время запуска обнаружены данные в другой папке очереди.")
    path = _validated_storage_path(selection.lock_path, directory=False)
    if not lock.acquired or Path(lock.path) != path:
        raise LegacyQueueSelectionError("Не получена блокировка выбранной очереди.")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino
            or not os.path.samestat(info, os.fstat(lock._handle.fileno()))):
        raise LegacyQueueSelectionError("Не удалось подтвердить идентичность блокировки очереди.")
