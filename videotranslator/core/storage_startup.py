"""Read-only, conservative startup barrier for portable migration artifacts.

No transaction is certified for activation yet. Even a committed byte marker
requires real application ownership/schema proof before the queue is loaded.
This scan neither migrates data nor creates any runtime directory.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import stat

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
