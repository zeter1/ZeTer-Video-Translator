"""Private, hash-pinned offline wheelhouse staging; no install or readiness claim.

The metadata digest is a code-owned candidate pin from CI evidence, never
the imported directory or a UI-supplied digest. Full dependency license
review and a verified standalone interpreter are separate release gates.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
import stat
import tempfile

from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

_ENGINE_PACKAGES = {'xtts': ('coqui-tts', '0.29.0'), 'f5': ('f5-tts', '1.2.1')}
# #2 / artifact 17989545674: observed exact metadata bytes, not a license approval.
# No F5 entry until its resolver and evidence succeed.
_CANDIDATE_METADATA = {
    'xtts': '2c2d4f6e4f01829949ac9b0426b9fc2f51f5e25d45330e649623f740bdee0ffc',
}
_METADATA_LIMIT = 4 * 1024 * 1024
_SHA = re.compile(r'[a-f0-9]{64}')
_WHEEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]*\.whl')
_TAGS = frozenset(cpython_tags((3, 12), abis=['cp312'], platforms=['win_amd64'])) | frozenset(
    compatible_tags((3, 12), interpreter='cp312', platforms=['win_amd64']))


@dataclass(frozen=True)
class StagedWheelhouse:
    wheelhouse: Path
    requirements: Path
    metadata_sha256: str


def _guard(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ValueError('Unsafe runtime path')
    return info


def _cancel(cancelled):
    if cancelled():
        raise InterruptedError('runtime staging cancelled')


def _read_lock(engine, path, expected):
    if engine not in _ENGINE_PACKAGES or not isinstance(expected, str) or not _SHA.fullmatch(expected):
        raise ValueError('Untrusted runtime identity')
    _guard(path, stat.S_ISREG)
    with path.open('rb') as stream:
        raw = stream.read(_METADATA_LIMIT + 1)
    if len(raw) > _METADATA_LIMIT or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('Runtime metadata digest mismatch')
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get('platform') != 'win32' or not re.match(
            r'^3\.12\.10(?:\s|$)', str(data.get('python', ''))):
        raise ValueError('Unsupported runtime platform or Python version')
    rows = data.get('wheels')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1024:
        raise ValueError('Invalid runtime wheel count')
    names, files, records = {}, set(), []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Invalid runtime wheel record')
        name, version, filename, digest, size = (row.get(k) for k in
            ('name', 'version', 'filename', 'sha256', 'size_bytes'))
        if (not all(isinstance(s, str) for s in (name, version, filename, digest))
                or not _WHEEL.fullmatch(filename) or len(filename) > 200
                or not _SHA.fullmatch(digest) or type(size) is not int or size <= 0):
            raise ValueError('Invalid runtime wheel record')
        wheel_name, wheel_version, _, tags = parse_wheel_filename(filename)
        if (name != canonicalize_name(name) or name != wheel_name or version != str(Version(version))
                or wheel_version != Version(version) or not tags.intersection(_TAGS)
                or name in names or filename.lower() in files):
            raise ValueError('Conflicting or incompatible runtime wheel identity')
        names[name] = version
        files.add(filename.lower())
        records.append((name, version, filename, digest, size))
    required_name, required_version = _ENGINE_PACKAGES[engine]
    if names.get(required_name) != required_version:
        raise ValueError('Incorrect engine dependency lock')
    return sorted(records)


@contextmanager
def stage_runtime_wheelhouse(engine, metadata, source, *, scratch,
                             cancelled=lambda: False, progress_cb=None):
    """Yield only a verified private copy and regenerated exact requirements.

    Never execute wheels here. Cleanup on failure, cancellation or context exit.
    Caller must own scratch; do not treat this as a same-user sandbox.
    """
    _cancel(cancelled)
    expected_metadata_sha256 = _CANDIDATE_METADATA.get(engine)
    if expected_metadata_sha256 is None:
        raise ValueError('No pinned runtime candidate')
    source, scratch = Path(source), Path(scratch)
    _guard(source, stat.S_ISDIR)
    _guard(scratch, stat.S_ISDIR)
    rows = _read_lock(engine, Path(metadata), expected_metadata_sha256)
    if {p.name for p in source.iterdir()} != {r[2] for r in rows}:
        raise ValueError('Unexpected wheelhouse contents')
    total = sum(r[4] for r in rows)
    if shutil.disk_usage(scratch).free < total + 1024 * 1024:
        raise OSError('Insufficient space for private runtime staging')
    done = 0
    with tempfile.TemporaryDirectory(prefix='local-tts-runtime-', dir=scratch) as root:
        root = Path(root)
        wheelhouse = root / 'wheels'
        wheelhouse.mkdir()
        for name, version, filename, expected, size in rows:
            _cancel(cancelled)
            path = source / filename
            if _guard(path, stat.S_ISREG).st_size != size:
                raise ValueError('Runtime wheel size mismatch')
            digest, copied = hashlib.sha256(), 0
            with path.open('rb') as src, (wheelhouse / filename).open('xb') as dst:
                while chunk := src.read(1024 * 1024):
                    _cancel(cancelled)
                    copied += len(chunk)
                    if copied > size:
                        raise ValueError('Runtime wheel size mismatch')
                    digest.update(chunk)
                    dst.write(chunk)
                    done += len(chunk)
                    if progress_cb:
                        progress_cb(done, total)
            _cancel(cancelled)
            if copied != size or digest.hexdigest() != expected:
                raise ValueError('Runtime wheel digest mismatch')
        requirements = root / 'requirements-lock.txt'
        requirements.write_text(''.join(f'{name}=={version} --hash=sha256:{digest}\n'
                                for name, version, _, digest, _ in rows), encoding='utf-8')
        _cancel(cancelled)
        yield StagedWheelhouse(wheelhouse, requirements, expected_metadata_sha256)
