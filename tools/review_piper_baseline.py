"""Collect exact Piper Denis license/identity metadata only; never grant acceptance."""
import argparse
import hashlib
import json
import os
import re
import urllib.request
from pathlib import Path

from videotranslator.models.catalog import PIPER_VOICE_REVISION, get_model

REPO = 'rhasspy/piper-voices'
REL = 'ru/ru_RU/denis/medium'
MODEL = 'ru_RU-denis-medium.onnx'
CONFIG = MODEL + '.json'
CARD = 'MODEL_CARD'
RETRAIN = 'cf910fb59f1d79ab3b625a63993a108751c6c25d'
LIMIT = 2 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('unexpected upstream redirect')


def fetch_metadata(path):
    url = 'https://huggingface.co/' + path
    req = urllib.request.Request(url, headers={'Accept-Encoding': 'identity'})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
        if resp.status != 200 or resp.geturl() != url or resp.headers.get('Content-Encoding', 'identity') != 'identity':
            raise ValueError('unexpected upstream response')
        length = resp.headers.get('Content-Length')
        if length is not None and not 0 < int(length) <= LIMIT:
            raise ValueError('invalid metadata size')
        data = resp.read(LIMIT + 1)
        if not 0 < len(data) <= LIMIT or (length is not None and len(data) != int(length)):
            raise ValueError('invalid metadata bytes')
        return data


def collect_revision(revision, fetch=fetch_metadata, *, allow_missing_card=False):
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('immutable revision required')
    tree_path = f'api/models/{REPO}/tree/{revision}/{REL}'
    tree = json.loads(fetch(tree_path))
    rows = {}
    for row in tree:
        path = row['path']
        if path in rows:
            raise ValueError('duplicate tree path')
        rows[path] = row
    result = {'revision': revision, 'tree_url': 'https://huggingface.co/' + tree_path, 'files': {}}
    for name in (MODEL, CONFIG, CARD):
        if name == CARD and allow_missing_card and f'{REL}/{name}' not in rows:
            result['card_missing'] = True
            continue
        row = rows[f'{REL}/{name}']
        if row.get('type') != 'file':
            raise ValueError(f'not a file: {name}')
        path = f'{REPO}/raw/{revision}/{REL}/{name}'
        raw = fetch(path)
        blob = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw).hexdigest()
        if blob != row['oid']:
            raise ValueError(f'Git blob mismatch: {name}')
        entry = {'git_blob': blob, 'raw_url': 'https://huggingface.co/' + path, 'raw_sha256': hashlib.sha256(raw).hexdigest()}
        if name == MODEL:
            ptr = re.fullmatch(rb'version https://git-lfs.github.com/spec/v1\r?\noid sha256:([0-9a-f]{64})\r?\nsize ([1-9][0-9]*)\r?\n?', raw)
            if ptr is None:
                raise ValueError('invalid LFS pointer')
            sha, size = ptr[1].decode(), int(ptr[2])
            lfs = row['lfs']
            if (lfs['oid'], lfs['size'], lfs['pointerSize'], row['size']) != (sha, size, len(raw), size):
                raise ValueError('LFS metadata mismatch')
            entry.update(sha256=sha, size=size, lfs_pointer=raw.decode('ascii'))
        else:
            if len(raw) != row['size'] or row.get('lfs'):
                raise ValueError(f'raw size or storage mismatch: {name}')
            entry.update(sha256=entry['raw_sha256'], size=len(raw))
            if name == CARD:
                entry['text'] = raw.decode('utf-8')
            else:
                json.loads(raw)
        result['files'][name] = entry
    return result


def compare_revisions(pinned, retrain, *, weight_sha, config_sha):
    p, r = pinned['files'], retrain['files']
    if (p[MODEL]['sha256'], p[CONFIG]['sha256']) != (weight_sha, config_sha):
        raise ValueError('pinned model/config differ from code-owned catalog')
    same = all(p[name]['sha256'] == r[name]['sha256'] and p[name]['git_blob'] == r[name]['git_blob'] for name in (MODEL, CONFIG))
    return {'same_model_and_config': same, 'catalog_match': True, 'pinned': pinned, 'retrain': retrain,
            'weights_downloaded': False, 'license_review': 'pending_human_review_of_exact_card_and_runtime_terms',
            'distribution_approved': False, 'quality_accepted': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    partial = {'checkout': os.environ.get('GITHUB_SHA'), 'weights_downloaded': False, 'distribution_approved': False}
    try:
        catalog = get_model('piper-denis-ru')
        partial['pinned'] = collect_revision(PIPER_VOICE_REVISION, allow_missing_card=True)
        partial['retrain'] = collect_revision(RETRAIN)
        partial.update(compare_revisions(partial['pinned'], partial['retrain'], weight_sha=catalog['sha256'], config_sha=catalog['config_sha256']))
        partial['status'] = 'metadata_verified' if partial['same_model_and_config'] else 'different_retrain_identity_review_required'
    except Exception as exc:
        partial.update(status='blocked', error=f'{type(exc).__name__}: {exc}')
        raise
    finally:
        args.output.write_text(json.dumps(partial, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
