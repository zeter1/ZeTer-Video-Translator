import hashlib
import json
import unittest

from tools.review_piper_baseline import collect_revision, compare_revisions, REL, MODEL, CONFIG, CARD


def blob(data):
    return hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()


class PiperBaselineEvidenceTests(unittest.TestCase):
    def fixture(self, revision, weight_sha='a'*64, config=b'{"audio": {}}', card=b'Dataset: CC0\n'):
        model = f'version https://git-lfs.github.com/spec/v1\noid sha256:{weight_sha}\nsize 123\n'.encode()
        values = {MODEL: model, CONFIG: config, CARD: card}
        rows = [dict(path=f'{REL}/{name}', type='file', oid=blob(data), size=len(data)) for name,data in values.items()]
        rows[0].update(size=123, lfs={'oid':weight_sha, 'size':123, 'pointerSize':len(model)})
        def fetch(path):
            if path == f'api/models/rhasspy/piper-voices/tree/{revision}/{REL}':
                return json.dumps(rows).encode()
            prefix = f'rhasspy/piper-voices/raw/{revision}/{REL}/'
            if not path.startswith(prefix):
                raise AssertionError(path)
            return values[path[len(prefix):]]
        return fetch, rows, values

    def test_exact_blob_identity_and_comparison(self):
        rev1, rev2 = '1'*40, '2'*40
        first, _, values = self.fixture(rev1)
        second, _, _ = self.fixture(rev2)
        a, b = collect_revision(rev1, first), collect_revision(rev2, second)
        result = compare_revisions(a, b, weight_sha='a'*64, config_sha=hashlib.sha256(values[CONFIG]).hexdigest())
        self.assertTrue(result['same_model_and_config'])
        self.assertFalse(result['distribution_approved'])
        self.assertFalse(result['weights_downloaded'])

    def test_reject_tampered_card_and_pointer(self):
        rev = '1'*40
        fetch, rows, values = self.fixture(rev)
        values[CARD] += b'changed'
        with self.assertRaisesRegex(ValueError, 'Git blob'):
            collect_revision(rev, fetch)
        fetch, rows, values = self.fixture(rev)
        rows[0]['lfs']['oid'] = 'b'*64
        with self.assertRaisesRegex(ValueError, 'LFS'):
            collect_revision(rev, fetch)

    def test_reject_catalog_mismatch_or_different_retraining(self):
        a = collect_revision('1'*40, self.fixture('1'*40)[0])
        b = collect_revision('2'*40, self.fixture('2'*40, weight_sha='b'*64)[0])
        with self.assertRaisesRegex(ValueError, 'catalog'):
            compare_revisions(a, b, weight_sha='c'*64, config_sha=a['files'][CONFIG]['sha256'])
        result = compare_revisions(a, b, weight_sha='a'*64, config_sha=a['files'][CONFIG]['sha256'])
        self.assertFalse(result['same_model_and_config'])
        self.assertFalse(result['distribution_approved'])

    def test_missing_pinned_card_allows_retrain_identity_comparison_only(self):
        rev = '1'*40
        fetch, rows, values = self.fixture(rev)
        rows[:] = [row for row in rows if row['path'] != f'{REL}/{CARD}']
        with self.assertRaises(KeyError):
            collect_revision(rev, fetch)
        pinned = collect_revision(rev, fetch, allow_missing_card=True)
        self.assertTrue(pinned['card_missing'])
        retrain = collect_revision('2'*40, self.fixture('2'*40)[0])
        result = compare_revisions(pinned, retrain, weight_sha='a'*64, config_sha=pinned['files'][CONFIG]['sha256'])
        self.assertTrue(result['same_model_and_config'])
        self.assertFalse(result['quality_accepted'])
        self.assertFalse(result['distribution_approved'])
