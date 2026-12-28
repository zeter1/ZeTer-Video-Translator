"""Private persisted voice rights, distinct from model license acceptance.

The caller must obtain an explicit owner confirmation of rights and transcript.
This store records that choice, not legal proof or protection against another
process running as the same user. Queue data can only name a generation, never
grant one. No reference paths, raw audio, or plaintext transcript are stored.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from videotranslator.models.local_packages import _guard, _item
from videotranslator.tts.clone_runtime import _reference_duration
from videotranslator.tts.local_clone import _copy_checked, _cancel
from videotranslator.tts.local_contract import LocalTTSError


def _denied():
    return LocalTTSError('REFERENCE_REQUIRED', 'Нет актуального подтверждения прав на голос и текст образца')


def _encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':')).encode('utf-8')


def _identity(request):
    from videotranslator.tts.qwen_runtime import _validate_qwen_request
    if request.engine != 'qwen_base':
        raise _denied()
    _validate_qwen_request(request, True)
    item, _ = _item(request.engine, request.model_version)
    if request.model_sha256 != item['sha256']:
        raise _denied()
    return {'schema': 1, 'engine': request.engine, 'version': request.model_version,
            'package_sha256': request.model_sha256, 'reference_sha256': request.reference_sha256,
            'transcript_sha256': hashlib.sha256(request.normalized_reference_text.encode('utf-8')).hexdigest()}


def _generation(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{32}', value) is not None


class ReferenceRightsStore:
    def __init__(self, manager):
        self.manager = manager

    def _path(self, identity, *, create=False):
        _guard(self.manager.root, stat.S_ISDIR)
        folder = self.manager.root / '.reference-rights'
        if not _guard(folder, stat.S_ISDIR, missing=True):
            if not create:
                return None
            folder.mkdir(mode=0o700)
            _guard(folder, stat.S_ISDIR)
        return folder / (hashlib.sha256(_encode(identity)).hexdigest() + '.json')

    def _read(self, identity):
        path = self._path(identity)
        if path is None or not _guard(path, stat.S_ISREG, missing=True):
            return None
        with path.open('rb') as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return None
        value = json.loads(raw)
        if not isinstance(value, dict):
            return None
        token = value.get('generation')
        if not _generation(token) or raw != _encode(dict(identity, generation=token, confirmed=True)):
            return None
        return token

    def current(self, request):
        try:
            identity = _identity(request)
            with self.manager._exclusive_model_operation():
                return self._read(identity)
        except (LocalTTSError, OSError, ValueError, UnicodeError, RuntimeError):
            return None

    def is_current(self, request, expected_generation):
        return _generation(expected_generation) and self.current(request) == expected_generation

    def grant(self, request, reference_path, *, confirmed, cancelled=lambda: False):
        """Record an explicit, fresh choice; re-grant invalidates old generations."""
        if confirmed is not True:
            raise _denied()
        identity = _identity(request)
        try:
            with self.manager._exclusive_model_operation():
                _cancel(cancelled)
                with tempfile.TemporaryDirectory(prefix='.reference-confirm-') as scratch:
                    source = Path(reference_path)
                    _guard(source, stat.S_ISREG)
                    copy = Path(scratch) / 'reference.wav'
                    _copy_checked(source, copy, request.reference_sha256, 64 * 1024**2,
                                  False, 'REFERENCE_REQUIRED', cancelled)
                    _reference_duration(copy)
                _cancel(cancelled)
                path = self._path(identity, create=True)
                _guard(path, stat.S_ISREG, missing=True)
                token = secrets.token_hex(16)
                fd, name = tempfile.mkstemp(prefix='.grant-', dir=path.parent)
                try:
                    with os.fdopen(fd, 'wb') as stream:
                        stream.write(_encode(dict(identity, generation=token, confirmed=True)))
                        stream.flush()
                        os.fsync(stream.fileno())
                    _cancel(cancelled)
                    os.replace(name, path)
                finally:
                    Path(name).unlink(missing_ok=True)
                return token
        except LocalTTSError:
            raise
        except (OSError, ValueError, RuntimeError, TypeError):
            raise _denied() from None

    def revoke(self, request, *, expected_generation):
        """Do not let a stale dialog revoke a newer authorization."""
        if not _generation(expected_generation):
            return False
        return self._revoke_identity(_identity(request), expected_generation)

    @staticmethod
    def _selection_identity(snapshot):
        if (type(snapshot) is not dict or type(snapshot.get('schema')) is not int or
                snapshot['schema'] != 1 or snapshot.get('engine') != 'qwen_base' or
                snapshot.get('voice') != 'reference'):
            raise _denied()
        for field, pattern in (('model_version', r'[0-9a-f]{40}'),
                               ('model_sha256', r'[0-9a-f]{64}'),
                               ('reference_sha256', r'[0-9a-f]{64}'),
                               ('transcript_sha256', r'[0-9a-f]{64}')):
            value = snapshot.get(field)
            if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
                raise _denied()
        if not _generation(snapshot.get('generation')):
            raise _denied()
        return {'schema': 1, 'engine': 'qwen_base', 'version': snapshot['model_version'],
                'package_sha256': snapshot['model_sha256'],
                'reference_sha256': snapshot['reference_sha256'],
                'transcript_sha256': snapshot['transcript_sha256']}

    def list_selections(self):
        """List canonical current receipts without paths, transcripts or runtime pins."""
        selections = []
        try:
            with self.manager._exclusive_model_operation():
                _guard(self.manager.root, stat.S_ISDIR)
                folder = self.manager.root / '.reference-rights'
                if not _guard(folder, stat.S_ISDIR, missing=True):
                    return selections
                for path in sorted(folder.glob('*.json')):
                    if not re.fullmatch(r'[0-9a-f]{64}\.json', path.name):
                        continue
                    _guard(path, stat.S_ISREG)
                    with path.open('rb') as stream:
                        raw = stream.read(8193)
                    if len(raw) > 8192:
                        raise _denied()
                    row = json.loads(raw)
                    if type(row) is not dict:
                        raise _denied()
                    selection = dict(schema=row.get('schema'), engine=row.get('engine'), voice='reference',
                        model_version=row.get('version'), model_sha256=row.get('package_sha256'),
                        reference_sha256=row.get('reference_sha256'), transcript_sha256=row.get('transcript_sha256'),
                        generation=row.get('generation'))
                    identity = self._selection_identity(selection)
                    if self._path(identity) != path or self._read(identity) != selection['generation']:
                        raise _denied()
                    selections.append(selection)
                return selections
        except (OSError, ValueError, UnicodeError, RuntimeError, TypeError):
            raise _denied() from None

    def revoke_selection(self, snapshot, *, confirmed):
        """Deletion only: obsolete runtime pins and missing sample/model do not prevent it."""
        if confirmed is not True:
            raise _denied()
        return self._revoke_identity(self._selection_identity(snapshot), snapshot['generation'])

    def _revoke_identity(self, identity, expected_generation):
        try:
            with self.manager._exclusive_model_operation():
                if self._read(identity) != expected_generation:
                    return False
                path = self._path(identity)
                _guard(path, stat.S_ISREG)
                path.unlink()
                return True
        except (OSError, ValueError, RuntimeError):
            raise _denied() from None

    def resolve(self, request, expected_generation):
        if not self.is_current(request, expected_generation):
            raise _denied()
        return _ReferenceGrant(self, request, expected_generation)


@dataclass(frozen=True)
class _ReferenceGrant:
    store: ReferenceRightsStore
    request: object
    generation: str

    def matches(self, manager, request):
        return self.store.manager is manager and _identity(self.request) == _identity(request)

    def __call__(self):
        return self.store.is_current(self.request, self.generation)


def _check_reference_grant(grant, manager, request):
    """Optional only on legacy private development routes; public routes stay closed."""
    if grant is not None and (type(grant) is not _ReferenceGrant or
                              not grant.matches(manager, request) or not grant()):
        raise _denied()
