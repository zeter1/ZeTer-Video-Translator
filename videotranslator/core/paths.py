"""Owner module for: get_program_dir, get_logs_dir, get_problem_logs_dir, get_translated_texts_dir, get_translation_checkpoints_dir...."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile
import stat


def _validated_storage_path(candidate, *, directory: bool = True) -> Path:
    """Check the original absolute path before normalization or write probes.

    Missing components are allowed. Existing ancestors must be ordinary
    directories, not symlinks, junctions or other Windows reparse points.
    A non-directory leaf is permitted only for read-only file classification.
    This is a trusted-directory preflight, not hostile path-race protection.
    """
    path = Path(candidate).expanduser().absolute()
    if ".." in path.parts:
        raise OSError("Unsafe storage path traversal")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise OSError("Redirected storage path")
        if (part != path or directory) and not stat.S_ISDIR(info.st_mode):
            raise OSError("Non-directory storage path")
    if path.resolve() != path:
        raise OSError("Redirected storage path")
    return path


def get_program_dir() -> Path:
    """Папка, где лежит .py/.exe программы. Рядом с ней могут храниться рабочие данные."""
    try:
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parents[2]
    except Exception:
        return Path.cwd()



def get_bundled_resource_dir() -> Path:
    """Root for read-only files bundled with the application.

    In source runs this is the project root. In PyInstaller builds ``__file__``
    points inside the bundle/extraction tree, which is the correct owner for
    --add-binary resources (unlike sys.executable, which identifies the launcher).
    """
    try:
        return Path(__file__).resolve().parents[2]
    except Exception:
        return get_program_dir()


def legacy_settings_path(home_dir: Path | None = None) -> Path:
    """Actual pre-portable App settings owner, without touching the filesystem."""
    return (Path.home() if home_dir is None else Path(home_dir)) / ".video_translator_max_quality_sync.json"


def legacy_default_models_dir(home_dir: Path | None = None) -> Path:
    """Historical shared model store; discovery must not instantiate a manager."""
    return (Path.home() if home_dir is None else Path(home_dir)) / ".video_translator_models"


def legacy_models_dir(root=None) -> Path:
    """Resolve the current model manager's existing argument/env/home priority.

    This preserves the historical behavior, including relative explicit paths.
    Migration preflight must validate those paths separately before moving data.
    """
    if root is None and (active := active_storage()):
        return active.models
    configured_root = os.environ.get("VIDEO_TRANSLATOR_MODELS_DIR") if root is None else None
    return Path(root or configured_root or legacy_default_models_dir()).expanduser()


def legacy_whisper_cache_dir() -> Path:
    """Actual Whisper/ASR download cache; preserve historical XDG precedence."""
    if active := active_storage():
        return active.whisper
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "whisper"


def legacy_tinyasr_dir() -> Path:
    """Actual TinyASR location; retain historical relative override semantics."""
    if active := active_storage():
        return active.models / "tinyasr"
    return Path(os.environ.get("VIDEO_TRANSLATOR_MODELS_DIR") or legacy_default_models_dir()) / "tinyasr"


def _default_runtime_root() -> Path:
    """Return the historical default fallback without creating directories."""
    if os.name == "nt":
        local_app_data = str(os.environ.get("LOCALAPPDATA") or "").strip()
        base = Path(local_app_data).expanduser() if local_app_data else Path.home() / "AppData" / "Local"
        return base / "VideoTranslatorPRO"
    return Path.home() / ".video_translator"


def known_runtime_roots() -> tuple[Path, ...]:
    """Known historical roots for a read-only startup safety check."""
    configured = str(os.environ.get("VIDEO_TRANSLATOR_RUNTIME_DIR") or "").strip()
    roots = [get_program_dir(), _default_runtime_root()]
    # The legacy program getter resolves aliases. Keep its actual location,
    # but also inspect the original parent when that parent was redirected.
    original = (Path(sys.executable).absolute().parent if getattr(sys, "frozen", False)
                else Path(__file__).absolute().parents[2])
    if original.resolve() != original:
        roots.append(original)
    if configured:
        roots.append(Path(configured).expanduser())
    return tuple(roots)


def _fallback_runtime_root() -> Path:
    """Writable per-user fallback for mutable runtime state.

    Portable/source runs keep using directories next to the application whenever
    that location is actually writable.  Packaged copies installed under a
    protected directory (for example Program Files) fall back here instead of
    failing during logger/cache/checkpoint initialization.
    """
    configured = str(os.environ.get("VIDEO_TRANSLATOR_RUNTIME_DIR") or "").strip()
    if configured:
        root = Path(configured).expanduser()
    else:
        root = _default_runtime_root()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _directory_is_writable(path: Path) -> bool:
    """Prove write access instead of trusting mkdir/os.access on Windows ACLs."""
    probe_path = None
    try:
        path.mkdir(parents=True, exist_ok=True)
        fd, probe_name = tempfile.mkstemp(prefix=".vt-write-probe-", suffix=".tmp", dir=str(path))
        os.close(fd)
        probe_path = Path(probe_name)
        probe_path.unlink()
        return True
    except OSError:
        if probe_path is not None:
            try:
                probe_path.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def _get_runtime_subdir(name: str) -> Path:
    """Bootstrap pins the GUI root. Standalone library callers retain old behavior."""
    if active := active_storage():
        if name == "tts_cache":
            cache = _validated_storage_path(active.cache)
            cache.mkdir(parents=True, exist_ok=True)
            return cache
        return active.selection.directory(name)
    configured = str(os.environ.get("VIDEO_TRANSLATOR_RUNTIME_DIR") or "").strip()
    if not configured:
        primary = get_program_dir() / name
        if _directory_is_writable(primary):
            return primary

    fallback = _fallback_runtime_root() / name
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback

def diagnostic_day() -> str:
    """Local calendar date for daily diagnostics (ISO sortable format)."""
    return datetime.now().date().isoformat()


def get_logs_dir() -> Path:
    """Text logs share the dated diagnostic directory."""
    directory = get_problem_logs_dir() / diagnostic_day()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def get_problem_logs_dir() -> Path:
    """Папка с подробными JSONL-журналами, рассчитанными на разбор в Codex."""
    return _get_runtime_subdir("Логи проблем")


@dataclass(frozen=True)
class _LegacyQueueBinding:
    translated: Path
    checkpoints: Path
    translated_identity: os.stat_result
    checkpoints_identity: os.stat_result
    storage: ActiveStorage

    def checked(self):
        for path, identity in ((self.translated, self.translated_identity),
                               (self.checkpoints, self.checkpoints_identity)):
            _validated_storage_path(path)
            if not os.path.samestat(path.lstat(), identity):
                raise OSError("Active queue directory identity changed")
        return self


_legacy_queue_binding: _LegacyQueueBinding | None = None


def pin_legacy_queue(translated: Path) -> _LegacyQueueBinding:
    """Bootstrap only: bind already selected directories under the held lock.

    No migration or root creation here. Once bound, a failed directory check
    never redirects a caller into another queue.
    """
    global _legacy_queue_binding
    if _legacy_queue_binding is not None:
        raise RuntimeError("Runtime queue is already bound")
    translated = _validated_storage_path(translated)
    checkpoints = _validated_storage_path(translated / "Контрольные точки")
    binding = _LegacyQueueBinding(translated, checkpoints, translated.lstat(), checkpoints.lstat(),
                                  _bind_storage(translated.parent))
    binding.checked()
    _legacy_queue_binding = binding
    return binding


def release_legacy_queue(binding: _LegacyQueueBinding) -> None:
    """Bootstrap releases only its own binding, after the worker/lock lifetime."""
    global _legacy_queue_binding
    if _legacy_queue_binding is not binding:
        raise RuntimeError("Runtime queue binding does not belong to this caller")
    _legacy_queue_binding = None


def get_translated_texts_dir() -> Path:
    """Папка готовых переводов/checkpoints с writable fallback."""
    if _legacy_queue_binding is not None:
        return _legacy_queue_binding.checked().translated
    return _get_runtime_subdir("translated_texts")


def get_translation_checkpoints_dir() -> Path:
    """Контрольные точки перевода, чтобы сетевой сбой не обнулял долгую работу."""
    if _legacy_queue_binding is not None:
        return _legacy_queue_binding.checked().checkpoints
    checkpoint_dir = get_translated_texts_dir() / "Контрольные точки"
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    return checkpoint_dir


def get_translation_glossary_path() -> Path:
    """Writable glossary path while preserving an existing portable glossary.

    Older builds looked for ``translation_glossary.json`` next to the program.  Keep
    reading that file when it exists, but new/protected installations fall back to
    the per-user runtime root instead of failing under Program Files ACLs.
    """
    if active := active_storage():
        return active.glossary
    primary = get_program_dir() / "translation_glossary.json"
    if primary.exists():
        return primary

    configured = str(os.environ.get("VIDEO_TRANSLATOR_RUNTIME_DIR") or "").strip()
    if not configured and _directory_is_writable(get_program_dir()):
        return primary

    fallback = _fallback_runtime_root() / "translation_glossary.json"
    fallback.parent.mkdir(parents=True, exist_ok=True)
    return fallback


def get_tts_cache_dir() -> Path:
    """Постоянный кэш озвучки, переживающий перезапуск программы."""
    return _get_runtime_subdir("tts_cache")


# One immutable storage selection per GUI instance.

_STORAGE_CATEGORIES = (
    "settings", "models", "translated_texts", "translated_texts/Контрольные точки",
    "tts_cache", "work", "Логи проблем", "backups",
)


def _storage_path(root: Path, category: str) -> Path:
    if category not in _STORAGE_CATEGORIES:
        raise ValueError(f"Unknown runtime storage category: {category}")
    try:
        return _validated_storage_path(root / category)
    except OSError as exc:
        raise OSError(f"Unsafe runtime storage category: {category}") from exc


@dataclass(frozen=True)
class RuntimeStorageSelection:
    root: Path
    mode: str
    reason: str
    models_override: Path | None = None

    def path_for(self, category: str) -> Path:
        """Resolve a category for read-only inspection; never create directories."""
        path = (self.models_override if category == "models" and self.models_override is not None
                else _storage_path(self.root, category))
        if not path.is_absolute():
            raise OSError("Relative runtime storage category")
        return _validated_storage_path(path)

    def directory(self, category: str) -> Path:
        """Use the selected root or fail; never silently change roots."""
        path = self.path_for(category)
        path.mkdir(parents=True, exist_ok=True)
        return path


def select_runtime_storage(
    program_dir: Path, fallback_dir: Path, configured: Path | str | None = None,
    *, models_override: Path | str | None = None,
) -> RuntimeStorageSelection:
    """Select a single writable root; caller must retain it for the process.

    This is a preflight, not migration. It may create empty directories, but
    does not read/copy/replace any user state. An explicit override fails closed.
    """
    explicit_models = None
    if models_override is not None and str(models_override).strip():
        explicit_models = _validated_storage_path(models_override)
        if not _directory_is_writable(explicit_models):
            raise OSError("Explicit models directory is not writable or is redirected")

    def probe(candidate):
        root = _validated_storage_path(candidate)
        if explicit_models is not None:
            if root.is_relative_to(explicit_models) or any(
                category != "models" and (
                    explicit_models.is_relative_to(root / category) or
                    (root / category).is_relative_to(explicit_models))
                for category in _STORAGE_CATEGORIES
            ):
                raise OSError("Explicit models directory overlaps runtime state")
        if not _directory_is_writable(root):
            raise OSError("Runtime root is not writable")
        for category in _STORAGE_CATEGORIES:
            if category == "models" and explicit_models is not None:
                continue
            if not _directory_is_writable(_storage_path(root, category)):
                raise OSError(f"Runtime category is not writable: {category}")
        return root

    if configured is not None and str(configured).strip():
        return RuntimeStorageSelection(probe(configured), "configured", "explicit_override", explicit_models)
    try:
        return RuntimeStorageSelection(probe(program_dir), "portable", "all_categories_writable", explicit_models)
    except (OSError, RuntimeError) as exc:
        # A caller must check for legacy state before activating this selection.
        return RuntimeStorageSelection(probe(fallback_dir), "fallback", str(exc), explicit_models)


@dataclass(frozen=True)
class ActiveStorage:
    selection: RuntimeStorageSelection
    settings: Path
    glossary: Path
    models: Path
    whisper: Path
    cache: Path
    retained: tuple[str, ...]


def active_storage() -> ActiveStorage | None:
    binding = _legacy_queue_binding
    return binding.checked().storage if binding else None


def settings_path() -> Path:
    active = active_storage()
    return active.settings if active else legacy_settings_path()


def work_directory() -> Path | None:
    active = active_storage()
    return active.selection.directory("work") if active else None


def _bind_storage(root: Path) -> ActiveStorage:
    """Bind under the acquired queue lock. Never move shared legacy data implicitly."""
    explicit = bool(os.environ.get("VIDEO_TRANSLATOR_RUNTIME_DIR", "").strip())
    portable = root == get_program_dir()
    mode = "configured" if explicit else "portable" if portable else "fallback"
    models_override = os.environ.get("VIDEO_TRANSLATOR_MODELS_DIR")
    selected = select_runtime_storage(root, root, configured=root, models_override=models_override)
    selection = RuntimeStorageSelection(root, mode, "queue_lock", selected.models_override)
    roots = tuple(dict.fromkeys((root, get_program_dir(), _default_runtime_root())))
    retained = []

    def choose(label, target, others, *, directory=False):
        for candidate in dict.fromkeys((target, *others)):
            path = _validated_storage_path(candidate, directory=directory)
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if directory:
                if not any(child.name != ".manager.lock" for child in path.iterdir()):
                    continue
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("Unsafe settings file")
            if path != target:
                retained.append(label)
            return path
        return target

    name = legacy_settings_path().name
    settings = choose("settings", root / "settings" / name,
                      [*(p / "settings" / name for p in roots), legacy_settings_path()])
    glossary = choose("glossary", root / "settings/translation_glossary.json",
                      [*(p / "settings/translation_glossary.json" for p in roots),
                       *(p / "translation_glossary.json" for p in roots)])
    models = selected.models_override or choose("models", root / "models",
        [*(p / "models" for p in roots), legacy_default_models_dir()], directory=True)
    old_whisper = legacy_whisper_cache_dir()
    whisper = (_validated_storage_path(old_whisper) if os.environ.get("XDG_CACHE_HOME")
               else choose("whisper", models / "whisper", [old_whisper], directory=True))
    cache = choose("tts_cache", root / "tts_cache",
                   [] if explicit else [p / "tts_cache" for p in roots], directory=True)
    return ActiveStorage(selection, settings, glossary, models, whisper, cache, tuple(retained))



def configure_library_storage(active: ActiveStorage) -> dict[str, str]:
    """Process-local defaults only. Keep explicit and existing third-party stores."""
    defaults = {}
    home = Path.home()
    old_argos = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "argos-translate"
    if (not os.environ.get("ARGOS_TRANSLATE_PACKAGE_DIR") and not os.environ.get("ARGOS_PACKAGES_DIR")
            and not old_argos.exists() and not os.environ.get("XDG_DATA_HOME")):
        defaults["ARGOS_PACKAGES_DIR"] = defaults["ARGOS_TRANSLATE_PACKAGE_DIR"] = str(active.models / "argos")
    if not os.environ.get("XDG_CACHE_HOME"):
        for key, name in (("TORCH_HOME", "torch"), ("HF_HUB_CACHE", "huggingface/hub")):
            if key not in os.environ and not (home / ".cache" / name).exists():
                if key == "HF_HUB_CACHE" and ("HF_HOME" in os.environ or "HUGGINGFACE_HUB_CACHE" in os.environ):
                    continue
                defaults[key] = str(active.models / name)
    os.environ.update(defaults)
    return defaults
