"""Offline evaluation of existing synthetic TTS WAV evidence, not acceptance."""
import argparse
import hashlib
import io
import json
import math
import re
import struct
import unicodedata
import wave
import zipfile
from pathlib import Path


CORPUS = (
    ('names_date', 'Дмитрий приехал в Минск 28 декабря 2026 года.', 'Дмитрий приехал в Минск двадцать восьмого декабря две тысячи двадцать шестого года.'),
    ('numbers', 'Температура снизилась до минус 12,5 градуса, а цена выросла до 2 350 рублей.', 'Температура снизилась до минус двенадцати целых пяти десятых градуса, а цена выросла до двух тысяч трёхсот пятидесяти рублей.'),
    ('abbreviations', 'ООО, МЧС, ООН, РФ.', 'О о о, эм че эс, о о эн, эр эф.'),
    ('mixed', 'Установите GitHub Actions, Python и FFmpeg.', 'Установите гитхаб экшенс, пайтон и эф эф эмпег.'),
    ('stress', 'На двери висел замок, а вдали стоял старый замок.', 'На двери висел замок, а вдали стоял старый замок.'),
    ('intonation', 'Вы уже закончили? Нет, осталось совсем немного!', 'Вы уже закончили? Нет, осталось совсем немного!'),
    ('long', 'Утром мы открыли окно и услышали шум дождя. Затем включили компьютер и проверили перевод. В первой части рассказа сохранились все имена и числа.\n\nВо второй части диктор объяснил, почему важно сохранять паузы между фразами. После небольшой остановки он продолжил говорить. В конце записи прозвучала последняя контрольная фраза: работа завершена без пропусков.', None),
)


def normalize(text):
    """Only case, NFC, stress mark and punctuation; no silent numeral rewrite."""
    return ' '.join(re.findall(r'[^\W_]+', unicodedata.normalize('NFC', text.casefold().replace('\u0301', '')), flags=re.UNICODE))


def distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row = row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(row[-1] + 1, prev[j] + 1, prev[j-1] + (x != y)))
    return row[-1]


def transcript_metrics(expected, actual):
    a, b = normalize(expected), normalize(actual)
    if not a:
        raise ValueError('empty expected transcript')
    chars, other = a.replace(' ', ''), b.replace(' ', '')
    return {'expected_raw': expected, 'actual_raw': actual, 'expected_normalized': a, 'actual_normalized': b,
            'cer': distance(chars, other) / len(chars), 'wer': distance(a.split(), b.split()) / len(a.split())}


def wav_metrics(data):
    with wave.open(io.BytesIO(data), 'rb') as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getcomptype()) != (1, 2, 24000, 'NONE'):
            raise ValueError('expected PCM16 mono 24 kHz')
        n = w.getnframes()
        if not 0 < n <= 24000 * 600:
            raise ValueError('invalid frame count')
        pcm = w.readframes(n)
    if len(pcm) != 2 * n:
        raise ValueError('truncated WAV')
    s = [x[0] for x in struct.iter_unpack('<h', pcm)]
    rms = math.sqrt(sum(x*x for x in s) / n)
    quiet, count, run, longest = 0, 0, 0, 0
    for i in range(0, n, 480):
        window = s[i:i+480]
        q = math.sqrt(sum(x*x for x in window) / len(window)) < 32768 * 10**(-45/20)
        quiet += q
        count += 1
        run = run + len(window) if q else 0
        longest = max(longest, run)
    return {'sha256': hashlib.sha256(data).hexdigest(), 'duration_s': n/24000,
            'peak_pcm': max(map(abs, s)), 'clipped_samples': sum(x in (-32768, 32767) for x in s),
            'rms_dbfs': 20*math.log10(rms/32768) if rms else None, 'quiet_20ms_fraction': quiet/count,
            'longest_quiet_s': longest/24000, 'quality': 'not_reviewed'}


def inspect_archive(path, expected_sha):
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError('archive SHA256 mismatch')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = [x for x in archive.infolist() if x.filename.endswith('.wav')]
        if not names or len({x.filename for x in names}) != len(names):
            raise ValueError('missing or duplicate WAV names')
        if any(x.file_size > 30_000_000 for x in names):
            raise ValueError('WAV exceeds evidence limit')
        return {x.filename: wav_metrics(archive.read(x)) for x in names}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--sha256')
    args = parser.parse_args()
    if bool(args.archive) != bool(args.sha256):
        parser.error('--archive and --sha256 must be used together')
    result = inspect_archive(args.archive, args.sha256) if args.archive else [
        {'id': key, 'input': text, 'expected': expected or text} for key, text, expected in CORPUS]
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
