"""Generate an exact candidate lock from a resolved wheelhouse, without executing wheels.

The manifest is evidence, not proof of runtime compatibility or license clearance.
"""
import argparse
from email import policy
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version


def build_lock(wheelhouse):
    rows = []
    seen = set()
    paths = sorted(Path(wheelhouse).iterdir())
    if not paths:
        raise ValueError('Empty wheelhouse')
    for path in paths:
        if path.is_symlink() or not path.is_file() or path.suffix != '.whl':
            raise ValueError('Expected only wheel files')
        wheel_name, wheel_version, _, _ = parse_wheel_filename(path.name)
        with zipfile.ZipFile(path) as archive:
            metadata = [n for n in archive.namelist() if re.fullmatch(r'[^/]+\.dist-info/METADATA', n)]
            if len(metadata) != 1 or archive.getinfo(metadata[0]).file_size > 4 * 1024 * 1024:
                raise ValueError('Invalid wheel metadata')
            info = BytesParser(policy=policy.default).parsebytes(archive.read(metadata[0]))
        name = canonicalize_name(info['Name'] or '')
        version = str(Version(info['Version'] or ''))
        if name != wheel_name or Version(version) != wheel_version or name in seen:
            raise ValueError('Conflicting wheel identity')
        seen.add(name)
        hasher = hashlib.sha256()
        with path.open('rb') as stream:
            while chunk := stream.read(1024 * 1024):
                hasher.update(chunk)
        digest = hasher.hexdigest()
        rows.append({'name': name, 'version': version, 'filename': path.name,
                     'sha256': digest, 'size_bytes': path.stat().st_size,
                     'license_expression': info['License-Expression'],
                     'license': info['License'], 'license_files': info.get_all('License-File', []),
                     'license_classifiers': [v for v in info.get_all('Classifier', []) if v.startswith('License ::')]})
    rows.sort(key=lambda r: r['name'])
    return rows, ''.join(f"{r['name']}=={r['version']} --hash=sha256:{r['sha256']}\n" for r in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wheelhouse', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    rows, lock = build_lock(args.wheelhouse)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / 'requirements-lock.txt').write_text(lock, encoding='utf-8')
    (args.output / 'wheel-metadata.json').write_text(json.dumps({
        'python': sys.version, 'platform': sys.platform, 'wheels': rows,
        'license_review': 'pending', 'real_inference': 'not_run'}, indent=2), encoding='utf-8')
    print(f'Locked {len(rows)} wheels; no runtime or model execution')


if __name__ == '__main__':
    main()
