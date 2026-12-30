"""Read-only pilot observations of explicit EN->RU model directories.

File completeness and observed digests are NOT runtime readiness, an upstream
revision proof, a quality rank, or authorization to execute a provider. No
manager construction, automatic discovery, download, repair or model imports.
The stat checks detect ordinary concurrent changes, not malicious TOCTOU.
"""
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import stat

from videotranslator.models.catalog import MARIAN_MODEL_FILES
from videotranslator.translation.local.quickmt_engine import MODEL_FILES as QUICKMT_MODEL_FILES

_ARGOS_FILES = ('metadata.json', 'sentencepiece.model', 'model/config.json',
                'model/model.bin', 'model/shared_vocabulary.json')
_MODELS = {
    'argos': ('argos-en-ru', _ARGOS_FILES, 'model/model.bin'),
    'marian': ('marian-en-ru', MARIAN_MODEL_FILES, 'model.safetensors'),
    'quickmt': ('quickmt-en-ru', QUICKMT_MODEL_FILES, 'model.bin'),
}
_MAX_FILE = 2 * 1024**3
_MAX_JSON = 16 * 1024**2
_REPARSE = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 1024)


@dataclass(frozen=True)
class ObservedFile:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class LocalModelObservation:
    model_id: str
    pair: tuple[str, str] = ('en', 'ru')
    file_complete: bool = False
    files: tuple[ObservedFile, ...] = ()
    missing: tuple[str, ...] = ()
    failure: str | None = None
    package_version: str | None = None
    model_revision: str | None = None  # no upstream identity inferred from a manifest
    weights_sha256: str | None = None
    artifact_sha256: str | None = None
    legacy_weights_present: bool = False


class _InventoryError(Exception):
    pass


def _safe_stat(path, *, directory=False):
    st = path.lstat()
    if (getattr(st, 'st_file_attributes', 0) & _REPARSE
            or stat.S_ISLNK(st.st_mode)):
        raise _InventoryError('UNSAFE_MODEL_PATH')
    if directory:
        if not stat.S_ISDIR(st.st_mode):
            raise _InventoryError('UNSAFE_MODEL_PATH')
    elif not stat.S_ISREG(st.st_mode):
        raise _InventoryError('INVALID_MODEL_FILE')
    return st


def _checked_file(root, rel):
    path = root / rel
    for parent in reversed(path.parents):
        _safe_stat(parent, directory=True)
    return path, _safe_stat(path)


def _signature(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON field')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError('nonfinite JSON value')


def _observe_file(root, rel):
    path, st = _checked_file(root, rel)
    if not 0 < st.st_size <= _MAX_FILE:
        raise _InventoryError('INVALID_MODEL_FILE')
    sig = _signature(st)
    parsed = None
    with path.open('rb') as stream:
        handle_sig = _signature(os.fstat(stream.fileno()))
        # Windows fstat and lstat may disagree on ctime for the same handle.
        # Compare stable common fields across APIs, and full signatures within each.
        if handle_sig[:4] != sig[:4]:
            raise _InventoryError('MODEL_CHANGED')
        if rel.endswith('.json'):
            if st.st_size > _MAX_JSON:
                raise _InventoryError('INVALID_MODEL_JSON')
            data = stream.read(_MAX_JSON + 1)
            if len(data) != st.st_size:
                raise _InventoryError('MODEL_CHANGED')
            try:
                parsed = json.loads(data, object_pairs_hook=_unique_pairs,
                                    parse_constant=_invalid_constant)
            except (UnicodeError, ValueError, RecursionError) as exc:
                raise _InventoryError('INVALID_MODEL_JSON') from exc
            if not isinstance(parsed, (dict, list)):
                raise _InventoryError('INVALID_MODEL_JSON')
            if rel.endswith('config.json') or rel == 'metadata.json':
                if not isinstance(parsed, dict):
                    raise _InventoryError('INVALID_MODEL_JSON')
            digest = hashlib.sha256(data).hexdigest()
        else:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if _signature(os.fstat(stream.fileno())) != handle_sig:
            raise _InventoryError('MODEL_CHANGED')
    _, after = _checked_file(root, rel)
    if _signature(after) != sig:
        raise _InventoryError('MODEL_CHANGED')
    return ObservedFile(rel, st.st_size, digest), sig, parsed


def observe_local_model(kind, root):
    """Observe only the fixed required files in an explicitly supplied root.

    No legacy pickle deserialization, no inference, no eligibility promotion.
    Missing/changed/unsafe data fails closed; only complete snapshots get hashes.
    """
    if kind not in _MODELS:
        raise ValueError('Unsupported local model kind')
    model_id, names, weights = _MODELS[kind]
    root = Path(root).absolute()
    legacy = False
    try:
        if kind == 'marian':
            try:
                _checked_file(root, 'pytorch_model.bin')
                legacy = True
            except FileNotFoundError:
                pass
        missing = []
        for name in names:
            try:
                _checked_file(root, name)
            except FileNotFoundError:
                missing.append(name)
        if missing:
            return LocalModelObservation(model_id, missing=tuple(missing),
                                         failure='MISSING_REQUIRED_FILES',
                                         legacy_weights_present=legacy)
        files, signatures = [], {}
        version = None
        for name in names:
            observed, sig, parsed = _observe_file(root, name)
            files.append(observed)
            signatures[name] = sig
            if name == 'metadata.json' and kind == 'argos':
                if (parsed.get('from_code'), parsed.get('to_code')) != ('en', 'ru'):
                    raise _InventoryError('PAIR_MISMATCH')
                raw = parsed.get('package_version')
                if (type(raw) is not str or not 1 <= len(raw) <= 128
                        or not raw.isprintable() or raw.strip() != raw):
                    raise _InventoryError('INVALID_MODEL_JSON')
                version = raw
        for name, sig in signatures.items():
            _, after = _checked_file(root, name)
            if _signature(after) != sig:
                raise _InventoryError('MODEL_CHANGED')
        files = tuple(sorted(files, key=lambda row: row.name))
        payload = json.dumps([asdict(row) for row in files], sort_keys=True,
                             separators=(',', ':')).encode('utf-8')
        return LocalModelObservation(
            model_id, file_complete=True, files=files, package_version=version,
            weights_sha256=next(row.sha256 for row in files if row.name == weights),
            artifact_sha256=hashlib.sha256(payload).hexdigest(),
            legacy_weights_present=legacy)
    except _InventoryError as exc:
        failure = str(exc)
    except FileNotFoundError:
        failure = 'MODEL_CHANGED'
    except (OSError, ValueError):
        failure = 'MODEL_READ_FAILED'
    return LocalModelObservation(model_id, failure=failure,
                                 legacy_weights_present=legacy)
