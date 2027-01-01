"""Read-only discovery for portable storage migration.

This is a preflight inventory, not a migration or authorization to switch roots.
It must run before any new queue is created, under the relevant instance locks.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import stat

from videotranslator.core.storage_locks import QueueMigrationLocks
from videotranslator.core.paths import legacy_settings_path, legacy_default_models_dir, _validated_storage_path


@dataclass(frozen=True)
class LegacyStorageEntry:
    source: Path
    destination: Path
    category: str
    source_state: str
    destination_state: str
    retained: bool = False


def _state(path: Path, *, directory: bool, translated: bool = False) -> str:
    """Classify known locations without reading contents or traversing aliases."""
    try:
        _validated_storage_path(path, directory=directory)
        mode = path.lstat().st_mode
        if directory:
            if not stat.S_ISDIR(mode):
                return "blocked"
            for child in path.iterdir():
                # The path-selection preflight may create an empty checkpoints
                # directory. Do not confuse that scaffold with an existing queue.
                if translated and child.name == "Контрольные точки":
                    if _state(child, directory=True) == "empty":
                        continue
                return "present"
            return "empty"
        return "present" if stat.S_ISREG(mode) else "blocked"
    except FileNotFoundError:
        return "missing"
    except (OSError, RuntimeError):
        return "blocked"


def discover_legacy_storage(
    *, destination: Path, program_dir: Path, fallback_dir: Path, home_dir: Path,
    runtime_override: Path | None = None, models_override: Path | None = None,
    selected_old_dir: Path | None = None,
    queue_locks: QueueMigrationLocks | None = None,
) -> tuple[LegacyStorageEntry, ...]:
    """Enumerate only explicitly known legacy locations; never copy or delete.

    Multiple sources and occupied destinations require further review; no
    equivalence, integrity, ownership or safe-to-activate decision is made here.
    A configured models store is reported as retained, not a migration target.
    With a live queue lock scope, ignore only its exact empty lock scaffolds.
    Queue locks do not establish ownership of shared settings or models.
    """
    raw_roots = (destination, program_dir, fallback_dir, runtime_override, selected_old_dir)

    def verify_queue_scope():
        if queue_locks is not None:
            for root in raw_roots:
                if root is not None:
                    queue_locks.owned_lock_path(root)

    # Validate raw roots before deduplication: resolving a junction first
    # could conceal a redirected source, destination or explicit override.
    destination = _validated_storage_path(destination)
    home = _validated_storage_path(home_dir)
    roots = dict.fromkeys(_validated_storage_path(p) for p in (
        program_dir, fallback_dir, runtime_override, selected_old_dir,
    ) if p is not None)
    explicit_models = (_validated_storage_path(models_override)
                       if models_override is not None else None)
    verify_queue_scope()
    entries = []
    seen = set()

    def classify(path, *, directory, translated):
        if translated and queue_locks is not None:
            if queue_locks.is_empty_queue_scaffold(path.parent):
                return "empty"
        return _state(path, directory=directory, translated=translated)

    def add(source, target, category, *, directory=True, retained=False):
        if source == target and not retained:
            return
        key = (source, target, category, retained)
        if key in seen:
            return
        seen.add(key)
        translated = category == "translated_texts"
        source_state = classify(source, directory=directory, translated=translated)
        if source_state in {"missing", "empty"}:
            return
        target_state = classify(target, directory=directory, translated=translated)
        entries.append(LegacyStorageEntry(source, target, category, source_state, target_state, retained))

    for root in roots:
        for category in ("translated_texts", "tts_cache", "work", "Логи проблем"):
            add(root / category, destination / category, category)
        add(root / "translation_glossary.json", destination / "settings" / "translation_glossary.json", "glossary", directory=False)
        # Legacy logs were explicitly preserved by existing policy. Report only.
        add(root / "logs", root / "logs", "legacy_logs", retained=True)
        if root != destination:
            add(root / "settings", destination / "settings", "settings_directory")
            if explicit_models is None:
                add(root / "models", destination / "models", "models")
            elif root / "models" != explicit_models:
                add(root / "models", root / "models", "legacy_models", retained=True)
    add(legacy_settings_path(home), destination / "settings" / ".video_translator_max_quality_sync.json", "settings", directory=False)
    default_models = legacy_default_models_dir(home)
    if explicit_models is not None:
        add(explicit_models, explicit_models, "models_override", retained=True)
        if default_models != explicit_models:
            add(default_models, default_models, "legacy_models", retained=True)
    else:
        add(default_models, destination / "models", "models")
    verify_queue_scope()
    return tuple(entries)
