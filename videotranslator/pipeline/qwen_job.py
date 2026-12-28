"""Private job owner. Never constructed from GUI settings or a queue manifest."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
import re
import tempfile

from videotranslator.core.cancel import CancelledError
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest
from videotranslator.tts.reference_rights import ReferenceRightsStore, _ReferenceGrant, _check_reference_grant
from videotranslator.tts.qwen_runtime import (
    _private_runtime_target, _validate_qwen_request, _verify_qwen_cache_trust, _verify_qwen_source,
)


@dataclass(frozen=True)
class _PrivateQwenJob:
    manager: object
    request: LocalTTSRequest
    reference_path: Path | None
    runtime_pin: object
    source_root: Path
    source_revision: str
    reference_rights_current: object = None
    source_tree_sha256: str | None = None

    def __post_init__(self):
        _validate_qwen_request(self.request, self.reference_path)
        if not re.fullmatch(r'[0-9a-f]{40}', self.source_revision):
            raise LocalTTSError('RUNTIME_MISSING', 'Не задана исходная ревизия Qwen')
        if self.request.engine == 'qwen_base' and not callable(self.reference_rights_current):
            raise LocalTTSError('REFERENCE_REQUIRED', 'Нет источника актуального подтверждения прав на голос')
        if type(self.reference_rights_current) is _ReferenceGrant:
            _check_reference_grant(self.reference_rights_current, self.manager, self.request)
        object.__setattr__(self, 'source_root', Path(self.source_root).absolute())
        if self.reference_path is not None:
            object.__setattr__(self, 'reference_path', Path(self.reference_path).absolute())

    @classmethod
    def from_reference_grant(cls, manager, request, reference_path, runtime_pin,
                             source_root, source_revision, *, expected_generation, source_tree_sha256=None):
        grant = ReferenceRightsStore(manager).resolve(request, expected_generation)
        return cls(manager, request, reference_path, runtime_pin, source_root,
                   source_revision, reference_rights_current=grant, source_tree_sha256=source_tree_sha256)

    def _check_rights(self):
        if type(self.reference_rights_current) is _ReferenceGrant:
            _check_reference_grant(self.reference_rights_current, self.manager, self.request)
            return
        if self.request.engine == 'qwen_base' and self.reference_rights_current() is not True:
            raise LocalTTSError('REFERENCE_REQUIRED', 'Подтверждение прав на голос отозвано')

    def identity(self, plan):
        """Use actual normalized per-segment inputs; never restore a saved pin."""
        segments = []
        for index, text in plan:
            request = replace(self.request, text=text)
            _validate_qwen_request(request, self.reference_path)
            segments.append([index, request.fingerprint()])
        identity = {'schema': 1, 'source_revision': self.source_revision,
                'runtime_archive': self.runtime_pin.archive_sha256,
                'runtime_tree': self.runtime_pin.tree_sha256,
                'segments': segments}
        if self.source_tree_sha256 is not None:
            identity['source_tree'] = self.source_tree_sha256
        if type(self.reference_rights_current) is _ReferenceGrant:
            identity['reference_grant_generation'] = self.reference_rights_current.generation
        return identity

    def segment_context(self, index, text, identity):
        self._check_rights()
        if self.source_tree_sha256 is not None and identity.get('source_tree') != self.source_tree_sha256:
            raise LocalTTSError('MODEL_INTEGRITY', 'Исходный код worker изменён')
        request = replace(self.request, text=text)
        _validate_qwen_request(request, self.reference_path)
        if (type(self.reference_rights_current) is _ReferenceGrant and
                identity.get('reference_grant_generation') != self.reference_rights_current.generation):
            raise LocalTTSError('REFERENCE_REQUIRED', 'Задание использует прежнее согласие на голос')
        if [index, request.fingerprint()] not in identity['segments']:
            raise LocalTTSError('MODEL_INTEGRITY', 'Сегмент Qwen не соответствует заданию')
        context = dict(request=request, manager=self.manager, reference_path=self.reference_path,
                    runtime_root=_private_runtime_target(self.manager, self.runtime_pin),
                    runtime_pin=self.runtime_pin, source_root=self.source_root,
                    source_revision=self.source_revision)
        if self.source_tree_sha256 is not None:
            context["source_tree_sha256"] = self.source_tree_sha256
        if type(self.reference_rights_current) is _ReferenceGrant:
            context["reference_grant"] = self.reference_rights_current
        return context

    @contextmanager
    def authorize(self, cancel):
        """Guard recovery/atomic publication with current store state, not a saved receipt."""
        try:
            with self.manager._exclusive_model_operation():
                self._check_rights()
                if cancel.is_set():
                    raise CancelledError()
                _verify_qwen_source(self.source_root, self.source_tree_sha256, cancel.is_set)
                runtime = _private_runtime_target(self.manager, self.runtime_pin)
                with tempfile.TemporaryDirectory(prefix='.qwen-job-') as scratch:
                    _verify_qwen_cache_trust(self.request, self.manager, self.reference_path,
                                             runtime, self.runtime_pin, Path(scratch), cancel.is_set)
                self._check_rights()
                if cancel.is_set():
                    raise CancelledError()
                yield
        except LocalTTSError as exc:
            if exc.code == 'CANCELLED':
                raise CancelledError() from None
            raise
