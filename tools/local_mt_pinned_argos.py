"""Pinned direct Argos pilot for a dedicated isolated runtime process.

No discovery, install, pivot or online fallback. The caller must isolate the
runtime/profile and supply observed package identity; no quality admission.
Full observations before/after inference detect ordinary changes, not malicious
swap-and-restore TOCTOU. Deadline is cooperative, not native cancellation.
"""
from dataclasses import dataclass
from hashlib import sha256
from importlib import metadata
import json
from pathlib import Path
import stat
from time import monotonic

from tools.local_mt_auto_executor import ProviderFailure
from tools.local_mt_contracts import Candidate, Segment
from tools.local_mt_installed_inventory import LocalModelObservation, observe_local_model
from tools.local_mt_provenance import ProvenancedCandidate, RuntimeProvenance, encode_provenance

_VERSIONS = (('argostranslate', '1.11.0'), ('ctranslate2', '4.6.2'),
             ('sentencepiece', '0.2.1'))
_CONFIG = (('device', 'cpu'), ('inter_threads', 1), ('intra_threads', 1),
           ('batch_size', 1), ('compute_type', 'int8_float32'), ('beam_size', 4))
_PAIR = ('en', 'ru')
_FILES = frozenset(('metadata.json', 'sentencepiece.model', 'model/config.json',
                    'model/model.bin', 'model/shared_vocabulary.json'))
_REPARSE = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 1024)


@dataclass
class _Handle:
    owner: object
    row: Segment
    deadline: float
    used: bool = False


class PinnedArgosAdapter:
    """Pilot only; one sequential executor, dedicated process, explicit root."""

    def __init__(self, root, observation, pair, *, clock=monotonic):
        if (pair != _PAIR or type(observation) is not LocalModelObservation
                or observation.model_id != 'argos-en-ru' or observation.pair != _PAIR
                or not observation.file_complete or observation.failure is not None
                or observation.model_revision is not None or not observation.weights_sha256
                or not observation.artifact_sha256
                or frozenset(f.name for f in observation.files) != _FILES):
            raise ValueError('Unsupported or incomplete Argos identity')
        self._root = Path(root).absolute()
        self._observation = observation
        self._clock = clock
        config = dict(_CONFIG)
        config.update(artifact_sha256=observation.artifact_sha256,
                      provider='OPENNMT', sbd='offline-argos-v1')
        digest = sha256(json.dumps(config, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self._proof = RuntimeProvenance(
            'argos-en-ru', None, observation.weights_sha256, 'argos+ctranslate2',
            ';'.join(k+'='+v for k, v in _VERSIONS), 'pinned-argos-v1',
            None, None, None, None, 'pinned-argos-request-config-v1', digest)
        encode_provenance(self._proof)

    def validate_pinned_route(self, pair, provider, kind):
        if (pair, provider, kind) != (_PAIR, 'argos-en-ru', 'local'):
            raise ValueError('Pinned Argos route mismatch')

    def prepare_provenance(self, row):
        if not isinstance(row, Segment):
            raise ValueError('Expected segment')
        return self._proof

    def _deadline(self, deadline):
        if self._clock() >= deadline:
            raise ProviderFailure('TIMEOUT')

    def initiate_pinned(self, row, deadline, supplied):
        if supplied != self._proof or not isinstance(row, Segment):
            raise ProviderFailure('DISPATCH_INVALIDATED')
        self._deadline(deadline)
        return _Handle(self, row, deadline)

    def _verify(self):
        try:
            if observe_local_model('argos', self._root) != self._observation:
                raise ProviderFailure('DISPATCH_INVALIDATED')
            # Reject additional runtime inputs (e.g. optional decoder or SBD
            # files), links, and shared writable hardlinks in the pinned copy.
            for parent, expected in ((self._root, {'metadata.json', 'sentencepiece.model', 'model'}),
                                     (self._root / 'model', {'config.json', 'model.bin', 'shared_vocabulary.json'})):
                if {p.name for p in parent.iterdir()} != expected:
                    raise ProviderFailure('DISPATCH_INVALIDATED')
                for child in parent.iterdir():
                    st = child.lstat()
                    if (stat.S_ISLNK(st.st_mode)
                            or getattr(st, 'st_file_attributes', 0) & _REPARSE
                            or (stat.S_ISREG(st.st_mode) and st.st_nlink != 1)):
                        raise ProviderFailure('DISPATCH_INVALIDATED')
        except OSError as exc:
            raise ProviderFailure('DISPATCH_INVALIDATED') from exc

    def _infer(self, text):
        # Only the isolated worker may call this. No package graph, cached or
        # composite route. Existing offline SBD replaces the native SBD hook.
        from videotranslator.translation.local.argos_engine import (
            OfflineArgosSentencizer, _configure_lock, _require_local_provider,
        )
        from videotranslator.translation.local.sentencepiece_compat import enable_sentencepiece_unicode_paths
        try:
            if tuple((k, metadata.version(k)) for k, _ in _VERSIONS) != _VERSIONS:
                raise ProviderFailure('UNSUPPORTED')
            import argostranslate.settings as settings
            def verify_config():
                _require_local_provider(settings)
                if (any(getattr(settings, k) != v for k, v in _CONFIG)
                        or settings.chunk_type is not settings.ChunkType.MINISBD):
                    raise ProviderFailure('DISPATCH_INVALIDATED')
            with _configure_lock:
                verify_config()
                import argostranslate.translate as module
                from argostranslate.package import Package
                import ctranslate2
                import sentencepiece
                if (ctranslate2.__version__, sentencepiece.__version__) != ('4.6.2', '0.2.1'):
                    raise ProviderFailure('UNSUPPORTED')
                verify_config()
                enable_sentencepiece_unicode_paths()
                previous = module.MiniSBDSentencizer
                try:
                    module.MiniSBDSentencizer = OfflineArgosSentencizer
                    pkg = Package(self._root)
                    if (pkg.from_code, pkg.to_code) != _PAIR or pkg.package_path != self._root:
                        raise ProviderFailure('DISPATCH_INVALIDATED')
                    route = module.PackageTranslation(module.Language('en', 'English'),
                                                      module.Language('ru', 'Russian'), pkg)
                    if (type(route) is not module.PackageTranslation
                            or route.pkg is not pkg
                            or type(route.sentencizer) is not OfflineArgosSentencizer):
                        raise ProviderFailure('DISPATCH_INVALIDATED')
                    result = route.translate(text)
                    verify_config()
                    if (route.pkg is not pkg or route.translator is None
                            or route.translator.device != 'cpu'
                            or route.translator.compute_type != 'int8_float32'):
                        raise ProviderFailure('DISPATCH_INVALIDATED')
                    return result
                finally:
                    module.MiniSBDSentencizer = previous
        except ProviderFailure:
            raise
        except MemoryError as exc:
            raise ProviderFailure('OOM') from exc
        except Exception as exc:
            raise ProviderFailure('UNSUPPORTED') from exc

    def wait_pinned(self, handle, deadline):
        if (type(handle) is not _Handle or handle.owner is not self
                or handle.used or deadline != handle.deadline):
            raise ProviderFailure('DISPATCH_INVALIDATED')
        handle.used = True
        self._deadline(deadline)
        self._verify()
        self._deadline(deadline)
        row = handle.row
        text = self._infer(row.source)
        self._verify()
        self._deadline(deadline)
        if not isinstance(text, str) or not text.strip():
            raise ProviderFailure('INVALID_OUTPUT')
        return ProvenancedCandidate(Candidate(row.id, row.source, row.start_ms,
                                              row.end_ms, text), self._proof)
