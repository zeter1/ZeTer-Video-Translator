"""Pilot source-grounded candidate comparison, not semantic adjudication.

A factual heuristic can veto automatic acceptance, not prove meaning. No
provider calls, network, automatic replacements or persistent side effects.
"""
from dataclasses import dataclass

from tools.local_mt_contracts import assess_batch
from videotranslator.translation.quality_checker import inspect, FACT_WARNINGS

_MAX_ANALYSIS_CHARS = 8192


@dataclass(frozen=True)
class Assessment:
    structural: tuple[str, ...] = ()
    factual: tuple[str, ...] = ()
    advisory: tuple[str, ...] = ()

    @property
    def blocked(self):
        return bool(self.structural or self.factual)


@dataclass(frozen=True)
class Comparison:
    decision: str
    draft: Assessment
    alternate: Assessment
    semantic_verified: bool = False


def assess_candidate(row, candidate, pair):
    structural = tuple(f.code for f in assess_batch((row,), (candidate,)))
    if structural:
        return Assessment(structural)
    if max(len(row.source), len(candidate.text)) > _MAX_ANALYSIS_CHARS:
        return Assessment(('ANALYSIS_LIMIT',))
    if not row.source.strip():
        return Assessment()
    if pair != ('en', 'ru'):
        return Assessment(advisory=('PAIR_NOT_VALIDATED',))
    reasons = tuple(inspect(row.source, candidate.text, *pair)['reasons'])
    return Assessment(factual=tuple(r for r in reasons if r in FACT_WARNINGS),
                      advisory=tuple(r for r in reasons if r not in FACT_WARNINGS))


def compare_candidates(row, draft, alternate, pair):
    """Keep the original or flag it unresolved; neither agreement nor a
    cleaner heuristic report establishes semantic superiority.
    """
    original = assess_candidate(row, draft, pair)
    other = assess_candidate(row, alternate, pair)
    if row.manual_text is not None:
        decision = 'PROTECTED_MANUAL'
    elif original.blocked:
        decision = 'UNRESOLVED'
    else:
        decision = 'KEEP_DRAFT'
    return Comparison(decision, original, other)


def blocking_codes(row, candidate, pair):
    assessment = assess_candidate(row, candidate, pair)
    return tuple('QUALITY_' + code for code in assessment.structural + assessment.factual)
