"""Read-only pilot bridge for the production v1 translation checkpoint.

A v1 record has no provider, model/runtime, consent receipt or semantic evidence.
Do not promote it to a new receipt, infer a provider, dispatch work, or overwrite
the original. The existing production loader/writer are unchanged. Metadata
checks use v1's path/size/mtime scope, not a cryptographic video identity.
"""
from dataclasses import dataclass, field
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import stat
from types import MappingProxyType

from videotranslator.recovery.translation import translation_segment_key


_MAX_BYTES = 64 * 1024 * 1024
_MAX_SEGMENTS = 200000


def _timing(start, end):
    if type(start) not in (int, float) or type(end) not in (int, float):
        raise ValueError('Invalid legacy timing')
    try:
        start, end = float(start), float(end)
    except OverflowError as exc:
        raise ValueError('Invalid legacy timing') from exc
    if not (isfinite(start) and isfinite(end) and 0 <= start <= end):
        raise ValueError('Invalid legacy timing')
    return start, end


def _text(value):
    if type(value) is not str or value.strip() != value:
        raise ValueError('Noncanonical legacy text')
    value.encode('utf-8', errors='strict')
    return value


@dataclass(frozen=True)
class LegacySegment:
    key: str
    start: float
    end: float
    source: str
    translated: str
    manual: bool
    skip_tts: bool
    provenance: None = field(default=None, init=False)


@dataclass(frozen=True)
class LegacySnapshot:
    schema_version: int
    checkpoint_sha256: str
    input_path: str
    input_size: int
    input_modified_ns: int
    source_language: str
    target_language: str
    segments: tuple[LegacySegment, ...]
    _index: object = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, '_index', MappingProxyType({r.key: r for r in self.segments}))

    def match(self, start, end, source):
        """Match exact timing and text, not just v1's rounded cache key."""
        try:
            start, end = _timing(start, end)
            source = _text(source)
        except (ValueError, TypeError):
            return None
        row = self._index.get(translation_segment_key(start, end, source))
        return row if row is not None and (row.start, row.end, row.source) == (start, end, source) else None


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate legacy JSON field')
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError('Nonfinite legacy JSON value')


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _path_identity(value):
    return os.path.normcase(os.path.abspath(value))


def read_legacy_checkpoint(path, *, input_path, source_lang, target_code):
    """Return a validated compatibility view, None only for absent checkpoint.

    The caller must provide the expected scope and match each source before use.
    A corrupt/mismatched file is an error, never an empty cache. This is not a
    replay or acceptance policy. No files are written and no adapter is called.
    """
    path = Path(path)
    try:
        handle = path.open('rb')
    except FileNotFoundError:
        return None
    with handle:
        checkpoint_stat = os.fstat(handle.fileno())
        if not stat.S_ISREG(checkpoint_stat.st_mode) or checkpoint_stat.st_size > _MAX_BYTES:
            raise ValueError('Legacy checkpoint file limit')
        raw = handle.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES or _signature(os.fstat(handle.fileno())) != _signature(checkpoint_stat):
            raise ValueError('Legacy checkpoint changed or exceeds limit')
    try:
        expected_path = _path_identity(input_path)
        input_stat = os.stat(input_path)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError('Legacy checkpoint input scope unavailable') from exc
    if not stat.S_ISREG(input_stat.st_mode):
        raise ValueError('Invalid legacy input file')
    try:
        data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_pairs,
                          parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError('Invalid legacy checkpoint JSON') from exc
    if (type(data) is not dict or type(data.get('schema_version')) is not int
            or data['schema_version'] != 1):
        raise ValueError('Unsupported legacy checkpoint version')
    scope = data.get('input')
    if (type(scope) is not dict or type(scope.get('path')) is not str or not scope['path']
            or type(scope.get('size')) is not int or type(scope.get('modified_ns')) is not int
            or _path_identity(scope['path']) != expected_path
            or (scope['size'], scope['modified_ns']) != (input_stat.st_size, input_stat.st_mtime_ns)
            or type(source_lang) is not str or not source_lang
            or type(target_code) is not str or not target_code
            or (data.get('source_language'), data.get('target_language')) != (source_lang, target_code)):
        raise ValueError('Legacy checkpoint scope mismatch')
    rows = data.get('segments')
    if type(rows) is not list or len(rows) > _MAX_SEGMENTS:
        raise ValueError('Invalid legacy segment list')
    seen = set()
    segments = []
    for row in rows:
        if type(row) is not dict:
            raise ValueError('Invalid legacy segment')
        start, end = _timing(row.get('start'), row.get('end'))
        source, translated = _text(row.get('source')), _text(row.get('translated'))
        key = row.get('key')
        if type(key) is not str or key != translation_segment_key(start, end, source) or key in seen:
            raise ValueError('Invalid or duplicate legacy segment identity')
        manual, skip_tts = row.get('manual', False), row.get('skip_tts', False)
        if type(manual) is not bool or type(skip_tts) is not bool:
            raise ValueError('Invalid legacy flags')
        seen.add(key)
        segments.append(LegacySegment(key, start, end, source, translated, manual, skip_tts))
    try:
        if (_signature(path.stat()) != _signature(checkpoint_stat)
                or _signature(os.stat(input_path)) != _signature(input_stat)):
            raise ValueError('Legacy checkpoint or input changed while reading')
    except OSError as exc:
        raise ValueError('Legacy checkpoint or input no longer available') from exc
    return LegacySnapshot(1, sha256(raw).hexdigest(), expected_path, input_stat.st_size,
                          input_stat.st_mtime_ns, source_lang, target_code, tuple(segments))
