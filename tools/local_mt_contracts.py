"""Experimental MT structural contracts; no inference, routing or quality acceptance."""
from dataclasses import dataclass
import re
import unicodedata
from collections.abc import Mapping, Set

VERSION = 'mt-structure-v2'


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


def _word_char(char):
    return char == '_' or char.isalnum() or unicodedata.category(char).startswith('M')


def _literal_count(text, token):
    count = 0
    for match in re.finditer(re.escape(token), text):
        start, end = match.span()
        if start and _word_char(token[0]) and _word_char(text[start - 1]):
            continue
        if end < len(text) and _word_char(token[-1]) and _word_char(text[end]):
            continue
        count += 1
    return count


def _snapshot(rows):
    if isinstance(rows, (str, bytes, bytearray, Mapping, Set)):
        return None
    try:
        return tuple(rows)
    except TypeError:
        return None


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
    """Return structural findings only; an empty tuple is not a semantic PASS.

    Callers must supply the original snapshot, in order, and explicitly protected
    literals. The function never guesses segment mapping or rewrites a translation.
    No text is included in findings; the caller owns the meaning review.
    """
    sources = _snapshot(sources)
    if sources is None or not all(_valid_source(s) for s in sources):
        return (Finding('INVALID_SOURCE'),)
    ids = tuple(s.id for s in sources)
    if len(set(ids)) != len(ids):
        return (Finding('INVALID_SOURCE'),)
    candidates = _snapshot(candidates)
    if (candidates is None
            or not all(isinstance(c, Candidate) and isinstance(c.id, str) for c in candidates)
            or tuple(c.id for c in candidates) != ids):
        return (Finding('BATCH_MAPPING'),)
    findings = []
    for s, c in zip(sources, candidates):
        def flag(code, severity='critical'):
            findings.append(Finding(code, s.id, severity))
        if (not isinstance(c.source, str) or not _valid_timing(c) or (s.source, s.start_ms, s.end_ms)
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
            if s.manual_text is not None and c.text == s.manual_text:
                # Preserve the approved text; unresolved literal conflicts need review.
                flag('MANUAL_LITERAL_CONFLICT', 'warning')
            else:
                flag('PROTECTED_LITERAL_CHANGED')
    return tuple(findings)
