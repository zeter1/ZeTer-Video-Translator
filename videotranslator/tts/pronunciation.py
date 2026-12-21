"""Voice-only normalisation. Never substitute into stored translation or subtitles."""
from __future__ import annotations
import re

DEFAULTS = {"KPI":"кей пи ай", "API":"эй пи ай", "CTR":"си ти ар", "CPC":"си пи си",
            "CPM":"си пи эм", "CPU":"си пи ю", "GPU":"джи пи ю", "FPS":"эф пи эс",
            "USB":"ю эс би", "URL":"ю ар эл", "ИИ":"и и", "FFmpeg":"эф эф эмпег"}


def parse_pronunciation(text):
    entries = {}
    if len(text) > 4000:
        raise ValueError("Словарь длиннее 4 000 знаков")
    for i, line in enumerate(text.splitlines(),1):
        if line.strip():
            key, sep, value = line.partition("=")
            if not sep or not 1 <= len(key.strip()) <= 60 or not 1 <= len(value.strip()) <= 120:
                raise ValueError(f"Строка {i}. Напишите слово = произношение")
            entries[key.strip()] = value.strip()
    return entries


def _unit(number, forms):
    value = int(number)
    return forms[2 if 11 <= value%100 <= 14 else 0 if value%10 == 1
                 else 1 if 2 <= value%10 <= 4 else 2]


_GEN_SMALL = ("нуля", "одного", "двух", "трёх", "четырёх", "пяти", "шести", "семи", "восьми",
              "девяти", "десяти", "одиннадцати", "двенадцати", "тринадцати", "четырнадцати",
              "пятнадцати", "шестнадцати", "семнадцати", "восемнадцати", "девятнадцати")
_GEN_TENS = ("", "", "двадцати", "тридцати", "сорока", "пятидесяти", "шестидесяти",
             "семидесяти", "восьмидесяти", "девяноста")
_GEN_HUNDREDS = ("", "ста", "двухсот", "трёхсот", "четырёхсот", "пятисот", "шестисот",
                 "семисот", "восьмисот", "девятисот")


def _after_preposition(value):
    if not value.isdigit() or len(value) > 3:
        return value
    n = int(value)
    if n < 20:
        return _GEN_SMALL[n]
    tail = n % 100
    parts = [_GEN_HUNDREDS[n//100], _GEN_TENS[tail//10]]
    if tail and (tail < 20 or tail % 10):
        parts.append(_GEN_SMALL[tail if tail < 20 else tail%10])
    return " ".join(filter(None, parts))


def _read_range(match):
    start, end = match["left"], match["right"]
    units = {"$": ("доллара", "долларов"), "₽": ("рубля", "рублей"),
             "%": ("процента", "процентов"), "€": ("евро", "евро")}
    suffix = match["suffix"] or ""
    prefix = match["prefix"] or ""
    if prefix and suffix and prefix != suffix:
        return match[0]
    unit = prefix or suffix
    if match["separator"] == "-" and not unit:
        return match[0]  # Avoid turning identifiers, dates and subtraction into speech ranges.
    ending = ""
    if unit:
        singular = end.endswith("1") and not end.endswith("11")
        ending = " " + units[unit][0 if singular else 1]
    return "от " + _after_preposition(start) + " до " + _after_preposition(end) + ending


def russian_speech(text, custom=""):
    words = {**DEFAULTS, **parse_pronunciation(custom)}
    names = "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))
    text = re.sub(r"(?<!\w)(?:" + names + r")(?!\w)", lambda m: words[m[0]],text)
    text = re.sub(r"(?<![\w.,-])(?P<prefix>[$₽€])?(?P<left>\d{1,12}(?:[.,]\d{1,6})?)"
                  r"\s*(?P<separator>[–—-])\s*(?P=prefix)?(?P<right>\d{1,12}(?:[.,]\d{1,6})?)"
                  r"(?![\d-]|[.,]\d)(?:\s*(?P<suffix>[%$₽€]))?", _read_range, text)
    text = re.sub(r"\bот\s+(\d{1,3})\s+до\s+(\d{1,3})(?!\d|[.,]\d)",
                  lambda m: "от "+_after_preposition(m[1])+" до "+_after_preposition(m[2]), text)
    amounts = {"$": ("доллар","доллара","долларов"), "₽": ("рубль","рубля","рублей"),
               "€": ("евро",)*3, "%": ("процент","процента","процентов")}
    def amount(m):
        number, symbol = m.group("digits"), m.group("unit")
        return number+" "+_unit(number,amounts[symbol])
    text = re.sub(r"(?<![\d.,])(?P<digits>\d{1,12})\s*(?P<unit>[%$₽€])(?!\d)", amount, text)
    text = re.sub(r"(?P<unit>[$₽€])\s*(?P<digits>\d{1,12})(?!\d|[.,]\d)",amount,text)
    return text
