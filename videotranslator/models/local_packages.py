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

from videotranslator.models.local_manifest import QWEN_MANIFESTS, get_local_manifest, verify_model_file
from videotranslator.tts.local_contract import LocalTTSError

_VERSIONS = {'silero': 'v5_6_ru', 'xtts': 'v2.0.2',
             'f5': '4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914'}
_VERSIONS.update({manifest.engine: manifest.version for manifest in QWEN_MANIFESTS})
_CONSENT_FILE = '.license-consent.json'
_CONSENT_LIMIT = 8192


def _license_terms(item):
    if item['engine'] in ('silero', 'qwen_custom', 'qwen_base'):
        manifest = get_local_manifest(item['engine'], item['source_revision'])
        return [[manifest.license_id, manifest.license_url]]
    if item['engine'] == 'xtts':
        return [['CPML-1.0.0', 'https://huggingface.co/coqui/XTTS-v2/blob/6b5c4844e7dcd49d8c160fcd3c9a6e87de213fbe/LICENSE.txt']]
    return [['CC-BY-NC-SA-4.0', 'https://huggingface.co/hotstone228/F5-TTS-Russian/tree/4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914'],
            ['MIT', 'https://huggingface.co/charactr/vocos-mel-24khz/tree/0feb3fdd929bcd6649e0e7c5a688cf7dd012ef21']]


def _consent_bytes(item):
    # Deterministic receipt binds an explicit choice to this package identity and
    # declared terms. It is local state, not signed proof of a user's legal rights.
    return json.dumps({'schema': 1, 'accepted': True, 'engine': item['engine'],
                       'version': item['source_revision'], 'package_sha256': item['sha256'],
                       'terms': _license_terms(item)}, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')


def _consent_valid(directory, item):
    receipt = directory / _CONSENT_FILE
    try:
        if not _guard(receipt, stat.S_ISREG, missing=True):
            return False
        with receipt.open('rb') as stream:
            return stream.read(_CONSENT_LIMIT + 1) == _consent_bytes(item)
    except (OSError, LocalTTSError):
        return False


def _write_consent(staging, item):
    part = staging / (_CONSENT_FILE + '.part')
    part.unlink(missing_ok=True)
    try:
        with part.open('xb') as stream:
            stream.write(_consent_bytes(item))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(part, staging / _CONSENT_FILE)
    finally:
        part.unlink(missing_ok=True)


def package_records(engine, version):
    if engine in ('silero', 'qwen_custom', 'qwen_base'):
        return get_local_manifest(engine, version).files
    from videotranslator.tts.local_clone import trusted_clone_files
    return trusted_clone_files(engine, version)[1]


def _item(engine, version):
    if not isinstance(engine, str) or _VERSIONS.get(engine) != version or engine not in _VERSIONS:
        raise LocalTTSError('MODEL_IDENTITY', 'Неизвестная версия модели')
    records = package_records(engine, version)
    _package_layout(records)
    identity = [(r.name, r.size_bytes, r.sha256, r.url) for r in records]
    digest = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
    return {'id': 'local-tts-' + engine, 'engine': engine, 'type': 'local_tts',
            'source_revision': version, 'sha256': digest}, records


# Candidate-only V3 identity: the three pinned upstream weight pointers are
# a lower bound, not an approved install manifest or verified runtime.
_CHATTERBOX_V3_REVISION = '5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18'
_CHATTERBOX_V3_MIN_BYTES = 1056381804 + 2143989928 + 5695784


def is_local_candidate_id(model_id):
    # Keep retired IDs blocked even after removing their catalog rows.
    return isinstance(model_id, str) and model_id in {
        'local-tts-' + engine for engine in (*_VERSIONS, 'chatterbox')}


def describe_local_candidates():
    """Commercial candidates for both UIs; no install, disk scan or runtime probe."""
    names = {
        'qwen_custom': ('Qwen3-TTS CustomVoice', 'Готовые голоса; качество русской речи ещё проверяется'),
        'qwen_base': ('Qwen3-TTS Base', 'Клонирование по разрешённому образцу и его тексту'),
        'chatterbox': ('Chatterbox Multilingual V3', 'Клонирование; совместимость V3 ещё не подтверждена'),
    }
    rows = []
    for engine, (name, quality) in names.items():
        if engine == 'chatterbox':
            version = _CHATTERBOX_V3_REVISION
            size = _CHATTERBOX_V3_MIN_BYTES
            terms = [['MIT', 'https://huggingface.co/ResembleAI/chatterbox/blob/' + version + '/README.md']]
            size_note = f'не менее {size / 1_000_000:.1f} МБ веса; состав пакета уточняется'
            disk_note = f'не менее {size / 1_000_000:.1f} МБ + дополнительные файлы и runtime'
            status = 'V3 runtime не подтверждён'
        else:
            version = _VERSIONS[engine]
            item, records = _item(engine, version)
            terms = _license_terms(item)
            size = sum(record.size_bytes for record in records)
            size_note = f'{size / 1_000_000:.1f} МБ веса; runtime отдельно'
            disk_note = f'не менее {size / 1_000_000:.1f} МБ + runtime'
            status = 'Приёмка runtime и качества не завершена'
        rows.append(dict(id='local-tts-' + engine, name=name, engine=engine, type='local_tts_candidate',
                         quality=quality, version=version, size_bytes=size,
                         size_download_mb=size / 1_000_000, size_disk_mb=size / 1_000_000,
                         size_note=size_note, disk_note=disk_note,
                         license_note='Лицензия модели: ' + ' / '.join(t[0] for t in terms) +
                                      '; условия runtime ещё проверяются',
                         license_terms=terms, status=status,
                         installed=False, ready=False, read_only=True))
    return rows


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


def _package_layout(records):
    """Exact allowed paths, including transaction files, with no case aliases."""
    layout = {}
    aliases = {}

    def add(name, kind):
        folded = name.casefold()
        if folded in aliases:
            if aliases[folded] == name and layout[name] == kind == stat.S_ISDIR:
                return
            raise LocalTTSError('MODEL_INTEGRITY', 'Конфликт путей файлов модели')
        aliases[folded] = name
        layout[name] = kind

    for name in ('.staging_manifest.json', _CONSENT_FILE, _CONSENT_FILE + '.part'):
        add(name, stat.S_ISREG)
    for record in records:
        parts = record.name.split('/')
        for index in range(1, len(parts)):
            add('/'.join(parts[:index]), stat.S_ISDIR)
        add(record.name, stat.S_ISREG)
        add(record.name + '.part', stat.S_ISREG)
    return layout


def _check_tree(directory, layout):
    if not _guard(directory, stat.S_ISDIR, missing=True):
        return
    pending = [(directory, '')]
    while pending:
        parent, prefix = pending.pop()
        for path in parent.iterdir():
            name = prefix + path.name
            kind = layout.get(name)
            if kind is None:
                raise LocalTTSError('MODEL_INTEGRITY', 'Посторонние файлы в папке модели')
            _guard(path, kind)
            if kind == stat.S_ISDIR:
                pending.append((path, name + '/'))


def _record_path(directory, name, *, create=False):
    _guard(directory, stat.S_ISDIR)
    parts = name.split('/')
    parent = directory
    for part in parts[:-1]:
        parent = parent / part
        if create and not _guard(parent, stat.S_ISDIR, missing=True):
            parent.mkdir()
        _guard(parent, stat.S_ISDIR)
    return parent / parts[-1]


def _paths(manager, item, records):
    target = manager._item_path(item)
    for path in (manager.root, manager.root / 'local_tts', target.parent):
        _guard(path, stat.S_ISDIR, missing=True)
    paths = (target, manager._transaction_staging_path(item), manager._transaction_backup_path(item))
    layout = _package_layout(records)
    for directory in paths:
        _check_tree(directory, layout)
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
        path = _record_path(source_dir, record.name)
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
    dest = _record_path(staging, record.name, create=True)
    part = dest.with_name(dest.name + '.part')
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


def _recover_one(manager, item, records, cancelled=lambda: False):
    _cancel(cancelled)
    target, _, backup = _paths(manager, item, records)
    marker = target / '.staging_manifest.json'

    def verified(directory):
        valid = all(verify_model_file(directory / r.name, r, cancelled=cancelled) for r in records)
        _cancel(cancelled)
        return valid

    target_verified = False
    if backup.exists():
        if not target.exists():
            if not verified(backup):
                return False
            _cancel(cancelled)
            os.replace(backup, target)
            target_verified = True
        elif verified(target) and _consent_valid(target, item):
            _cancel(cancelled)
            shutil.rmtree(backup)
            target_verified = True
        else:
            # Keep both copies. Do not silently discard a possible last good copy.
            return False
    if marker.exists():
        if not target_verified and not verified(target):
            return False
        _cancel(cancelled)
        marker.unlink(missing_ok=True)
    return True


def recover_interrupted(manager, *, cancelled=lambda: False):
    """Recover under the existing store lock; report preserved ambiguous copies."""
    errors = []
    for engine, version in _VERSIONS.items():
        _cancel(cancelled)
        parent = manager.root / 'local_tts' / engine
        if not parent.exists() and not parent.is_symlink():
            continue
        try:
            item, records = _item(engine, version)
            if not _recover_one(manager, item, records, cancelled):
                errors.append({'engine': engine, 'code': 'MODEL_INTEGRITY'})
        except LocalTTSError as exc:
            if exc.code == 'CANCELLED':
                raise
            errors.append({'engine': engine, 'code': exc.code})
        except OSError:
            errors.append({'engine': engine, 'code': 'OUTPUT_FAILED'})
    return errors


def _status(target, item, records, cancelled):
    _cancel(cancelled)
    if not target.is_dir():
        state = 'missing'
    else:
        valid = all(verify_model_file(target / r.name, r, cancelled=cancelled) for r in records)
        _cancel(cancelled)
        state = 'verified' if valid else 'invalid'
    return {'model_files': state, 'runtime': 'unverified', 'ready': False,
            'size_bytes': sum(r.size_bytes for r in records),
            'license_accepted': state == 'verified' and _consent_valid(target, item),
            'license_terms': _license_terms(item)}


def status(manager, engine, version, *, cancelled=lambda: False):
    item, records = _item(engine, version)
    with manager._exclusive_model_operation():
        target, _, _ = _paths(manager, item, records)
        return _status(target, item, records, cancelled)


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
        _cancel(cancelled)
        _write_consent(staging, item)

    def validate(staging):
        _check_tree(staging, _package_layout(records))
        if not all(verify_model_file(staging / r.name, r, cancelled=cancelled) for r in records):
            _cancel(cancelled)
            raise LocalTTSError('MODEL_INTEGRITY', 'Не удалось проверить подготовленные файлы модели')
        if not _consent_valid(staging, item):
            raise LocalTTSError('LICENSE_REQUIRED', 'Не удалось сохранить согласие на условия модели')
        _cancel(cancelled)

    try:
        with manager._exclusive_model_operation():
            target, staging, backup = _paths(manager, item, records)
            _cancel(cancelled)
            _recover_one(manager, item, records, cancelled)
            _cancel(cancelled)
            if backup.exists():
                raise LocalTTSError('MODEL_INTEGRITY', 'Сохранена предыдущая копия модели; требуется явное удаление или восстановление')
            if source_dir is not None and any(source_dir.resolve() == p.resolve() for p in (target, staging, backup)):
                raise LocalTTSError('MODEL_INTEGRITY', 'Выберите внешнюю папку импорта')
            if shutil.disk_usage(manager.root).free < total + 1024 * 1024:
                raise LocalTTSError('OUTPUT_FAILED', 'Недостаточно места для установки модели')
            manager._transactional_directory_install(item, build, validate)
            # Publication is the commit point; do not report cancellation after it.
            return _status(target, item, records, lambda: False)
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
