"""Shared, private Qwen selection/install/preview/job bridge.

Candidate pins are evidence identities, not release approval. Queue snapshots
cannot supply executable paths, model identities or grant consent. No public UI
or queue dispatch is enabled before real-engine and redistribution gates.
"""
import hashlib
import os
from pathlib import Path
import stat
import re
import subprocess
import tempfile
import threading
import time

from videotranslator.models import local_packages as packages
from videotranslator.models.local_manifest import QWEN_MANIFESTS
from videotranslator.models.runtime_archive import RuntimeArchivePin, _install_verified_archive, runtime_tree_digest
from videotranslator.pipeline.qwen_job import _PrivateQwenJob
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest, QWEN_VOICES
from videotranslator.tts.qwen_runtime import (
    _install_private_qwen_runtime, _private_runtime_target, _resolve_private_qwen_context,
)
from videotranslator.tts.reference_rights import ReferenceRightsStore

# Actual private portable probe, artifact 18018877238. Archive itself was not
# retained; never execute a rebuilt archive merely because its version matches.
_RUNTIME_PIN = RuntimeArchivePin('f1c5dc90e2d427bdb1984b7813dc600bb4f4cfb066b5e6db19d8a1e507a4461a',
                                 '03e86e3126a9d7af2e69fba4fa09ce4dc614f628dcf345b33378fa9124d32472')
# Exact worker snapshot from verified CI #146 source artifact 18026154373.
# Parent changes require a fresh reviewed source pin if worker code changes.
_SOURCE_REVISION = 'bcd1aea66c45da7247d75431f7cf08ea86c0233c'
_SOURCE_PIN = RuntimeArchivePin('07079472a6c8e81eaf84db68dcafae83bc8d240762c79238866af178e44064cc',
                                'db30d276534ad401879c36562d326da7993124a3e66d871f46639953c9675c83')


# Durable settings contain identifiers only. Authenticity is established later
# by the existing bridge from its own catalog/pins, never by this schema.
def validate_queue_selection(snapshot):
    fields = {'schema', 'engine', 'voice', 'model_sha256', 'model_version',
              'runtime_archive', 'runtime_tree', 'source_revision', 'source_tree',
              'reference_sha256', 'transcript_sha256', 'generation'}
    def hex_id(value, size):
        return type(value) is str and re.fullmatch(r'[0-9a-f]{%d}' % size, value) is not None
    if (type(snapshot) is not dict or set(snapshot) != fields
            or type(snapshot['schema']) is not int or snapshot['schema'] != 1
            or not all(hex_id(snapshot[k], 64) for k in ('model_sha256', 'runtime_archive',
                       'runtime_tree', 'source_tree', 'transcript_sha256'))
            or not all(hex_id(snapshot[k], 40) for k in ('model_version', 'source_revision'))):
        raise ValueError('Некорректная сохранённая идентичность голоса Qwen')
    if snapshot['engine'] == 'qwen_custom':
        valid = (snapshot['voice'] in QWEN_VOICES and snapshot['reference_sha256'] == ''
                 and snapshot['transcript_sha256'] == hashlib.sha256(b'').hexdigest()
                 and snapshot['generation'] is None)
    else:
        valid = (snapshot['engine'] == 'qwen_base' and snapshot['voice'] == 'reference'
                 and hex_id(snapshot['reference_sha256'], 64) and hex_id(snapshot['generation'], 32))
    if not valid:
        raise ValueError('Некорректный выбор голоса Qwen')
    return dict(snapshot)


def _model(engine):
    for manifest in QWEN_MANIFESTS:
        if manifest.engine == engine:
            return packages._item(engine, manifest.version)
    raise LocalTTSError('UNSUPPORTED', 'Движок не принят для приватного маршрута Qwen')


def _runtime_probe(root, *, cancelled=lambda: False):
    from videotranslator.models.local_runtime import _cancel
    from videotranslator.tts.local_worker import private_runtime_env
    deadline = time.monotonic() + 300
    _cancel(cancelled)
    with tempfile.TemporaryDirectory(prefix='.qwen-probe-') as home:
        child = subprocess.Popen([root / 'python.exe', '-I', '-B', '-c',
            'import sys, torch, qwen_tts, importlib.metadata as m; '
            'assert sys.version_info[:3] == (3,13,17) and torch.version.cuda is None; '
            'assert m.version("qwen-tts") == "0.1.1"; assert torch.ones(3).sum().item() == 3'],
            cwd=home, env=private_runtime_env(root, Path(home), os.environ),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
        try:
            while child.poll() is None:
                _cancel(cancelled)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError('Qwen runtime self-test timed out')
                try:
                    child.wait(timeout=min(.1, remaining))
                except subprocess.TimeoutExpired:
                    pass
            _cancel(cancelled)
            if child.returncode != 0:
                raise ValueError('Qwen runtime self-test failed')
        finally:
            if child.poll() is None:
                child.kill()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    raise ValueError('Qwen runtime self-test child did not stop') from None


def _reference_digest(path, cancelled):
    try:
        path = Path(path)
        packages._guard(path, stat.S_ISREG)
        h = hashlib.sha256(); size = 0
        with path.open('rb') as stream:
            while chunk := stream.read(1024 * 1024):
                packages._cancel(cancelled)
                size += len(chunk)
                if size > 64 * 1024**2:
                    raise ValueError('reference limit')
                h.update(chunk)
        if not size:
            raise ValueError('empty reference')
        return h.hexdigest()
    except (OSError, ValueError, TypeError):
        raise LocalTTSError('REFERENCE_REQUIRED', 'Недопустимый образец речи') from None


class PrivateQwenBridge:
    """One internal service for future Tk/WebView2 adapters and queue recovery."""
    def __init__(self, manager):
        self.manager = manager

    def _source(self, *, create=False):
        root = self.manager.root.absolute()
        packages._guard(root, stat.S_ISDIR)
        for name in ('local_tts', 'qwen_source'):
            root = root / name
            if create:
                root.mkdir(exist_ok=True)
            packages._guard(root, stat.S_ISDIR)
        return root / ('source-' + _SOURCE_PIN.tree_sha256)

    def install_source(self, archive, *, cancelled=lambda: False, repair=False):
        with self.manager._exclusive_model_operation():
            return _install_verified_archive(archive, self._source(create=True), _SOURCE_PIN,
                                             lambda stage: None, cancelled=cancelled, repair=repair)

    def install_runtime(self, archive, *, cancelled=lambda: False, repair=False):
        return _install_private_qwen_runtime(self.manager, archive, _RUNTIME_PIN,
                                             lambda stage: _runtime_probe(stage, cancelled=cancelled),
                                             cancelled=cancelled, repair=repair)

    def install_model(self, engine, *, confirmed, source_dir=None, cancelled=lambda: False, progress_cb=None):
        item, _ = _model(engine)
        return packages.prepare(self.manager, engine, item['source_revision'], source_dir=source_dir,
                                license_accepted=confirmed, cancelled=cancelled, progress_cb=progress_cb)

    def remove_model(self, engine, *, confirmed):
        item, _ = _model(engine)
        if confirmed is not True:
            raise LocalTTSError('UNSUPPORTED', 'Удаление модели не подтверждено')
        return packages.remove(self.manager, engine, item['source_revision'])

    def status(self, engine, *, cancelled=lambda: False):
        item, _ = _model(engine)
        with self.manager._exclusive_model_operation():
            state = packages.status(self.manager, engine, item['source_revision'], cancelled=cancelled)
            for name, resolve, pin in (
                ('runtime', lambda: _private_runtime_target(self.manager, _RUNTIME_PIN), _RUNTIME_PIN),
                ('source', self._source, _SOURCE_PIN),
            ):
                try:
                    path = resolve()
                    state[name] = 'verified' if runtime_tree_digest(path, cancelled) == pin.tree_sha256 else 'invalid'
                except FileNotFoundError:
                    state[name] = 'missing'
                except (OSError, ValueError, LocalTTSError):
                    packages._cancel(cancelled)
                    state[name] = 'unverified'
            state['ready'] = False  # public release gate deliberately remains closed
            return state

    def _request(self, engine, voice, text, *, reference=None, transcript='', cancelled=lambda: False, require_license=True):
        item, records = _model(engine)
        if require_license:
            target, _, _ = packages._paths(self.manager, item, records)
            if not packages._consent_valid(target, item):
                raise LocalTTSError('LICENSE_REQUIRED', 'Нет согласия для установленного пакета')
        if (engine == 'qwen_base' and reference is None) or (engine == 'qwen_custom' and reference is not None):
            raise LocalTTSError('REFERENCE_REQUIRED', 'Некорректный образец речи')
        sha = _reference_digest(reference, cancelled) if reference is not None else ''
        request = LocalTTSRequest(text, 'ru', engine, voice, item['sha256'], item['source_revision'],
            True, device='cpu', reference_sha256=sha, reference_authorized=reference is not None,
            reference_text=transcript)
        from videotranslator.tts.qwen_runtime import _validate_qwen_request
        _validate_qwen_request(request, reference)
        return request

    @staticmethod
    def _snapshot(request, generation=None):
        return dict(schema=1, engine=request.engine, voice=request.voice,
            model_sha256=request.model_sha256, model_version=request.model_version,
            runtime_archive=_RUNTIME_PIN.archive_sha256, runtime_tree=_RUNTIME_PIN.tree_sha256,
            source_revision=_SOURCE_REVISION, source_tree=_SOURCE_PIN.tree_sha256,
            reference_sha256=request.reference_sha256,
            transcript_sha256=hashlib.sha256(request.normalized_reference_text.encode('utf-8')).hexdigest(),
            generation=generation)

    def select(self, engine, voice):
        if engine != 'qwen_custom':
            raise LocalTTSError('REFERENCE_REQUIRED', 'Клон требует отдельного подтверждения')
        with self.manager._exclusive_model_operation():
            return self._snapshot(self._request(engine, voice, 'Выбор голоса'))

    def grant_reference(self, reference, transcript, *, confirmed, cancelled=lambda: False):
        if confirmed is not True:
            raise LocalTTSError('REFERENCE_REQUIRED', 'Права на голос не подтверждены')
        with self.manager._exclusive_model_operation():
            request = self._request('qwen_base', 'reference', 'Выбор голоса', reference=reference,
                                    transcript=transcript, cancelled=cancelled)
            generation = ReferenceRightsStore(self.manager).grant(request, reference, confirmed=confirmed,
                                                                   cancelled=cancelled)
            return self._snapshot(request, generation)

    def _restore(self, snapshot, text, reference, transcript, cancelled, *, require_license=True):
        if type(snapshot) is not dict or type(snapshot.get('schema')) is not int:
            raise LocalTTSError('MODEL_IDENTITY', 'Некорректный выбор голоса')
        request = self._request(snapshot.get('engine'), snapshot.get('voice'), text,
                                reference=reference, transcript=transcript, cancelled=cancelled, require_license=require_license)
        generation = snapshot.get('generation')
        if ((request.engine == 'qwen_custom' and generation is not None) or
                (request.engine == 'qwen_base' and (not isinstance(generation, str) or not re.fullmatch(r'[0-9a-f]{32}', generation))) or
                self._snapshot(request, generation) != snapshot):
            raise LocalTTSError('MODEL_IDENTITY', 'Выбор голоса изменён или устарел')
        return request, generation

    def reference_grants(self):
        return ReferenceRightsStore(self.manager).list_selections()

    def revoke_reference(self, snapshot, *, confirmed):
        return ReferenceRightsStore(self.manager).revoke_selection(snapshot, confirmed=confirmed)

    def cancel_and_revoke_reference(self, snapshot, *, confirmed, active_job, stop):
        """For a trusted in-process controller, on a maintenance worker thread.

        Signal only the exact active job before waiting for its store lock.
        Success means the receipt was actually removed, not merely cancellation
        requested. Another process holding the store can still prevent revoke.
        """
        self._signal_active_reference(snapshot, confirmed=confirmed, active_job=active_job, stop=stop)
        return self.revoke_reference(snapshot, confirmed=True)

    def _signal_active_reference(self, snapshot, *, confirmed, active_job, stop):
        from videotranslator.tts.reference_rights import _ReferenceGrant, _identity
        store = ReferenceRightsStore(self.manager)
        identity = store._selection_identity(snapshot)
        if (confirmed is not True or type(active_job) is not _PrivateQwenJob or
                active_job.manager is not self.manager or not isinstance(stop, threading.Event) or
                type(active_job.reference_rights_current) is not _ReferenceGrant or
                active_job.reference_rights_current.generation != snapshot['generation'] or
                _identity(active_job.request) != identity):
            raise LocalTTSError('REFERENCE_REQUIRED', 'Отзыв не соответствует активному заданию')
        stop.set()

    def job(self, snapshot, text, *, reference=None, transcript='', cancelled=lambda: False):
        with self.manager._exclusive_model_operation():
            request, generation = self._restore(snapshot, text, reference, transcript, cancelled)
            source = self._source()
            from videotranslator.tts.qwen_runtime import _verify_qwen_source
            _verify_qwen_source(source, _SOURCE_PIN.tree_sha256, cancelled)
            args = (self.manager, request, reference, _RUNTIME_PIN, source, _SOURCE_REVISION)
            if request.engine == 'qwen_base':
                job = _PrivateQwenJob.from_reference_grant(*args, expected_generation=generation,
                                                         source_tree_sha256=_SOURCE_PIN.tree_sha256)
            else:
                job = _PrivateQwenJob(*args, source_tree_sha256=_SOURCE_PIN.tree_sha256)
            _resolve_private_qwen_context(self.manager, request, reference, runtime_pin=_RUNTIME_PIN,
                source_root=source, source_revision=_SOURCE_REVISION, cancelled=cancelled)
            return job

    def preview(self, snapshot, directory, text, settings, speed, stop, *, reference=None, transcript=''):
        from videotranslator.ui.voice_preview import render_sample
        job = self.job(snapshot, text, reference=reference, transcript=transcript, cancelled=stop.is_set)
        context = job.segment_context(1, text, job.identity(((1, text),)))
        return render_sample(directory, text, job.request.engine, job.request.voice, settings, speed, stop,
                             _qwen_candidate=context)


class _PrivateQwenDispatch:
    # Never serialize or repr the ephemeral reference inputs.
    __slots__ = ('task_id', 'selection', 'reference', 'transcript', 'stop', 'job')

    def __init__(self, task_id, selection, reference, transcript):
        self.task_id, self.selection = task_id, selection
        self.reference, self.transcript = reference, transcript
        self.stop, self.job = None, None


class PrivateQwenQueueController:
    """One-shot in-memory bindings for durable queue jobs; private route only.

    Restart never rehydrates a reference path, transcript, executable or consent
    from JSON. A fresh explicit binding is required even for a Custom selection.
    """
    def __init__(self, service):
        if type(service) is not PrivateQwenBridge:
            raise TypeError('trusted Qwen bridge required')
        self.service = service
        self._lock = threading.Lock()
        self._pending = None
        self._active = None

    @staticmethod
    def _selection(batch):
        from videotranslator.recovery.batch import private_qwen_selection
        try:
            selection = private_qwen_selection(batch)
            task_id = batch.get('batch_id')
            if selection is None or type(task_id) is not str or not task_id:
                raise ValueError('invalid queue identity')
            return task_id, selection
        except (ValueError, TypeError, AttributeError):
            raise LocalTTSError('MODEL_IDENTITY', 'Некорректная задача Qwen') from None

    def bind(self, batch, *, reference=None, transcript=''):
        task_id, selection = self._selection(batch)
        if (type(transcript) is not str or
                (selection['engine'] == 'qwen_base' and (reference is None or not transcript.strip())) or
                (selection['engine'] == 'qwen_custom' and (reference is not None or transcript))):
            raise LocalTTSError('REFERENCE_REQUIRED', 'Повторно предоставьте образец и его текст')
        with self._lock:
            if self._active is not None or self._pending is not None:
                raise LocalTTSError('BUSY', 'Приватная задача Qwen уже привязана')
            self._pending = _PrivateQwenDispatch(task_id, selection, reference, transcript)

    def take(self, batch, stop):
        task_id, selection = self._selection(batch)
        with self._lock:
            pending = self._pending
            if (self._active is not None or pending is None or pending.task_id != task_id
                    or pending.selection != selection or not isinstance(stop, threading.Event)):
                raise LocalTTSError('REFERENCE_REQUIRED', 'Повторно выберите голос Qwen для этой задачи')
            self._pending = None
            pending.stop = stop
            self._active = pending
            return pending

    def resolve(self, dispatch, batch):
        task_id, selection = self._selection(batch)
        with self._lock:
            if (dispatch is not self._active or dispatch.task_id != task_id
                    or dispatch.selection != selection or dispatch.job is not None):
                raise LocalTTSError('MODEL_IDENTITY', 'Устаревшая привязка задачи Qwen')
            reference, transcript = dispatch.reference, dispatch.transcript
        job = self.service.job(selection, 'Проверка задания', reference=reference,
                               transcript=transcript, cancelled=dispatch.stop.is_set)
        with self._lock:
            if dispatch is not self._active or dispatch.stop.is_set() or dispatch.job is not None:
                raise LocalTTSError('CANCELLED', 'Задача Qwen отменена или устарела')
            dispatch.job = job
            dispatch.reference, dispatch.transcript = None, ''
            return job

    def release(self, dispatch):
        with self._lock:
            if dispatch is not None and self._active is dispatch:
                self._active = None
                dispatch.reference, dispatch.transcript, dispatch.job = None, '', None

    def discard(self, task_id):
        with self._lock:
            if self._pending is not None and self._pending.task_id == task_id:
                self._pending = None

    def active_dispatch(self, task_id):
        """Capture the exact current dispatch in trusted owner-side code."""
        with self._lock:
            active = self._active
            return active if active is not None and active.task_id == task_id and active.job is not None else None

    def active_reference_binding(self, task_id, stop):
        """Owner-side identity only; no model-store lock or reference data."""
        with self._lock:
            active = self._active
            if (active is None or active.task_id != task_id or active.stop is not stop
                    or active.job is None or active.selection['engine'] != 'qwen_base'):
                return None
            return active, dict(active.selection)

    def cancel_and_revoke(self, snapshot, *, confirmed, expected_dispatch, record_cancel):
        # Signal and record only the exact active generation under the controller
        # lock. Never signal that Event again after releasing the lock (it may
        # later be reused by an ordinary worker). No model-store lock while here.
        with self._lock:
            active = self._active
            if active is None or active is not expected_dispatch or active.job is None:
                raise LocalTTSError('REFERENCE_REQUIRED', 'Нет соответствующего активного задания Qwen Base')
            self.service._signal_active_reference(snapshot, confirmed=confirmed,
                                                  active_job=active.job, stop=active.stop)
            if record_cancel(active.task_id) is not True:
                raise LocalTTSError('CANCELLED', 'Отмена передана, но не сохранена; отзыв не выполнен')
        return self.service.revoke_reference(snapshot, confirmed=True)
