"""Read-only inventory for the storage UI; never chooses or activates a root."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import stat
import time

from videotranslator.core.paths import _validated_storage_path


@dataclass(frozen=True)
class StorageLocation:
    label: str
    path: Path
    role: str
    directory: bool = True
    measure: bool = True


@dataclass(frozen=True)
class StorageMeasurement:
    state: str
    size: int | None = None


def storage_locations(*, program_dir, known_roots, config_file=None, models_root=None,
                      queue_lock_path=None, logs_root=None, whisper_cache=None,
                      tinyasr_dir=None, selected_old_dir=None, active=None):
    """Build only known application locations; no getters that probe or mkdir.

    Observed owner paths take precedence over candidate/legacy locations.
    No selected directory or whole drive is recursively inventoried by itself.
    """
    rows, seen = [], set()

    def add(label, path, role, *, directory=True, measure=True):
        if path is None:
            return
        path = Path(path)
        key = (path, directory)
        if key in seen:
            return
        seen.add(key)
        rows.append(StorageLocation(label, path, role, directory, measure))

    add("Папка программы", program_dir, "Каталог запуска", measure=False)
    if active:
        add("Папка данных", active.selection.root, "Активное хранилище", measure=False)
        add("Словарь", active.glossary, "Фактический путь", directory=False)
        add("Кэш озвучивания", active.cache, "Фактический путь")
        for label, name in (("Рабочие файлы", "work"), ("Резервные копии", "backups")):
            add(label, active.selection.path_for(name), "Активное хранилище")
    add("Настройки", config_file, "Фактический путь", directory=False)
    add("Модели", models_root, "Менеджер моделей")
    add("Whisper", whisper_cache, "Действующее правило ASR")
    add("TinyASR", tinyasr_dir, "Действующее правило ASR")
    if tinyasr_dir is not None:
        add("Node.js (частный)", Path(tinyasr_dir).parent / "nodejs", "Действующее правило ASR")
    if queue_lock_path is not None:
        add("Переводы", Path(queue_lock_path).parent.parent, "Фактическая очередь")
        add("Контрольные точки", Path(queue_lock_path).parent, "Блокировка очереди при запуске")
    add("Журнал проблем", logs_root, "Текущий логгер")

    def add_root(root, role):
        root = Path(root)
        for label, rel in (
            ("Переводы", "translated_texts"),
            ("Контрольные точки", "translated_texts/Контрольные точки"),
            ("Кэш озвучивания", "tts_cache"),
            ("Рабочие файлы", "work"),
            ("Журнал проблем", "Логи проблем"),
            ("Настройки (папка)", "settings"),
            ("Модели (папка)", "models"),
            ("Резервные копии", "backups"),
            ("Прежние журналы", "logs"),
        ):
            add(label, root / rel, role)
        add("Словарь", root / "translation_glossary.json", role, directory=False)
        add("Настройки (старый файл)", root / ".video_translator_max_quality_sync.json", role, directory=False)

    for root in known_roots:
        add_root(root, "Известное место / кандидат")
    if selected_old_dir is not None:
        add_root(selected_old_dir, "Выбранная папка: просмотр")
    return tuple(rows)


def _entry_info(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise OSError("redirected storage entry")
    return info


def _checked_location(location):
    if not location.path.is_absolute():
        raise OSError("relative storage location")
    path = _validated_storage_path(location.path, directory=location.directory)
    info = _entry_info(path)
    if location.directory:
        if not stat.S_ISDIR(info.st_mode):
            raise OSError("not a directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("not an exclusively owned regular file")
    return path, info


def measure_location(location, cancel=None, *, max_entries=100_000, seconds=2.0):
    """Bounded, cancellable size estimate. No symlink/reparse traversal.

    Partial sizes are explicitly marked, including skipped hardlinks and
    inaccessible children. Different categories can overlap; do not sum rows.
    """
    try:
        path, info = _checked_location(location)
    except FileNotFoundError:
        return StorageMeasurement("missing")
    except (OSError, RuntimeError, ValueError):
        return StorageMeasurement("blocked")
    if not location.measure:
        return StorageMeasurement("present")
    if not location.directory:
        return StorageMeasurement("present", info.st_size)
    limit = time.monotonic() + seconds
    stack, count, size, partial = [path], 0, 0, False
    while stack:
        if cancel is not None and cancel.is_set():
            return StorageMeasurement("cancelled")
        if count >= max_entries or time.monotonic() >= limit:
            return StorageMeasurement("partial", size)
        directory = stack.pop()
        try:
            _validated_storage_path(directory)
            for entry in directory.iterdir():
                if cancel is not None and cancel.is_set():
                    return StorageMeasurement("cancelled")
                if count >= max_entries or time.monotonic() >= limit:
                    return StorageMeasurement("partial", size)
                count += 1
                try:
                    info = _entry_info(entry)
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(entry)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        size += info.st_size
                    else:
                        partial = True
                except OSError:
                    partial = True
        except (OSError, RuntimeError, ValueError):
            partial = True
    return StorageMeasurement("partial" if partial else "present", size)


def folder_for_location(location):
    """Resolve only a listed, currently valid location for a local folder action."""
    path, _ = _checked_location(location)
    return path if location.directory else _validated_storage_path(path.parent)
