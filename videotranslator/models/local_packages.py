"""Internal preparation of pinned model files, never a runtime readiness claim."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import urllib.request
from urllib.parse import urlsplit

from videotranslator.models.local_manifest import get_local_manifest, verify_model_file
from videotranslator.tts.local_contract import LocalTTSError

_VERSIONS = {'silero': 'v5_6_ru', 'xtts': 'v2.0.2',
             'f5': '4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914'}


def package_records(engine, version):
    if engine == 'silero':
        return get_local_manifest(engine, version).files
    from videotranslator.tts.local_clone import trusted_clone_files
    return trusted_clone_files(engine, version)[1]


def _item(engine, version):
    if not isinstance(engine, str) or _VERSIONS.get(engine) != version or engine not in _VERSIONS:
        raise LocalTTSError('MODEL_IDENTITY', 'Неизвестная версия модели')
    records = package_records(engine, version)
    identity = [(r.name, r.size_bytes, r.sha256, r.url) for r in records]
    digest = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
    return {'id': 'local-tts-' + engine, 'engine': engine, 'type': 'local_tts',
            'source_revision': version, 'sha256': digest}, records


def _guard(path, kind, *, missing=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return False
        raise LocalTTSError('MODEL_MISSING', 'Файл модели отсутствует') from None
    if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
            or not kind(info.st_mode)):
        raise LocalTTSError('MODEL_INTEGRITY', 'Недопустимый путь локальной модели')
    return True


def _paths(manager, item, records):
    target = manager._item_path(item)
    for path in (manager.root, manager.root / 'local_tts', target.parent):
        _guard(path, stat.S_ISDIR, missing=True)
    paths = (target, manager._transaction_staging_path(item), manager._transaction_backup_path(item))
    allowed = {r.name for r in records} | {r.name + '.part' for r in records} | {'.staging_manifest.json'}
    for directory in paths:
        if _guard(directory, stat.S_ISDIR, missing=True):
            for path in directory.iterdir():
                if path.name not in allowed:
                    raise LocalTTSError('MODEL_INTEGRITY', 'Посторонние файлы в папке модели')
                _guard(path, stat.S_ISREG)
    return paths


def _cancel(cancelled):
    if cancelled():
        raise LocalTTSError('CANCELLED', 'Подготовка модели отменена')


def _https(url):
    p = urlsplit(url)
    if p.scheme != 'https' or not p.hostname or p.username is not None or p.password is not None or p.port not in (None, 443):
        raise LocalTTSError('MODEL_INTEGRITY', 'Недопустимый адрес модели')


class _HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@contextmanager
def _source(record, source_dir):
    if source_dir is not None:
        _guard(source_dir, stat.S_ISDIR)
        path = source_dir / record.name
        _guard(path, stat.S_ISREG)
        with path.open('rb') as stream:
            yield stream
    else:
        _https(record.url)
        opener = urllib.request.build_opener(_HTTPSRedirect())
        with opener.open(urllib.request.Request(record.url, headers={'User-Agent': 'VideoTranslator/LocalTTS'}), timeout=45) as stream:
            _https(stream.geturl())
            yield stream


def _copy(record, staging, source_dir, cancelled, progress):
    dest = staging / record.name
    part = staging / (record.name + '.part')
    part.unlink(missing_ok=True)
    digest = hashlib.sha256()
    size = 0
    try:
        _cancel(cancelled)
        with _source(record, source_dir) as src, part.open('xb') as out:
            while chunk := src.read(1024 * 1024):
                _cancel(cancelled)
                size += len(chunk)
                if size > record.size_bytes:
                    raise LocalTTSError('MODEL_INTEGRITY', 'Размер модели не совпадает')
                out.write(chunk)
                digest.update(chunk)
                progress(len(chunk))
            out.flush()
            os.fsync(out.fileno())
        _cancel(cancelled)
        if size != record.size_bytes or digest.hexdigest() != record.sha256:
            raise LocalTTSError('MODEL_INTEGRITY', 'Контрольная сумма или размер модели не совпадает')
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)


def _status(target, records, cancelled):
    _cancel(cancelled)
    if not target.is_dir():
        state = 'missing'
    else:
        valid = all(verify_model_file(target / r.name, r, cancelled=cancelled) for r in records)
        _cancel(cancelled)
        state = 'verified' if valid else 'invalid'
    return {'model_files': state, 'runtime': 'unverified', 'ready': False,
            'size_bytes': sum(r.size_bytes for r in records)}


def status(manager, engine, version, *, cancelled=lambda: False):
    item, records = _item(engine, version)
    with manager._exclusive_model_operation():
        target, _, _ = _paths(manager, item, records)
        return _status(target, records, cancelled)


def prepare(manager, engine, version, *, source_dir=None, license_accepted=False,
            cancelled=lambda: False, progress_cb=None):
    if license_accepted is not True:
        raise LocalTTSError('LICENSE_REQUIRED', 'Необходимо принять условия модели')
    item, records = _item(engine, version)
    source_dir = Path(source_dir) if source_dir is not None else None
    total = sum(r.size_bytes for r in records)
    done = 0

    def progress(amount):
        nonlocal done
        done += amount
        if progress_cb:
            progress_cb(done, total)

    def build(staging):
        for record in records:
            _copy(record, staging, source_dir, cancelled, progress)

    def validate(staging):
        if not all(verify_model_file(staging / r.name, r, cancelled=cancelled) for r in records):
            _cancel(cancelled)
            raise LocalTTSError('MODEL_INTEGRITY', 'Не удалось проверить подготовленные файлы модели')
        _cancel(cancelled)

    try:
        with manager._exclusive_model_operation():
            target, staging, backup = _paths(manager, item, records)
            _cancel(cancelled)
            if source_dir is not None and any(source_dir.resolve() == p.resolve() for p in (target, staging, backup)):
                raise LocalTTSError('MODEL_INTEGRITY', 'Выберите внешнюю папку импорта')
            if shutil.disk_usage(manager.root).free < total + 1024 * 1024:
                raise LocalTTSError('OUTPUT_FAILED', 'Недостаточно места для установки модели')
            manager._transactional_directory_install(item, build, validate)
            # Publication is the commit point; do not report cancellation after it.
            return _status(target, records, lambda: False)
    except OSError:
        raise LocalTTSError('OUTPUT_FAILED', 'Не удалось подготовить файлы модели') from None


def remove(manager, engine, version):
    item, records = _item(engine, version)
    with manager._exclusive_model_operation():
        removed = False
        for directory in _paths(manager, item, records):
            if directory.exists():
                shutil.rmtree(directory)
                removed = True
        return removed
