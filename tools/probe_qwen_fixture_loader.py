"""Hosted-only diagnostic of #165's normal CPython launch, not a network gate."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def manifest(root):
    result = {}
    for path in sorted(root.rglob('*')):
        if path.is_file():
            with path.open('rb') as stream:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return result


def compare_runtime(base, staged, neutral):
    a, b = manifest(staged), manifest(neutral)
    if not a or a != b:
        raise ValueError('Staged and neutral runtime bytes differ')
    for name, sha in a.items():
        with (base / name).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != sha:
                raise ValueError(f'Host runtime member differs: {name}')
    return {'verified_files': len(a), 'manifest_sha256': hashlib.sha256(
        json.dumps(a, sort_keys=True).encode()).hexdigest()}


def launch(runtime, cwd, env, code):
    try:
        result = subprocess.run([str(runtime / 'python.exe'), '-I', '-S', '-B', '-c', code],
                                cwd=cwd, env=env, timeout=30, capture_output=True,
                                encoding='utf-8', errors='replace')
    except OSError as exc:
        return {'launch_error': type(exc).__name__, 'winerror': getattr(exc, 'winerror', None),
                'errno': exc.errno, 'detail': str(exc)}
    except subprocess.TimeoutExpired:
        return {'launch_error': 'TimeoutExpired'}
    return dict(exit=f'0x{result.returncode & 0xffffffff:08x}', stdout=result.stdout[-2000:],
                stderr=result.stderr[-2000:])


def main(output):
    if os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise RuntimeError('Only disposable hosted Windows CI')
    from tools.qwen_fixture_runtime import copy_fixture_runtime, fixture_import_report
    from videotranslator.tts.windows_appcontainer import private_profile
    from videotranslator.tts.local_worker import private_runtime_env
    base = Path(sys.base_prefix)
    with private_profile() as (_, folder), tempfile.TemporaryDirectory(
            prefix='zvt-neutral-', dir=os.environ['LOCALAPPDATA']) as tmp:
        root = folder / 'zvt-network-fixture'; root.mkdir(parents=True)
        staged = root / 'python'; staged.mkdir()
        neutral = Path(tmp) / 'python'
        copy_fixture_runtime(base, staged)
        shutil.copytree(staged, neutral)
        report = compare_runtime(base, staged, neutral)
        report.update(python=sys.version, paths={k: {'path': str(v), 'resolved': str(v.resolve()),
                      'length': len(str(v))} for k, v in
                      [('host', base), ('staged', staged), ('neutral', neutral)]},
                      static=fixture_import_report(base, staged, Path(os.environ['SystemRoot']) / 'System32'))
        # Hold cwd and environment fixed within each pair: a location-dependent
        # result cannot be attributed to different file bytes or PATH values.
        cases = {}
        for env_name, env_root in [('staged', staged), ('neutral', neutral)]:
            env = private_runtime_env(env_root, root, os.environ)
            for name, runtime in [('host', base), ('staged', staged), ('neutral', neutral)]:
                cases[f'{env_name}_env/{name}'] = {
                    'minimal': launch(runtime, root, env, 'print("BOOT_OK")'),
                    'imports': launch(runtime, root, env, 'import socket, subprocess; print("IMPORT_OK")'),
                }
        report['cases'] = cases
        report['network_gate'] = 'not_run_by_this_diagnostic'
        Path(output).write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    main(sys.argv[1])
