"""Disposable Windows candidate build; no model weights or public runtime distribution."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from videotranslator.models.local_runtime import _CANDIDATE_METADATA, _read_lock
from videotranslator.models.runtime_archive import (
    RuntimeArchivePin, _install_verified_archive, runtime_tree_digest)
from tools.lock_local_tts_runtime import build_lock
from videotranslator.tts.local_worker import private_runtime_env

PYTHON_URL = 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip'
# Official CPython SPDX SBOM, SPDXRef-PACKAGE-cpython (not a signature check).
PYTHON_SHA = '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'
DOCOPT_URL = 'https://files.pythonhosted.org/packages/a2/55/8f8cab2afd404cf578136ef2cc5dfb50baa1761b68c9da1fb1e4eed343c9/docopt-0.6.2.tar.gz'
DOCOPT_SHA = '49b3a825280bd66b3aa83585ef59c4a8c82f2c8a522dbe754a8bc8d08c85c491'
CPU = {'torch', 'torchaudio', 'torchvision'}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fetch(url, path, expected, limit):
    with urllib.request.urlopen(url, timeout=30) as src, path.open('xb') as dst:
        if src.url != url:
            raise ValueError('Unexpected download redirect')
        remaining = limit
        while chunk := src.read(1024 * 1024):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError('Download exceeds bound')
            dst.write(chunk)
    if digest(path) != expected:
        raise ValueError('Download digest mismatch')


def unpack_python(archive, target):
    if digest(archive) != PYTHON_SHA:
        raise ValueError('Untrusted interpreter archive')
    with zipfile.ZipFile(archive) as source:
        names = set()
        entries = source.infolist()
        if len(entries) > 100 or sum(i.file_size for i in entries) > 80 * 1024 * 1024:
            raise ValueError('Unexpected interpreter archive size')
        for item in entries:
            name = item.filename
            if (not name or name in ('.', '..') or any(c in name for c in '/\\:')
                    or name.rstrip(' .') != name or name.lower() in names
                    or item.is_dir() or stat.S_ISLNK(item.external_attr >> 16)):
                raise ValueError('Unsafe interpreter archive member')
            names.add(name.lower())
        if not {'python.exe', 'python312.dll', 'python312.zip', 'python312._pth', 'license.txt'} <= names:
            raise ValueError('Incomplete interpreter archive')
        target.mkdir()
        source.extractall(target)
    (target / 'python312._pth').write_text('python312.zip\n.\nLib/site-packages\nimport site\n', encoding='ascii')


def run(args, *, env=None, cwd=None, timeout=900):
    subprocess.run([str(x) for x in args], env=env, cwd=cwd, timeout=timeout, check=True)


def pip(*args, env=None):
    run([sys.executable, '-m', 'pip', '--isolated', *args], env=env)


def requirements(rows):
    return ''.join(f'{name}=={version} --hash=sha256:{sha}\n' for name, version, _, sha, _ in rows)


def acquire(rows, root):
    wheels = root / 'wheels'
    wheels.mkdir()
    for cpu, index in ((False, 'https://pypi.org/simple'), (True, 'https://download.pytorch.org/whl/cpu')):
        selected = [r for r in rows if r[0] != 'docopt' and (r[0] in CPU) == cpu]
        lock = root / f'download-{cpu}.txt'
        lock.write_text(requirements(selected), encoding='ascii')
        pip('download', '--disable-pip-version-check', '--no-deps', '--no-cache-dir', '--only-binary=:all:',
            '--require-hashes', '--index-url', index, '--dest', wheels, '-r', lock)
    source = root / 'docopt-0.6.2.tar.gz'
    fetch(DOCOPT_URL, source, DOCOPT_SHA, 1024 * 1024)
    env = dict(os.environ, SOURCE_DATE_EPOCH='1744113600', PYTHONHASHSEED='0')
    built = []
    for suffix in ('a', 'b'):
        dest = root / suffix
        dest.mkdir()
        pip('wheel', '--disable-pip-version-check', '--no-index', '--no-deps', '--no-build-isolation',
            '--wheel-dir', dest, source, env=env)
        candidates = list(dest.glob('*.whl'))
        if len(candidates) != 1:
            raise ValueError('Unexpected docopt wheel count')
        built.append(candidates[0])
    if built[0].name != built[1].name or digest(built[0]) != digest(built[1]):
        raise ValueError('docopt rebuild is not reproducible')
    shutil.copyfile(built[0], wheels / built[0].name)
    return wheels


def verify_rebuilt(rows, actual):
    """Only a reproducible source-built docopt may differ; no production pin changes."""
    expected = {r[0]: r[1:] for r in rows}
    found = {r['name']: (r['version'], r['filename'], r['sha256'], r['size_bytes']) for r in actual}
    if len(found) != len(actual) or set(expected) != set(found):
        raise ValueError('Unexpected runtime wheel set')
    for name in expected:
        if name == 'docopt':
            if expected[name][:2] != found[name][:2]:
                raise ValueError('Unexpected docopt identity')
        elif expected[name] != found[name]:
            raise ValueError(f'Original wheel identity changed: {name}')
    return found['docopt'][2] != expected['docopt'][2]


def wheel_license_inventory(wheels):
    """Actual wheel member texts/digests, not license clearance or a native audit."""
    result = []
    budget = 16 * 1024 * 1024
    for path in sorted(wheels.glob('*.whl')):
        notices, native = [], []
        with zipfile.ZipFile(path) as wheel:
            for item in wheel.infolist():
                if item.is_dir():
                    continue
                leaf = Path(item.filename).name.upper()
                if (leaf.startswith(('LICENSE', 'LICENCE', 'COPYING', 'NOTICE', 'COPYRIGHT'))
                        or '.dist-info/licenses/' in item.filename.lower()):
                    with wheel.open(item) as stream:
                        sha = hashlib.file_digest(stream, 'sha256').hexdigest()
                    record = {'path': item.filename, 'bytes': item.file_size, 'sha256': sha}
                    if item.file_size <= min(budget, 256 * 1024):
                        record['text'] = wheel.read(item).decode('utf-8', errors='replace')
                        budget -= item.file_size
                    else:
                        record['text_omitted'] = True
                    notices.append(record)
                if leaf.endswith(('.DLL', '.PYD', '.EXE')):
                    with wheel.open(item) as stream:
                        native.append({'path': item.filename, 'bytes': item.file_size,
                                       'sha256': hashlib.file_digest(stream, 'sha256').hexdigest()})
        result.append({'wheel': path.name, 'notices': notices, 'native': native})
    return result


PROBE = r'''
import importlib.metadata as md, json, pathlib, sys, struct
root = pathlib.Path(sys.executable).resolve().parent
assert sys.version_info[:3] == (3, 12, 10) and struct.calcsize('P') == 8
assert sys.flags.isolated and pathlib.Path(sys.prefix).resolve() == root
assert all(pathlib.Path(p).resolve().is_relative_to(root) for p in sys.path)
def guard(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyname_ex'):
        raise RuntimeError('Python network access denied during candidate probe')
sys.addaudithook(guard)
expected = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'))
for row in expected['wheels']:
    assert md.version(row['name']) == row['version'], row['name']
import torch, torchaudio
from TTS.tts.models.xtts import Xtts
assert torch.version.cuda is None and not torch.cuda.is_available()
assert torch.ones(3, device='cpu').sum().item() == 3
assert pathlib.Path(torch.__file__).resolve().is_relative_to(root)
print('PORTABLE_IMPORT_OK', sys.version, torch.__version__, torchaudio.__version__, Xtts.__name__)
'''


def build(metadata, evidence):
    if sys.platform != 'win32' or sys.version_info[:3] != (3, 12, 10):
        raise RuntimeError('Requires disposable Windows x64 Python 3.12.10 tooling')
    rows = _read_lock('xtts', metadata, _CANDIDATE_METADATA['xtts'])
    evidence.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='xtts-portable-') as tmp:
        root = Path(tmp)
        wheels = acquire(rows, root)
        actual, lock = build_lock(wheels)
        changed = verify_rebuilt(rows, actual)
        candidate = evidence / 'portable-wheel-metadata.json'
        candidate.write_text(json.dumps({'python': sys.version, 'platform': sys.platform, 'wheels': actual,
            'original_metadata_sha256': _CANDIDATE_METADATA['xtts'], 'docopt_rebuilt_changed': changed,
            'license_review': 'pending', 'real_inference': 'not_run'}, indent=2), encoding='utf-8')
        lock_path = evidence / 'portable-requirements.txt'
        lock_path.write_text(lock, encoding='utf-8')
        (evidence / 'wheel-license-inventory.json').write_text(json.dumps(
            wheel_license_inventory(wheels), ensure_ascii=False, indent=2), encoding='utf-8')
        archive = root / 'python.zip'
        fetch(PYTHON_URL, archive, PYTHON_SHA, 12 * 1024 * 1024)
        initial = root / 'runtime'
        unpack_python(archive, initial)
        pip('install', '--disable-pip-version-check', '--no-index', '--find-links', wheels,
            '--only-binary=:all:', '--require-hashes', '--ignore-installed', '--no-compile',
            '--target', initial / 'Lib/site-packages', '-r', lock_path)
        relocated = root / 'Перенос runtime'
        initial.rename(relocated)
        home = root / 'empty-home'
        home.mkdir()
        env = private_runtime_env(relocated, home, os.environ)
        run([relocated / 'python.exe', '-I', '-B', '-c', PROBE, candidate.resolve()], env=env, cwd=home, timeout=180)
        # Exercise the actual archive installer on the candidate, without distributing it.
        # The pin here belongs only to this disposable, trusted build; not production approval.
        bundle = root / 'candidate-runtime.zip'
        tree_sha = runtime_tree_digest(relocated)
        with zipfile.ZipFile(bundle, 'w', compression=zipfile.ZIP_STORED) as out:
            for path in sorted(relocated.rglob('*')):
                if path.is_file():
                    out.write(path, path.relative_to(relocated).as_posix())
        pin = RuntimeArchivePin(digest(bundle), tree_sha)
        def self_test(runtime):
            run([runtime / 'python.exe', '-I', '-B', '-c', PROBE, candidate.resolve()],
                env=private_runtime_env(runtime, home, os.environ), cwd=home, timeout=180)
        installed = _install_verified_archive(bundle, root / 'Installed runtime', pin, self_test)
        self_test(installed)
        assert runtime_tree_digest(installed) == tree_sha
        (evidence / 'runtime-install-result.json').write_text(json.dumps({
            'archive_sha256': pin.archive_sha256, 'tree_sha256': tree_sha,
            'archive_install': 'pass', 'published_import': 'pass',
            'distribution_approved': False}, indent=2), encoding='utf-8')
        (evidence / 'portable-result.json').write_text(json.dumps({'interpreter_sha256': PYTHON_SHA,
            'candidate_metadata_sha256': digest(candidate), 'docopt_rebuilt_changed': changed,
            'relocated_import': 'pass', 'native_offline': 'not_run', 'real_inference': 'not_run',
            'redistribution': 'not_reviewed'}, indent=2), encoding='utf-8')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('usage: python -m tools.probe_portable_xtts METADATA EVIDENCE_DIR')
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
