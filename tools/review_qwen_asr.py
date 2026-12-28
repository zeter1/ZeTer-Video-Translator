"""Private artifact-only ASR evidence; never a quality acceptance decision."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

from tools.review_commercial_tts import CORPUS, transcript_metrics, wav_metrics

ARCHIVE_SHA = 'b9aebf281e224ce2a08450f39a10141c64773077c99186b58a4045d274950333'
MODEL_SHA = '1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b'
SOURCE = '4979e04f5dcaccb36057e059bbaed8a2f5288315'
REF_SHA = 'fe6b6628fadb7160b0a6fef173e454f338f6b6d49d6ac49698f13ec3d71b1b5d'
REF_TEXT = 'Сегодня хороший день. Мы проверяем качество русской речи.'
VOICES = [('qwen_custom', v) for v in ('ono_anna', 'aiden', 'vivian', 'serena', 'ryan')] + [('qwen_base', 'reference')]


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def load_cases(path, expected_sha=ARCHIVE_SHA):
    if digest(path) != expected_sha:
        raise ValueError('archive hash mismatch')
    cases = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        expected_wavs = {f'{e}-{v}-{k}.wav' for e, v in VOICES for k, _, _ in CORPUS} | {'synthetic-reference.wav'}
        if len(names) != len(set(names)) or {n for n in names if n.endswith('.wav')} != expected_wavs:
            raise ValueError('unexpected corpus inventory')
        for engine, voice in VOICES:
            for key, text, expected in CORPUS:
                stem = f'{engine}-{voice}-{key}'
                record = json.loads(archive.read(stem + '.json'))
                data = archive.read(stem + '.wav')
                metrics = wav_metrics(data)
                if (record['engine'], record['voice'], record['case'], record['text'], record['expected'], record['sha256']) != (engine, voice, key, text, expected or text, metrics['sha256']):
                    raise ValueError('case identity mismatch: ' + stem)
                cases.append((stem, expected or text, data, metrics['sha256']))
        data = archive.read('synthetic-reference.wav')
        if wav_metrics(data)['sha256'] != REF_SHA:
            raise ValueError('reference mismatch')
        cases.insert(0, ('synthetic-reference', REF_TEXT, data, REF_SHA))
    return cases


def evaluate(cases, recognize, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    for stem, expected, data, sha in cases:
        text = recognize(stem, data)
        if not isinstance(text, str):
            raise ValueError('invalid transcript')
        row = dict(case=stem, wav_sha256=sha, asr_model_sha256=MODEL_SHA,
                   whisper_cpp_source=SOURCE, raw=transcript_metrics(expected, text),
                   adjudicated=None, native_listening='not_run', quality='not_reviewed',
                   baseline='not_run', native_network_denial=False)
        target = output / (stem + '.json')
        part = target.with_suffix('.part')
        part.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding='utf-8')
        part.replace(target)
        print(json.dumps(row, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('archive', 'model', 'cli', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    if digest(args.model) != MODEL_SHA:
        raise ValueError('model hash mismatch')
    cases = load_cases(args.archive)
    with tempfile.TemporaryDirectory(prefix='qwen-asr-') as tmp:
        def recognize(stem, data):
            source = Path(tmp) / (stem + '.wav')
            source.write_bytes(data)
            prefix = Path(tmp) / stem
            subprocess.run([str(args.cli.resolve()), '-m', str(args.model.resolve()), '-f', str(source), '-l', 'ru', '-ng', '-t', '4', '-otxt', '-of', str(prefix)], check=True, timeout=600)
            return prefix.with_suffix('.txt').read_text(encoding='utf-8')
        evaluate(cases, recognize, args.output)


if __name__ == '__main__':
    main()
