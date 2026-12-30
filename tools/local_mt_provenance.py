"""Versioned bounded provenance for trusted pilot adapters.

None means unknown, not empty or verified. The contract binds declared request
and observed result metadata; it cannot establish that an adapter is honest,
weights really ran, a digest represents its claimed inputs, or meaning is correct.
No source/context/glossary text, credentials, paths or model downloads belong here.
"""
from dataclasses import asdict, dataclass
import json
import re

from tools.local_mt_contracts import Candidate


_MAX_PAYLOAD = 8192
_DIGEST_FIELDS = ('model_sha256', 'context_sha256', 'glossary_sha256', 'decoding_sha256')


@dataclass(frozen=True)
class RuntimeProvenance:
    model_id: str | None
    model_revision: str | None
    model_sha256: str | None
    runtime_id: str | None
    runtime_version: str | None
    adapter_version: str | None
    context_version: str | None
    context_sha256: str | None
    glossary_version: str | None
    glossary_sha256: str | None
    decoding_version: str | None
    decoding_sha256: str | None
    version: int = 1

    def __post_init__(self):
        if type(self.version) is not int or self.version != 1:
            raise ValueError('Unsupported runtime provenance version')
        for field, value in asdict(self).items():
            if field == 'version' or value is None:
                continue
            if type(value) is not str:
                raise ValueError('Invalid runtime provenance field')
            if field in _DIGEST_FIELDS:
                if not re.fullmatch(r'[0-9a-f]{64}', value):
                    raise ValueError('Invalid runtime provenance digest')
            elif (not 1 <= len(value) <= 256 or value.strip() != value
                  or not value.isprintable() or value.casefold() == 'unknown'):
                raise ValueError('Invalid runtime provenance identity')


@dataclass(frozen=True)
class ProvenancedCandidate:
    candidate: Candidate
    provenance: RuntimeProvenance


def encode_provenance(value):
    if type(value) is not RuntimeProvenance:
        raise ValueError('Missing runtime provenance')
    # Revalidate even if an untrusted caller bypassed the frozen constructor.
    checked = RuntimeProvenance(**asdict(value))
    payload = json.dumps(asdict(checked), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if len(payload.encode('utf-8')) > _MAX_PAYLOAD:
        raise ValueError('Runtime provenance limit')
    return payload


def decode_provenance(payload):
    if type(payload) is not str or len(payload) > _MAX_PAYLOAD:
        raise ValueError('Invalid runtime provenance payload')
    try:
        value = RuntimeProvenance(**json.loads(payload))
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid runtime provenance payload') from exc
    if encode_provenance(value) != payload:
        raise ValueError('Noncanonical runtime provenance payload')
    return value


def check_pinned(value, model):
    # The existing ledger remains the authority for pinned revision/weights.
    # A provider whose revision/weights were unknown must report None, not a
    # newly invented identity; changed identity needs a new configured scope.
    encode_provenance(value)
    revision, weights = (None if item == 'unknown' else item for item in model[1:])
    if (value.model_revision, value.model_sha256) != (revision, weights):
        raise ValueError('Runtime provenance does not match pinned model')
