"""Private Windows Qwen runtime installation and actual installed-worker probe."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
import wave
import zipfile

from tools import smoke_commercial_qwen as smoke
from tools.probe_portable_xtts import fetch, wheel_license_inventory  # generic helpers only
from videotranslator.models.runtime_archive import RuntimeArchivePin, _install_verified_archive, runtime_tree_digest
from videotranslator.models.local_packages import _item
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.tts.local_contract import LocalTTSRequest, LocalTTSError
from videotranslator.tts.local_worker import private_runtime_env, _validate_wav
from videotranslator.tts.qwen_runtime import synthesize_qwen_external

PYTHON_URL = 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip'
# Official Python 3.13.17 release page SHA-256, not a signature check.
PYTHON_SHA = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
REVISIONS = {'qwen_custom': '85e237c12c027371202489a0ec509ded67b5e4b5',
             'qwen_base': '5d83992436eae1d760afd27aff78a71d676296fc'}
PROBE = r'''
import importlib.metadata as md, pathlib, sys, struct
root = pathlib.Path(sys.executable).resolve().parent
assert sys.version_info[:3] == (3, 13, 17) and struct.calcsize('P') == 8
assert sys.flags.isolated and pathlib.Path(sys.prefix).resolve() == root
assert all(pathlib.Path(p).resolve().is_relative_to(root) for p in sys.path)
for line in pathlib.Path(sys.argv[1]).read_text(encoding='ascii').splitlines():
    name, version = line.split(' --hash=')[0].split('==')
    assert md.version(name) == version, name
import torch, torchaudio, qwen_tts
assert torch.version.cuda is None and not torch.cuda.is_available()
assert torch.ones(3, device='cpu').sum().item() == 3
assert pathlib.Path(qwen_tts.__file__).resolve().is_relative_to(root)
print('QWEN_PORTABLE_IMPORT_OK', sys.version, torch.__version__)
'''


def unpack(archive, target):
    if smoke.digest(archive) != PYTHON_SHA:
        raise ValueError('Untrusted interpreter archive')
    with zipfile.ZipFile(archive) as source:
        names = set()
        entries = source.infolist()
        if len(entries) > 100 or sum(i.file_size for i in entries) > 80 * 1024**2:
            raise ValueError('Unexpected interpreter archive size')
        for item in entries:
            name = item.filename
            if (not name or name in ('.', '..') or any(c in name for c in '/\\:')
                    or name.rstrip(' .') != name or name.lower() in names
                    or item.is_dir() or stat.S_ISLNK(item.external_attr >> 16)):
                raise ValueError('Unsafe interpreter archive member')
            names.add(name.lower())
        if not {'python.exe', 'python313.dll', 'python313.zip', 'python313._pth', 'license.txt'} <= names:
            raise ValueError('Incomplete interpreter archive')
        target.mkdir()
        source.extractall(target)
    (target / 'python313._pth').write_text('python313.zip\n.\nLib/site-packages\nimport site\n', encoding='ascii')


def build():
    root, evidence = smoke.ROOT, smoke.EVIDENCE
    wheels, lock = root / 'wheels', root / 'smoke-lock.txt'
    (evidence / 'actual-native-notices.json').write_text(json.dumps(wheel_license_inventory(wheels),
        ensure_ascii=False, indent=2), encoding='utf-8')
    archive, initial = root / 'python-embed.zip', root / 'runtime'
    fetch(PYTHON_URL, archive, PYTHON_SHA, 14 * 1024**2)
    unpack(archive, initial)
    py = root / 'venv' / 'Scripts' / 'python.exe'
    smoke.run(py, '-m', 'pip', '--isolated', 'install', '--disable-pip-version-check', '--no-index',
              '--find-links', wheels, '--only-binary=:all:', '--require-hashes', '--no-deps',
              '--ignore-installed', '--no-compile', '--target', initial / 'Lib/site-packages', '-r', lock)
    relocated = root / 'Перенос runtime'
    initial.rename(relocated)
    home = root / 'probe-home'
    home.mkdir()
    def self_test(runtime):
        subprocess.run([runtime / 'python.exe', '-I', '-B', '-c', PROBE, lock],
                       env=private_runtime_env(runtime, home, os.environ), cwd=home, timeout=300, check=True)
    self_test(relocated)
    tree = runtime_tree_digest(relocated)
    bundle = root / 'candidate-runtime.zip'
    with zipfile.ZipFile(bundle, 'w', compression=zipfile.ZIP_STORED) as out:
        for path in sorted(relocated.rglob('*')):
            if path.is_file():
                out.write(path, path.relative_to(relocated).as_posix())
    pin = RuntimeArchivePin(smoke.digest(bundle), tree)
    installed = _install_verified_archive(bundle, root / 'Installed runtime', pin, self_test)
    self_test(installed)
    assert runtime_tree_digest(installed) == tree
    (evidence / 'runtime-install-result.json').write_text(json.dumps(dict(interpreter_sha256=PYTHON_SHA,
        archive_sha256=pin.archive_sha256, tree_sha256=tree, archive_install='pass', published_import='pass',
        distribution_approved=False, native_offline='not_run'), indent=2), encoding='utf-8')
    shutil.rmtree(relocated)
    bundle.unlink()
    return installed, pin


def workers(installed, pin):
    root, evidence = smoke.ROOT, smoke.EVIDENCE
    manager = RuntimeModelManager(root / 'isolated-store')
    source_root = Path(__file__).resolve().parents[1]
    def run(request, reference, output, cancelled=lambda: False):
        return synthesize_qwen_external(request, manager, reference, output, runtime_root=installed,
                   runtime_pin=pin, source_root=source_root, timeout=900, cancelled=cancelled)
    ref = evidence / 'installed-custom.wav'
    for engine in REVISIONS:
        smoke.model(engine)
        version = REVISIONS[engine]
        # Explicit synthetic fixture acceptance in this disposable CI store only.
        status = manager.prepare_local_package(engine, version, source_dir=root / engine, license_accepted=True)
        assert status['model_files'] == 'verified' and status['license_accepted'] and not status['ready']
        item, _ = _item(engine, version)
        clone = engine == 'qwen_base'
        extra = dict(reference_authorized=True, reference_sha256=smoke.digest(ref), reference_text=smoke.TEXT) if clone else {}
        request = LocalTTSRequest(text='Это короткая проверка локального озвучивания.' if clone else smoke.TEXT,
            language='ru', engine=engine, voice='reference' if clone else 'vivian', model_sha256=item['sha256'],
            model_version=version, license_accepted=True, device='cpu', **extra)
        output = evidence / ('installed-base.wav' if clone else 'installed-custom.wav')
        start = time.perf_counter()
        run(request, ref if clone else None, output)
        _validate_wav(output, 24000, lambda: None)
        with wave.open(str(output), 'rb') as wav:
            duration = wav.getnframes() / wav.getframerate()
        result = dict(engine=engine, wav_sha256=smoke.digest(output), duration_s=duration,
                      total_worker_s=time.perf_counter()-start, installed_worker='pass', quality='not_reviewed')
        if not clone:
            from dataclasses import replace
            repeat = evidence / 'installed-custom-repeat.wav'
            run(replace(request, text='Повторная проверка рабочего процесса.'), None, repeat)
            result['repeat_sha256'] = smoke.digest(repeat)
            original = smoke.digest(output)
            began = None
            def cancel():
                nonlocal began
                if any(evidence.glob('.local-tts-external-*')):
                    if began is None:
                        began = time.monotonic()
                    return time.monotonic() - began > 3
                return False
            try:
                run(request, None, output, cancel)
            except LocalTTSError as exc:
                assert exc.code == 'CANCELLED', exc.code
            else:
                raise RuntimeError('Worker was not cancelled')
            assert began is not None and smoke.digest(output) == original
            assert not list(evidence.glob('.local-tts-external-*'))
            result['cancel_preserved_output'] = True
        (evidence / f'{engine}-installed-result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        print(json.dumps(result), flush=True)
    assert runtime_tree_digest(installed) == pin.tree_sha256


if __name__ == '__main__':
    if sys.platform != 'win32' or sys.version_info[:3] != (3, 13, 17):
        raise SystemExit('Requires disposable Windows CPython 3.13.17')
    workers(*build())
