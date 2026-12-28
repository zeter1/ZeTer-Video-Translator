"""Extract only the outstanding notices from four exact Qwen CPU wheels.

This is evidence collection, not redistribution approval or an installer.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

PINS = (
    ('tqdm', '4.70.2', 'tqdm-4.70.2-py3-none-any.whl', 80326,
     '5420da0446299e28e4ffacbf567e78f76c304202c830ce2d8333284137ec592e'),
    ('gradio-client', '2.5.0', 'gradio_client-2.5.0-py3-none-any.whl', 59952,
     'd43e2179c29076292a76485ad7ed2e6eaa19d14ac58283bd7f5beabfe4ca958c'),
    ('tokenizers', '0.22.2', 'tokenizers-0.22.2-cp39-abi3-win_amd64.whl', 2747786,
     'c9ea31edff2968b44a88f97d784c2f16dc0729b8b143ed004699ebca91f05c48'),
    ('torch', '2.11.0+cpu', 'torch-2.11.0+cpu-cp313-cp313-win_amd64.whl', 114468993,
     'ed70d4a4fc9f8b826c02fa1a9800a83820fb2fa6ae607680b53390f9ef394d85'),
)
REQUIRED = {
    'tqdm': ('tqdm-4.70.2.dist-info/licenses/LICENCE', 1985,
             'fcff87c3a47ce8028a8512aa182d4fcf0ad1c90544ee75cf9b343684cac194de'),
    'torch': ('torch-2.11.0+cpu.dist-info/LICENSE', 382698,
              'cf5ec789ea8e9fcaba4766fcde2d6804312a1295e55b176a31c7a2982efc6090'),
}


def notice_entries(wheel):
    return [item for item in wheel.infolist() if not item.is_dir() and
            (any(k in Path(item.filename).name.lower() for k in
                 ('license', 'licence', 'notice', 'copying', 'copyright')) or
             '.dist-info/licenses/' in item.filename.lower())]


def extract(path, pin, output, required=None):
    name, version, filename, size, expected = pin
    with path.open('rb') as stream:
        sha = hashlib.file_digest(stream, 'sha256').hexdigest()
    if path.name != filename or path.stat().st_size != size or sha != expected:
        raise ValueError(f'Exact wheel identity mismatch: {name}')
    rows, contents = [], []
    with zipfile.ZipFile(path) as wheel:
        if wheel.testzip() is not None:
            raise ValueError(f'Invalid wheel CRC: {name}')
        entries = notice_entries(wheel)
        if len({item.filename for item in entries}) != len(entries):
            raise ValueError(f'Duplicate notice member: {name}')
        if sum(item.file_size for item in entries) > 4 * 1024**2:
            raise ValueError(f'Unexpected notice byte count: {name}')
        for item in entries:
            raw = wheel.read(item)
            digest = hashlib.sha256(raw).hexdigest()
            target = f'{name}-{len(rows):02d}.notice'
            contents.append((target, raw))
            rows.append(dict(path=item.filename, bytes=len(raw), sha256=digest, artifact=target))
    if required and not any((r['path'], r['bytes'], r['sha256']) == required for r in rows):
        raise ValueError(f'Previously reviewed notice identity changed: {name}')
    for target, raw in contents:
        with (output / target).open('xb') as stream:
            stream.write(raw)
    return dict(name=name, version=version, filename=filename, wheel_sha256=sha,
                wheel_bytes=size, crc='pass', notices=rows,
                review_status='extracted_not_cleared' if rows else 'no_notice_member_found')


def collect(output):
    output = Path(output)
    output.mkdir()
    rows = []
    with tempfile.TemporaryDirectory(prefix='qwen-notice-delta-') as tmp:
        root = Path(tmp)
        for pin in PINS:
            name, version, filename, _, sha = pin
            lock = root / f'{name}.txt'
            lock.write_text(f'{name}=={version} --hash=sha256:{sha}\n', encoding='ascii')
            index = 'https://download.pytorch.org/whl/cpu' if name == 'torch' else 'https://pypi.org/simple'
            subprocess.run([sys.executable, '-m', 'pip', '--isolated', 'download',
                            '--disable-pip-version-check', '--no-cache-dir', '--no-deps',
                            '--only-binary=:all:', '--require-hashes', '--index-url', index,
                            '--dest', str(root), '-r', str(lock)], check=True, timeout=300)
            rows.append(extract(root / filename, pin, output, REQUIRED.get(name)))
            (output / 'notice-delta.json').write_text(json.dumps({
                'distribution_approved': False, 'complete': len(rows) == len(PINS), 'wheels': rows,
            }, indent=2), encoding='utf-8')
            (root / filename).unlink()


if __name__ == '__main__':
    collect(sys.argv[1])
