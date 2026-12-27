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
    ("ring_out", r"\bstrings?\b.{0,70}\bring(?:s|ing)? out\b", r"\b(?:звуч\w*|звен\w*|резонир\w*)\b"),
)

# General conversational expressions with alternative valid Russian renderings.
_IDIOMS = (
    ("hang_of", r"\bget(?:s|ting)? the hang of\b", r"\b(?:осво\w*|поня\w*|понима\w*|наловч\w*|привык\w*|разобра\w*|разбира\w*|науч\w*|умел\w*)\b"),
    ("bear_with_me", r"\bbear with me\b", r"\b(?:терп\w*|потерп\w*|подожд\w*|подожди\w*|минут\w*|секунд\w*|снисход\w*|извин\w*)\b"),
    ("long_story_short", r"\blong story short\b", r"\b(?:кратко|коротко|короче|словом|вкратце|в общем|в итоге|итак)\b"),
    ("make_up_mind", r"\bmake up (?:your|my|his|her|their) mind\b", r"\b(?:реш\w*|определ\w*|выбор\w*|выбра\w*)\b"),
)
# Rewrite only these obvious calques when their source phrase and topic agree.
_LOCAL_FIXES = (
    (r"\bplay(?:s|ed|ing)?\s+by ear\b", r"\bиграть ухом\b", "играть на слух"),
    (r"\btime signatures?\b", r"\bподпись времени\b", "музыкальный размер"),
    (r"\bghost notes?\b", r"\bпризрачные заметки\b", "призрачные ноты"),
    (r"\bperfect fifths?\b", r"\bидеальная пятая\b", "чистая квинта"),
    (r"\bstrings?\b.{0,70}\bring(?:s|ing)? out\b", r"\bструны звонят\b", "струны звучат"),
)

def polish_local_fallback(source, translated, source_lang="", target_lang="ru", *, topic=""):
    if source_lang != "en" or target_lang != "ru" or topic != "Музыка":
        return translated
    for original, wrong, fixed in _LOCAL_FIXES:
        if re.search(original, source, re.I):
            def replace(match):
                text = match.group(0)
                return fixed.upper() if text.isupper() else fixed.capitalize() if text[0].isupper() else fixed
            translated = re.sub(wrong, replace, translated, flags=re.I)
    return translated


def inspect_contextual(source, translated, source_lang="", target_lang="ru", *, mode="fast", topic=""):
    report = inspect(source, translated, source_lang, target_lang)
    if mode == "fast" or source_lang != "en" or target_lang != "ru":
        return report
    reasons = list(report["reasons"])
    for name, original, expected in _IDIOMS:
        if re.search(original, source, re.I) and not re.search(expected, translated, re.I | re.S):
            reasons.append("idiom:" + name)
    if topic == "Музыка":
        for name, original, expected in _MUSIC_TERMS:
            if re.search(original, source, re.I) and not re.search(expected, translated, re.I | re.S):
                reasons.append("music_term:" + name)
        if re.search(r"\bpalm[ -]mut(?:ing|e[sd]?)\b", source, re.I) and re.search(r"\bприглушени[ея]\s+ладони\b", translated, re.I):
            if "music_term:palm_muting" not in reasons:
                reasons.append("music_term:palm_muting")
    return dict(report, reasons=reasons, ok=not reasons, repair=bool(reasons))


def prefer_contextual(local, online, *, mode="fast"):
    if mode == "fast":
        return prefer_repair(local, online)
    old, new = set(local["reasons"]), set(online["reasons"])
    # Do not fix style/terminology by introducing another factual error.
    important = lambda x: {r for r in x if r in FACT_WARNINGS or r.startswith(("music_term:", "idiom:"))}
    if important(new) - important(old):
        return False
    if mode == "max" and online["ok"]:
        return True
    return (len(important(new)), len(new)) < (len(important(old)), len(old))
