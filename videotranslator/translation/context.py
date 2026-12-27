"""Translation context helpers.

Keeps previous segments available for future context-aware engines.
"""
from __future__ import annotations
from collections import deque

class TranslationContext:
    def __init__(self, size=3):
        self.items=deque(maxlen=size)

    def add(self, text):
        self.items.append(str(text))

    def get(self):
        return list(self.items)


import re


def join_sentences(segments, key, checkpoint):
    """Keep translated legacy rows intact. Group uninterrupted sentence fragments."""
    result = []
    for src in segments:
        part = dict(src)
        text = str(part.get("text") or "").strip()
        if not text:
            continue
        def cached(row):
            return key(row["start"], row["end"], row["text"]) in checkpoint
        if result:
            prev = result[-1]
            gap = part["start"] - prev["end"]
            before = prev["text"].rstrip()
            if (not cached(prev) and not cached(part) and -.12 <= gap <= .42
                    and part["end"] - prev["start"] <= 13.0
                    and len(before) + len(text) <= 235
                    and not (re.search(r"\d+$", before)
                             and re.sub(r"\d+$", "", before) == re.sub(r"\d+$", "", text))
                    and not re.search(r'[.!?…]["”»)]*$', before)
                    and (text[0].islower() or before.endswith((",", ":", ";", "–", "—")))
                    and prev.get("_language") == part.get("_language")):
                if "_pieces" not in prev:
                    prev["_pieces"] = [(prev["start"], prev["end"], before)]
                prev["_pieces"].append((part["start"], part["end"], text))
                prev["text"] = before + " " + text
                prev["end"] = max(prev["end"], part["end"])
                continue
        result.append(part)
    return result


def subtitle_segments(translated, groups):
    """Project the spoken sentence onto its original subtitle windows without losing words."""
    out = []
    for row in translated:
        parts = groups.get((row["start"], row["end"]))
        words = row["translated"].split()
        if not parts or len(words) < len(parts):
            out.append(row)
            continue
        weights = [max(0.08, end-start) for start, end, _ in parts]
        first = 0
        for i, (start, end, source) in enumerate(parts):
            last = len(words)
            if i < len(parts)-1:
                aim = round(sum(weights[:i+1])/sum(weights)*len(words))
                lo, hi = first+1, len(words)-(len(parts)-i-1)
                last = min(range(lo, hi+1), key=lambda k:
                           abs(k-aim) - 1.4*bool(re.search(r"[,.!?;:]$", words[k-1])))
            out.append(dict(start=start, end=end, source=source,
                            translated=" ".join(words[first:last])))
            first = last
    return out


# Corrections are enabled by evidence in the source, not a global replace.
_TERMS = {
    "Реклама": (
        (r"traffic", r"транспорт(а|у|ом|е)?", r"трафик\1"),
        (r"leads?", r"зацепк(?:а|и|ой|у|е|ам|ами|ах)", None),
        (r"clicks?", r"щелч(ок|ки|ка|ков|ком|кам|ками|ках)", None),
        (r"campaigns?", r"компани(ю|и|я|ей|й|ям|ями|ях)", r"кампани\1"),
        (r"conversion rate", r"скорость преобразования", "коэффициент конверсии"),
        (r"ad spend", r"расходы на объявления", "расходы на рекламу"),
        (r"sales?", r"распродаж(а|у|и|ей|е)", r"продаж\1"),
    ),
    "Программирование": (
        (r"source code", r"код источника", "исходный код"),
        (r"pull request", r"запрос на вытягивание", "запрос на слияние"),
        (r"repository", r"хранилище кода", "репозиторий"),
        (r"variable", r"переменная величина", "переменная"),
    ),
    "Видеомонтаж": (
        (r"timeline", r"временн(?:ая|ую) шкал(?:а|у)", "таймлайн"),
        (r"frame rate", r"скорость кадра", "частота кадров"),
        (r"keyframe", r"ключевая рамка", "ключевой кадр"),
    ),
}


def detect_topic(text, *, include_music=False):
    sample = text.lower()
    patterns = {
        "Реклама": r"\b(?:ads?|advertising|marketing|campaigns?|conversions?|targeting|adsets?|funnel|cpc|roas)\b",
        "Программирование": r"\b(?:code|python|javascript|repository|compiler|git|variables?|functions?)\b",
        "Видеомонтаж": r"\b(?:footage|timeline|keyframes?|premiere|davinci|codecs?|rendering|clips?)\b",
    }
    if include_music:
        patterns["Музыка"] = r"\b(?:guitars?|chords?|fretboard|frets?|arpeggios?|metronome|strumming|palm muting|time signature|scales?|octaves?|semitones?|drummers?)\b"
    scores = {k: len(set(re.findall(p, sample))) for k,p in patterns.items()}
    theme = max(scores, key=scores.get)
    return theme if scores[theme] >= 2 else ""


# Stable task IDs, independent of translated UI labels. Auto currently has
# evidence only for English; other source languages use the neutral profile.
TOPIC_PROFILES = ("auto", "general", "music", "it", "education", "business", "video-games")

# Count distinct evidence families, not repetitions or inflected variants.
# Single ambiguous words ("note", "bass", "mouse", "lead") never qualify.
_PROFILE_SIGNALS = {
    "music": (
        r"\b(?:metronome|tempo marking|beats per minute)\b",
        r"\b(?:arpeggios?|chord voicings?|chord progressions?|chords?)\b",
        r"\b(?:fretboard|frets?|guitar strings?|guitars?)\b",
        r"\b(?:sheet music|time signatures?|key signatures?|semitones?)\b",
        r"\b(?:drum kits?|drummers?|palm muting|strumming)\b",
    ),
    "it": (
        r"\b(?:source code|compilers?|debuggers?|python|javascript)\b",
        r"\b(?:git commits?|pull requests?|git repositor(?:y|ies)|version control)\b",
        r"\b(?:stack traces?|exceptions?|unit tests?|test suites?)\b",
        r"\b(?:database queries|sql|database schemas?)\b",
        r"\b(?:api endpoints?|http requests?|dependency management|software packages?)\b",
    ),
    "education": (
        r"\b(?:research hypotheses|hypothesis testing|research methods?)\b",
        r"\b(?:peer review|academic journals?|research papers?)\b",
        r"\b(?:control groups?|randomized trials?|experimental design)\b",
        r"\b(?:learning objectives?|course syllab(?:us|i)|classroom assessment)\b",
        r"\b(?:statistical significance|confidence intervals?|sample sizes?)\b",
    ),
    "business": (
        r"\b(?:marketing campaigns?|advertising budgets?|ad spend)\b",
        r"\b(?:gross margins?|net profit|operating expenses)\b",
        r"\b(?:purchase orders?|accounts payable|balance sheets?)\b",
        r"\b(?:sales funnels?|customer acquisition|conversion rates?)\b",
        r"\b(?:quarterly earnings|cash flow|financial forecasts?)\b",
    ),
    "video-games": (
        r"\b(?:multiplayer matchmaking|save points?|gameplay mechanics)\b",
        r"\b(?:non-player characters?|quest logs?|skill trees?)\b",
        r"\b(?:hit points?|respawn points?|boss fights?)\b",
        r"\b(?:video codecs?|video rendering|color grading|colour grading)\b",
        r"\b(?:keyframes?|frame rates?|editing timelines?)\b",
        r"\b(?:audio tracks?|video footage|video transitions?)\b",
    ),
}


def resolve_topic_profile(text, source_language, requested="auto"):
    """Return a stable profile ID; uncertain or competing evidence stays neutral."""
    if requested in TOPIC_PROFILES and requested != "auto":
        return requested
    if source_language != "en":
        return "general"
    sample = str(text or "")
    scores = {
        profile: sum(bool(re.search(pattern, sample, re.I)) for pattern in patterns)
        for profile, patterns in _PROFILE_SIGNALS.items()
    }
    # Even a stronger competing topic can reflect a mixed video. Do not
    # enable document-wide terminology when two domains independently qualify.
    eligible = [profile for profile, score in scores.items() if score >= 2]
    return eligible[0] if len(eligible) == 1 else "general"


def legacy_topic_for_profile(profile, source_language, target_language):
    """Only enable existing Russian rules for their supported pair."""
    if (source_language, target_language) != ("en", "ru"):
        return ""
    return {
        "music": "Музыка",
        "it": "Программирование",
        "business": "Реклама",
        "video-games": "Видеомонтаж",
    }.get(profile, "")


# For new modes, keep only narrow multiword/unambiguous source triggers.
# Legacy fast still uses its full historical correction and formality behavior.
_STRICT_TERMS = frozenset(("source code", "pull request", "frame rate",
                           "keyframe", "conversion rate", "ad spend"))


def polish_course(source, text, topic, *, strict=False):
    if not topic:
        return text
    for term, wrong, fixed in _TERMS.get(topic, ()):
        if strict and term not in _STRICT_TERMS:
            continue
        if not re.search(r"\b(?:" + term + r")\b", source, re.I):
            continue
        if term == "leads?" and re.search(r"\bleads?\s+(to|you|us|them|the way)\b", source, re.I):
            continue
        if term == "campaigns?" and re.search(r"\bcompan(?:y|ies)\b", source, re.I):
            continue
        def replace(m):
            old = m.group().lower()
            if fixed is not None:
                new = m.expand(fixed)
            elif old.startswith("зацепк"):
                new = "заявк" + old[6:]
            else:
                new = "клик" + old[5:] if old != "щелчок" else "клик"
            return new.capitalize() if m.group()[0].isupper() else new
        text = re.sub(r"\b(?:" + wrong + r")\b", replace, text, flags=re.I)
    if not strict and re.search(r"\byou(?:r|rs|rself)?\b", source, re.I):
        for old, new in (("ты можешь", "вы можете"), ("ты хочешь", "вы хотите"),
                         ("ты должен", "вы должны"), ("ты делаешь", "вы делаете"),
                         ("ты видишь", "вы видите"), ("ты будешь", "вы будете"),
                         ("тебе нужно", "вам нужно"), ("если тебя", "если вас"),
                         ("твой", "ваш"), ("твоя", "ваша"), ("твою", "вашу"),
                         ("твои", "ваши"), ("твоё", "ваше")):
            text = re.sub(r"\b"+old+r"\b", lambda m: new.capitalize() if m[0][0].isupper() else new,
                          text, flags=re.I)
    return text


def concise_speech(text, seconds):
    if len(text) <= max(15, seconds * 14):
        return text
    for old, new in (("для того, чтобы", "чтобы"), ("в настоящий момент", "сейчас"),
                     ("в том случае, если", "если"), ("по той причине, что", "потому что"),
                     ("у вас есть возможность", "вы можете"), ("на самом деле, ", "")):
        text = re.sub(r"\b"+old, lambda m: new.capitalize() if m[0][0].isupper() else new,
                      text, flags=re.I)
    return text.strip() or text
