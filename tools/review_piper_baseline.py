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


# Immutable raw JSON identities already established by commercial evidence #2.
# Directly collect these two blobs, not the previous model/card/tree probe.
VERIFIED_CONFIGS = (
    ('pinned', '6992629d6fdfcf57cbf19cae34e747a532a390f6',
     '5891b94580ae739a8cdc5d17591db6800333f85164d13599aca893883d99b9eb',
     '59da8d82e1416c9b53095278419c410ad2ed324b', 6196),
    ('retrain', RETRAIN,
     'e4fb4ab60262d1ab802c8c39301976c4135e545bc834a33c6eedc1f764df3bd6',
     'ef303184a1b36263939cee3375333b7c8342dbc6', 5464),
)
VERIFIED_WEIGHT_SHA = '879bc365cb14d1380e3f5ed6044162ccf54c99f6161871569b7f830aec3ce841'


def _parse_config(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    def invalid_constant(_):
        raise ValueError('non-finite JSON constant')
    result = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)
    if not isinstance(result, dict):
        raise ValueError('config JSON must be an object')
    # Reject overflow such as 1e999, as well as named non-finite constants.
    json.dumps(result, allow_nan=False)
    return result


def _config_changes(a, b, path=''):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(a.keys() | b.keys()):
            child = path + '/' + key.replace('~', '~0').replace('/', '~1')
            if key not in a:
                yield {'path': child, 'kind': 'added', 'retrain': b[key]}
            elif key not in b:
                yield {'path': child, 'kind': 'removed', 'pinned': a[key]}
            else:
                yield from _config_changes(a[key], b[key], child)
    elif json.dumps(a, sort_keys=True, allow_nan=False) != json.dumps(b, sort_keys=True, allow_nan=False):
        yield {'path': path, 'kind': 'changed', 'pinned': a, 'retrain': b}


def collect_verified_config_pair(output_dir, fetch=fetch_metadata, *, pins=VERIFIED_CONFIGS):
    if tuple(row[0] for row in pins) != ('pinned', 'retrain'):
        raise ValueError('expected pinned and retrain configs')
    checked = {}
    for label, revision, sha256, git_blob, size in pins:
        if not re.fullmatch('[0-9a-f]{40}', revision):
            raise ValueError('immutable revision required')
        path = f'{REPO}/raw/{revision}/{REL}/{CONFIG}'
        raw = fetch(path)
        actual_blob = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw).hexdigest()
        if (len(raw), hashlib.sha256(raw).hexdigest(), actual_blob) != (size, sha256, git_blob):
            raise ValueError(f'{label} config identity mismatch')
        checked[label] = (raw, _parse_config(raw), dict(revision=revision, raw_url='https://huggingface.co/' + path,
                          size=size, sha256=sha256, git_blob=git_blob, filename=label + '.json'))
    report = dict(status='exact_raw_configs_verified_review_required',
                  pinned=checked['pinned'][2], retrain=checked['retrain'][2],
                  changed_fields=list(_config_changes(checked['pinned'][1], checked['retrain'][1])),
                  weights_downloaded=False, distribution_approved=False, quality_accepted=False,
                  license_review='pending_human_review_of_exact_card_and_runtime_terms')
    output_dir.mkdir(parents=True, exist_ok=True)
    for label, (raw, _, _) in checked.items():
        (output_dir / (label + '.json')).write_bytes(raw)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--verified-config-pair', action='store_true', help='Fetch only the two previously verified exact JSON blobs')
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    partial = {'checkout': os.environ.get('GITHUB_SHA'), 'weights_downloaded': False, 'distribution_approved': False}
    try:
        catalog = get_model('piper-denis-ru')
        if args.verified_config_pair:
            if (PIPER_VOICE_REVISION, catalog['sha256'], catalog['config_sha256']) != (
                    VERIFIED_CONFIGS[0][1], VERIFIED_WEIGHT_SHA, VERIFIED_CONFIGS[0][2]):
                raise ValueError('pinned model/config differ from verified catalog')
            partial.update(collect_verified_config_pair(args.output.parent))
            return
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
