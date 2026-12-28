"""Experimental MT structural contracts; no inference, routing or quality acceptance."""
from dataclasses import dataclass
import re

VERSION = 'mt-structure-v1'


@dataclass(frozen=True)
class Segment:
    id: str
    source: str
    start_ms: int
    end_ms: int
    protected: tuple[str, ...] = ()
    manual_text: str | None = None


@dataclass(frozen=True)
class Candidate:
    id: str
    source: str
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class Finding:
    code: str
    segment_id: str | None = None
    severity: str = 'critical'
    version: str = VERSION


def _literal_count(text, token):
    left = r'(?<!\w)' if re.match(r'\w', token[0]) else ''
    right = r'(?!\w)' if re.match(r'\w', token[-1]) else ''
    return len(re.findall(left + re.escape(token) + right, text))


def _valid_timing(row):
    return (type(row.start_ms) is int and type(row.end_ms) is int
            and 0 <= row.start_ms <= row.end_ms)


def _valid_source(row):
    return (isinstance(row, Segment) and isinstance(row.id, str) and bool(row.id.strip())
            and isinstance(row.source, str) and _valid_timing(row)
            and (row.manual_text is None or isinstance(row.manual_text, str))
            and isinstance(row.protected, tuple)
            and all(isinstance(t, str) and t.strip() and _literal_count(row.source, t)
                    for t in row.protected))


def assess_batch(sources, candidates):
    """Return structural blockers only; an empty tuple is not a semantic PASS.

    Callers must supply the original snapshot, in order, and explicitly protected
    literals. The function never guesses segment mapping or rewrites a translation.
    No text is included in findings; the caller owns the meaning review.
    """
    sources, candidates = tuple(sources), tuple(candidates)
    if not all(_valid_source(s) for s in sources):
        return (Finding('INVALID_SOURCE'),)
    ids = tuple(s.id for s in sources)
    if len(set(ids)) != len(ids):
        return (Finding('INVALID_SOURCE'),)
    if (not all(isinstance(c, Candidate) for c in candidates)
            or tuple(c.id for c in candidates) != ids):
        return (Finding('BATCH_MAPPING'),)
    findings = []
    for s, c in zip(sources, candidates):
        def flag(code):
            findings.append(Finding(code, s.id))
        if (not _valid_timing(c) or (s.source, s.start_ms, s.end_ms)
                != (c.source, c.start_ms, c.end_ms)):
            flag('SOURCE_METADATA_CHANGED')
        if not isinstance(c.text, str):
            flag('INVALID_OUTPUT')
            continue
        if bool(s.source.strip()) != bool(c.text.strip()):
            flag('EMPTY_MISMATCH')
        if s.manual_text is not None and c.text != s.manual_text:
            flag('MANUAL_CHANGED')
        if any(_literal_count(s.source, t) != _literal_count(c.text, t)
               for t in s.protected):
            flag('PROTECTED_LITERAL_CHANGED')
    return tuple(findings)
