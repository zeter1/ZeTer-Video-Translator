"""Caption options shared by the desktop form, durable jobs and the media renderer."""
import math
import re

# Only bundled Windows family names, never user paths or free-form ASS fields.
FONTS = {
    "Segoe UI": "segoeuib.ttf", "Arial": "arialbd.ttf", "Verdana": "verdanab.ttf",
    "Tahoma": "tahomabd.ttf", "Calibri": "calibrib.ttf", "Georgia": "georgiab.ttf",
    "Times New Roman": "timesbd.ttf", "Trebuchet MS": "trebucbd.ttf",
    "Consolas": "consolab.ttf", "Impact": "impact.ttf",
}
DEFAULTS = dict(mode="dub", format="burn", font="Segoe UI", size=52, x=50, y=87,
                color="#ffffff", outline="#000000", stroke=2, box=True, opacity=70, lines=2)
LIMITS = dict(size=(12, 160), x=(0, 100), y=(0, 100), stroke=(0, 10), opacity=(0, 100), lines=(1, 2))
CHOICES = dict(mode=("dub", "orig", "both"), format=("burn", "track", "srt"), font=tuple(FONTS))


def options(value=None, *, strict=False):
    """Missing settings on old tasks retain the original dubbing path."""
    out = DEFAULTS.copy()
    if not isinstance(value, dict):
        if strict and value is not None:
            raise ValueError("Повреждены параметры субтитров.")
        return out
    for key, v in value.items():
        valid = False
        if key in CHOICES:
            valid = isinstance(v, str) and v in CHOICES[key]
        elif key in LIMITS:
            lo, hi = LIMITS[key]
            if key in ("x", "y"):
                valid = type(v) in (float, int) and lo <= v <= hi and math.isfinite(v)
            else:
                valid = type(v) is int and lo <= v <= hi
        elif key in ("color", "outline"):
            valid = isinstance(v, str) and bool(re.fullmatch(r"#[a-fA-F0-9]{6}", v))
        elif key == "box":
            valid = type(v) is bool
        if valid:
            out[key] = v
        elif strict:
            raise ValueError("Недопустимый параметр субтитров.")
    if strict and "mode" not in value:
        raise ValueError("Не выбран режим перевода.")
    return out


def job_options(app):
    chosen = options(getattr(app, "subtitles", None))
    return chosen if chosen["mode"] != "dub" else None


def action_label(value):
    mode = options(value)["mode"]
    return {"orig": "Собрать видео с субтитрами", "both": "Озвучить и добавить субтитры",
            "dub": "Озвучить и собрать"}[mode]
