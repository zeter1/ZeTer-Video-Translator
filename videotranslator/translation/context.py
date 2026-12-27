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


def polish_course(source, text, topic):
    if not topic:
        return text
    for term, wrong, fixed in _TERMS.get(topic, ()):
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
    if re.search(r"\byou(?:r|rs|rself)?\b", source, re.I):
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
