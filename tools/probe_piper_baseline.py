"""Private fixed-corpus Piper reference benchmark, not a new TTS integration."""
import argparse
import csv
import io
import os
import secrets
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import struct
import sys
import time
import urllib.request
import wave
import zipfile

from tools.review_commercial_tts import CORPUS

MODEL_SHA = '879bc365cb14d1380e3f5ed6044162ccf54c99f6161871569b7f830aec3ce841'
CONFIG_SHA = '5891b94580ae739a8cdc5d17591db6800333f85164d13599aca893883d99b9eb'
CONFIG_ZIP_SHA = 'a4f41b73e6c540ffd87efd60384e91455fb07d324f551093f3150f52a8ee03af'
WHEEL_SHA = '5da9bfdb05dfe15da3536859d422e605483ffa6d2b3ec2c5b9593bae6b5aa6a4'
REVISION = '6992629d6fdfcf57cbf19cae34e747a532a390f6'


def checked_file(path, size, expected):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise ValueError('unexpected file size or type: ' + path.name)
    with path.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != expected:
        raise ValueError('file hash mismatch: ' + path.name)
    return actual


def restore_config(archive, target):
    checked_file(archive, 3970, CONFIG_ZIP_SHA)
    with zipfile.ZipFile(archive) as source:
        if source.namelist().count('pinned.json') != 1:
            raise ValueError('unexpected config archive')
        data = source.read('pinned.json')
    if len(data) != 6196 or hashlib.sha256(data).hexdigest() != CONFIG_SHA:
        raise ValueError('unexpected config bytes')
    target.write_bytes(data)


def verify_wheels(wheelhouse, output):
    from tools.lock_local_tts_runtime import build_lock
    rows, lock = build_lock(wheelhouse)
    engine = [r for r in rows if r['name'] == 'piper-tts']
    if len(engine) != 1 or (engine[0]['version'], engine[0]['sha256'], engine[0]['filename']) != (
            '1.8.0', WHEEL_SHA, 'piper_tts-1.8.0-cp39-abi3-win_amd64.whl'):
        raise ValueError('Piper wheel identity mismatch')
    for row in rows:
        url = f"https://pypi.org/pypi/{row['name']}/{row['version']}/json"
        with urllib.request.urlopen(url, timeout=30) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValueError('unexpected PyPI response')
            raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError('PyPI metadata exceeds bound')
        matches = [f for f in json.loads(raw)['urls'] if f['filename'] == row['filename']]
        if len(matches) != 1 or matches[0]['yanked'] or (matches[0]['size'], matches[0]['digests']['sha256']) != (row['size_bytes'], row['sha256']):
            raise ValueError('official wheel identity mismatch: ' + row['filename'])
    output.mkdir(parents=True, exist_ok=True)
    (output / 'requirements-lock.txt').write_text(lock, encoding='utf-8')
    (output / 'wheel-metadata.json').write_text(json.dumps({'wheels': rows, 'python': sys.version, 'distribution_approved': False}, indent=2), encoding='utf-8')


def measure_wav(path):
    with wave.open(str(path), 'rb') as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(), stream.getcomptype()) != (1, 2, 22050, 'NONE'):
            raise ValueError('unexpected native Piper PCM format')
        frames = stream.getnframes()
        if not 0 < frames <= 22050 * 600:
            raise ValueError('invalid audio duration')
        data = stream.readframes(frames)
    if len(data) != frames * 2:
        raise ValueError('truncated WAV')
    samples = [v for v, in struct.iter_unpack('<h', data)]
    rms = math.sqrt(sum(v*v for v in samples) / frames)
    if rms == 0:
        raise ValueError('silent WAV')
    return {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'duration_s': frames/22050,
            'sample_rate': 22050, 'peak_pcm': max(map(abs, samples)),
            'rms_dbfs': 20*math.log10(rms/32768), 'clipped_samples': sum(v in (-32768, 32767) for v in samples),
            'quality': 'not_reviewed'}


def render_corpus(output, render):
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for key, text, expected in CORPUS:
        wav = output / f'piper-denis-{key}.wav'
        start = time.perf_counter()
        render(text, wav)
        elapsed = time.perf_counter() - start
        row = dict(measure_wav(wav), case=key, text=text, expected=expected or text,
                   synthesis_s=elapsed, engine='piper_reference_only', model_revision=REVISION)
        row['rtf'] = elapsed / row['duration_s']
        rows.append(row)
    return rows


def create_blind_package(cases, output, key_path):
    """Export only original synthetic WAVs; key kept separately from listening ZIP."""
    if len(cases) != 49 or len({row[0] for row in cases}) != 49:
        raise ValueError('expected 49 distinct benchmark cases')
    for _, _, _, data, digest in cases:
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('blind case hash mismatch')
    cases = list(cases)
    secrets.SystemRandom().shuffle(cases)
    key = []
    score = io.StringIO(newline='')
    writer = csv.writer(score)
    writer.writerow(['id', 'case', 'expected', 'clarity_1_5', 'naturalness_1_5', 'stress_1_5', 'omissions', 'notes'])
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for i, (name, case, expected, data, digest) in enumerate(cases, 1):
            blind_id = f'{i:02d}'
            archive.writestr(f'{blind_id}.wav', data)
            writer.writerow([blind_id, case, expected, '', '', '', '', ''])
            key.append({'id': blind_id, 'source': name, 'case': case, 'sha256': digest})
        archive.writestr('scores.csv', score.getvalue().encode('utf-8-sig'))
    with key_path.open('x', encoding='utf-8') as stream:
        json.dump({'cases': key, 'quality_accepted': False}, stream, ensure_ascii=False, indent=2)


def assemble_blind(qwen_archive, baseline, output, key_path):
    from tools.review_qwen_asr import load_cases
    corpus = {name: expected or text for name, text, expected in CORPUS}
    qwen = load_cases(qwen_archive)
    rows = [(stem, stem.rsplit('-', 1)[-1], expected, data, digest)
            for stem, expected, data, digest in qwen if stem != 'synthetic-reference']
    report = json.loads((baseline / 'evidence.json').read_text(encoding='utf-8'))
    if (report['model_sha256'], report['config_sha256'], report['engine_wheel_sha256']) != (MODEL_SHA, CONFIG_SHA, WHEEL_SHA):
        raise ValueError('baseline evidence identity mismatch')
    if {r['case'] for r in report['rows']} != set(corpus) or len(report['rows']) != 7:
        raise ValueError('baseline corpus mismatch')
    for row in report['rows']:
        case = row['case']
        stem = f'piper-denis-{case}'
        path = baseline / (stem + '.wav')
        metrics = measure_wav(path)
        if row['sha256'] != metrics['sha256'] or row['expected'] != corpus[case]:
            raise ValueError('baseline WAV or text mismatch')
        rows.append((stem, case, corpus[case], path.read_bytes(), metrics['sha256']))
    create_blind_package(rows, output, key_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    lock = sub.add_parser('lock')
    lock.add_argument('--wheelhouse', type=Path, required=True)
    lock.add_argument('--output', type=Path, required=True)
    render = sub.add_parser('render')
    for key in ('model', 'config-archive', 'output'):
        render.add_argument('--' + key, type=Path, required=True)
    blind = sub.add_parser('blind')
    for key in ('qwen-archive', 'baseline', 'output', 'key'):
        blind.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'blind':
        assemble_blind(args.qwen_archive, args.baseline, args.output, args.key)
        return
    if args.action == 'lock':
        verify_wheels(args.wheelhouse, args.output)
        return
    if importlib.metadata.version('piper-tts') != '1.8.0':
        raise ValueError('unexpected installed Piper version')
    checked_file(args.model, 63221984, MODEL_SHA)
    config = Path(str(args.model) + '.json')
    restore_config(args.config_archive, config)
    checked_file(config, 6196, CONFIG_SHA)
    from videotranslator.tts.piper import PiperVoice
    voice = PiperVoice()
    rows = render_corpus(args.output, lambda text, output: voice.synthesize(text, args.model, output))
    (args.output / 'evidence.json').write_text(json.dumps({'checkout': os.environ.get('GITHUB_SHA'),
        'model_sha256': MODEL_SHA, 'config_sha256': CONFIG_SHA, 'engine_wheel_sha256': WHEEL_SHA,
        'reference_only': True, 'distribution_approved': False, 'quality_accepted': False, 'rows': rows}, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
