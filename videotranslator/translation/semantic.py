"""Conservative source-grounded EN→RU music terminology checks."""
from __future__ import annotations

import re
from .quality_checker import inspect, prefer_repair, FACT_WARNINGS

# Signals are not probabilities. Only match specific source phrases; allow
# Russian inflections and common alternatives. Never rewrite user corrections.
_MUSIC_TERMS = (
    ("play_by_ear", r"\bplay(?:s|ed|ing)?\s+by ear\b", r"\bна слух\b|\bпо слуху\b"),
    ("time_signature", r"\btime signatures?\b", r"\bразмер\w*\b|\bметр\w*\b"),
    ("chord_progression", r"\bchord progressions?\b", r"\bаккорд\w*\b.*\b(?:последовательност\w*|прогресси\w*|ход\w*|смен\w*)\b|\b(?:последовательност\w*|прогресси\w*|ход\w*|смен\w*)\b.*\bаккорд\w*\b"),
    ("guitar_lick", r"\bguitar licks?\b", r"\b(?:фраз\w*|лик\w*|рифф\w*|пассаж\w*)\b"),
    ("ghost_note", r"\bghost notes?\b", r"\b(?:нот\w*|удар\w*)\b.*\b(?:призрач\w*|тих\w*|приглуш\w*|глух\w*)\b|\b(?:призрач\w*|тих\w*|приглуш\w*|глух\w*)\b.*\b(?:нот\w*|удар\w*)\b|\bгост[- ]?нот\w*\b"),
    ("palm_muting", r"\bpalm[ -]mut(?:ing|e[sd]?)\b", r"\b(?:ладон\w*|пальм[- ]?мьют\w*|палм[- ]?мьют\w*|palm muting)\b"),
    ("perfect_fifth", r"\bperfect fifths?\b", r"\bквинт\w*\b"),
    ("ring_out", r"\bstrings?\b.{0,70}\bring(?:s|ing)? out\b", r"\b(?:звуч\w*|звон\w*|резонир\w*)\b"),
)

def inspect_contextual(source, translated, source_lang="", target_lang="ru", *, mode="fast", topic=""):
    report = inspect(source, translated, source_lang, target_lang)
    if mode == "fast" or source_lang != "en" or target_lang != "ru" or topic != "Музыка":
        return report
    reasons = list(report["reasons"])
    for name, original, expected in _MUSIC_TERMS:
        if re.search(original, source, re.I) and not re.search(expected, translated, re.I | re.S):
            reasons.append("music_term:" + name)
    return dict(report, reasons=reasons, ok=not reasons, repair=bool(reasons))


def prefer_contextual(local, online, *, mode="fast"):
    if mode == "fast":
        return prefer_repair(local, online)
    old, new = set(local["reasons"]), set(online["reasons"])
    # Do not fix style/terminology by introducing another factual error.
    important = lambda x: {r for r in x if r in FACT_WARNINGS or r.startswith("music_term:")}
    if important(new) - important(old):
        return False
    if mode == "max" and online["ok"]:
        return True
    return (len(important(new)), len(new)) < (len(important(old)), len(old))
