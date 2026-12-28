"""Private fixed-corpus Qwen evaluation; no user consent or quality acceptance."""
import gc
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import wave
import zipfile

from tools.review_commercial_tts import CORPUS, wav_metrics

REFERENCE_ARTIFACT = 18014854522
REFERENCE_ARCHIVE_SHA = '63b0244572c2fdc434f2d18389cdb219098f19ef5b16000f40972e2c127f23a3'
REFERENCE_WAV_SHA = 'fe6b6628fadb7160b0a6fef173e454f338f6b6d49d6ac49698f13ec3d71b1b5d'


def render_case(output, key, text, expected, infer):
    from videotranslator.tts.clone_runtime import _chunks, _pcm, _MAX_JOB_FRAMES
    from videotranslator.tts.local_worker import _validate_wav
    import numpy as np
    chunks = list(_chunks(text, 512))
    if not chunks:
        raise ValueError('empty corpus case')
    frames = clipped = samples = 0
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.corpus-') as tmp:
        stage = Path(tmp) / 'speech.wav'
        with wave.open(str(stage), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            for chunk in chunks:
                raw = np.asarray(infer(chunk))
                pcm = _pcm(raw)
                frames += len(pcm) // 2
                if frames > _MAX_JOB_FRAMES:
                    raise ValueError('corpus WAV exceeds production bound')
                clipped += int(np.count_nonzero(np.abs(raw) >= 1))
                samples += raw.size
                stream.writeframesraw(pcm)
        seconds = time.perf_counter() - start
        _validate_wav(stage, 24000, lambda: None)
        metrics = wav_metrics(stage.read_bytes())
        stage.replace(output)
    return dict(metrics, case=key, text=text, expected=expected or text, chunks=chunks,
                synthesis_s=seconds, rtf=seconds/metrics['duration_s'], raw_clipping_fraction=clipped/samples,
                asr='not_run', native_listening='not_run')


def restore_reference():
    from tools.smoke_commercial_qwen import ROOT, EVIDENCE, digest, run
    path = ROOT / 'prior-reference.zip'
    run('curl.exe', '--fail', '--silent', '--show-error', '--location', '--proto', '=https',
        '--proto-redir', '=https', '--max-time', '120', '--max-filesize', '4194304',
        '-H', f'Authorization: Bearer {os.environ["GH_TOKEN"]}', '-o', path,
        f'https://api.github.com/repos/zeter1/ZeTer-Video-Translator/actions/artifacts/{REFERENCE_ARTIFACT}/zip')
    if digest(path) != REFERENCE_ARCHIVE_SHA:
        raise RuntimeError('reference archive mismatch')
    with zipfile.ZipFile(path) as archive:
        name = 'qwen_custom-vivian.wav'
        if archive.namelist().count(name) != 1:
            raise RuntimeError('reference archive layout mismatch')
        output = EVIDENCE / 'synthetic-reference.wav'
        output.write_bytes(archive.read(name))
    if digest(output) != REFERENCE_WAV_SHA:
        raise RuntimeError('reference WAV mismatch')


def probe(engine):
    from tools.smoke_commercial_qwen import ROOT, EVIDENCE, TEXT, VOICES, digest
    from videotranslator.models.local_manifest import ModelFile, verify_model_file
    from videotranslator.tts.local_contract import LocalTTSRequest
    from videotranslator.tts.qwen_runtime import _load_qwen_candidate
    from videotranslator.tts.clone_runtime import _reference_duration
    import psutil
    import torch
    if torch.version.cuda is not None:
        raise RuntimeError('expected CPU runtime')
    torch.set_num_threads(min(4, os.cpu_count() or 1))
    root = ROOT / engine
    pin = json.loads((ROOT / f'{engine}.json').read_text(encoding='utf-8'))
    records = [ModelFile(r['name'], r['url'], r['size_bytes'], r['sha256']) for r in pin['files'] if r['name'] != 'README.md']
    if {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()} != {r.name for r in records}:
        raise RuntimeError('unexpected model files')
    if not all(verify_model_file(root / r.name, r) for r in records):
        raise RuntimeError('model bytes changed')
    reference, extra = None, {}
    if engine == 'qwen_base':
        reference = EVIDENCE / 'synthetic-reference.wav'
        if digest(reference) != REFERENCE_WAV_SHA:
            raise RuntimeError('reference mismatch')
        _reference_duration(reference)
        extra = dict(reference_authorized=True, reference_sha256=REFERENCE_WAV_SHA, reference_text=TEXT)
    for voice in VOICES if engine == 'qwen_custom' else ('reference',):
        request = LocalTTSRequest(text=CORPUS[0][1], language='ru', engine=engine, voice=voice,
                                  model_sha256=digest(ROOT / f'{engine}.json'), model_version=pin['revision'],
                                  license_accepted=True, device='cpu', **extra)
        start = time.perf_counter()
        infer = _load_qwen_candidate(root, request, reference)
        load_s = time.perf_counter() - start
        for key, text, expected in CORPUS:
            stem = EVIDENCE / f'{engine}-{voice}-{key}'
            metrics = render_case(stem.with_suffix('.wav'), key, text, expected, infer)
            metrics.update(engine=engine, voice=voice, model_revision=pin['revision'], load_s=load_s,
                           peak_rss_bytes=psutil.Process().memory_info().peak_wset,
                           native_network_denial=False, reference_transcript_verified=False if reference else None)
            stem.with_suffix('.json').write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps(metrics, ensure_ascii=False), flush=True)
        del infer
        gc.collect()


if __name__ == '__main__':
    if sys.argv[1:] == ['restore-reference']:
        restore_reference()
    elif len(sys.argv) == 2 and sys.argv[1] in ('qwen_custom', 'qwen_base'):
        probe(sys.argv[1])
    else:
        raise SystemExit('expected restore-reference, qwen_custom, or qwen_base')
