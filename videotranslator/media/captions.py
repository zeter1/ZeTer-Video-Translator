"""Build translated captions in the private job directory before MP4 publication."""
from __future__ import annotations

import math
import os
from pathlib import Path
import re
import tempfile
from dataclasses import dataclass

from videotranslator.core.cancel import CancelledError
from videotranslator.media.process import run_subprocess
from videotranslator.reports.output import _pause_shifted_time, _srt_timestamp
from videotranslator.subtitles import FONTS, options


def _ass_time(seconds):
    hh, rest = divmod(round(seconds * 100), 360000)
    mm, rest = divmod(rest, 6000)
    return f"{hh}:{mm:02}:{rest//100:02}.{rest%100:02}"


def _color(rgb, opacity=100):
    alpha = round(255 * (100-opacity) / 100)
    return f"&H{alpha:02X}{rgb[5:7]}{rgb[3:5]}{rgb[1:3]}"


def _literal(text):
    # Prevent translation text from becoming ASS drawing, timing or styling commands.
    return text.replace("\\", "\\\u200b").replace("{", "｛").replace("}", "｝")


def _measure(style):
    size = style["size"]
    try:
        from PIL import ImageFont
        font = ImageFont.truetype(str(Path(os.environ.get("WINDIR", "C:/Windows")) /
                                     "Fonts" / FONTS[style["font"]]), size)
        return font.getlength, sum(font.getmetrics())
    except (ImportError, OSError):
        # Portable builds without Windows font files use conservative line widths.
        return lambda text: sum(size * (1 if ord(ch) > 2000 or ch.isupper() else .72)
                                for ch in text), round(size*1.25)


def _wrap(text, width, measure):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}" if line else word
        if measure(trial) <= width:
            line = trial
            continue
        if line:
            lines.append(line)
        line = word
        while len(line) > 1 and measure(line) > width:
            lo, hi = 1, len(line)
            while hi-lo > 1:
                mid = (lo+hi)//2
                if measure(line[:mid]) <= width:
                    lo = mid
                else:
                    hi = mid
            lines.append(line[:lo])
            line = line[lo:]
    if line:
        lines.append(line)
    return lines


def _cues(segments, pauses, duration):
    rows = []
    for row in segments:
        text = " ".join(str(row.get("translated") or "").replace("\0", "").split())
        start, end = float(row["start"]), float(row["end"])
        if not text or not math.isfinite(start) or not math.isfinite(end) or end <= start:
            raise ValueError("Проверьте текст и время показа переведённых реплик.")
        start = _pause_shifted_time(start, pauses)
        end = min(duration, _pause_shifted_time(end, pauses))
        if end <= start:
            raise ValueError("Реплика выходит за пределы видео. Проверьте её время.")
        rows.append((start, end, text))
    if not rows:
        raise ValueError("Нет переведённых реплик для субтитров.")
    ordered = []
    for start, end, text in sorted(rows, key=lambda row: row[0]):
        if ordered and start < ordered[-1][1]:
            a, b, prev = ordered[-1]
            if start-a < .04 or end <= b:
                ordered[-1] = (a, max(b, end), prev+" "+text)
                continue
            ordered[-1] = (a, start, prev)
        ordered.append((start, end, text))
    return ordered


def _ass(cues, style, aspect, cancel):
    w, h = round(1080*aspect), 1080
    size, stroke = style["size"], style["stroke"]
    padding = round(.18*size) if style["box"] else 0
    border = 4 if style["box"] else 1
    measure, height = _measure(style)
    script = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
        "ScaledBorderAndShadow: yes", "WrapStyle: 2", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Main,{style['font']},{height},{_color(style['color'])},&H00000000,"
        f"{_color(style['outline'])},{_color('#000000', style['opacity'])},"
        f"-1,0,0,0,100,100,0,0,{border},{stroke},{padding},5,0,0,0,1", "",
        "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    pad = stroke + padding + 4
    for start, end, text in cues:
        if cancel is not None and cancel.is_set():
            raise CancelledError()
        lines = _wrap(_literal(text), max(1, w*.91 - 2*pad), measure)
        limit = style["lines"]
        pages = [lines[i:i+limit] for i in range(0, len(lines), limit)]
        total = sum(len(" ".join(page)) for page in pages)
        offset = 0
        for page in pages:
            t0 = _ass_time(start + (end-start)*offset/total)
            offset += len(" ".join(page))
            t1 = _ass_time(start + (end-start)*offset/total)
            if t0 == t1:
                raise ValueError("Слишком короткая реплика для этого размера субтитров.")
            half_w = max(map(measure, page)) / 2 + pad
            half_h = height * len(page) / 2 + pad
            x = round(min(w-half_w, max(half_w, w*style["x"]/100)))
            y = round(min(h-half_h, max(half_h, h*style["y"]/100)))
            line = r"\N".join(page)
            script.append(f"Dialogue: 0,{t0},{t1},Main,,0,0,0,,{{\\pos({x},{y})}}{line}")
    return "\n".join(script)+"\n"


def _filter_path(path):
    # Two escaping layers: filtergraph and the AVOption filename. No shell involved.
    value = path.resolve().as_posix().replace("'", "\\'").replace(":", "\\:")
    return "ass=filename='" + value.replace("'", "'\\''") + "'"


@dataclass(frozen=True)
class Captions:
    path: Path
    format: str
    original: bool
    filter: str
    language: str
    cues: list

    def mux_track(self, ffmpeg, candidate, cancel, timeout):
        target = self.path.with_name("with_subtitles.mp4")
        cmd = [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", candidate, "-f", "srt", "-i", str(self.path),
               "-map", "0:V:0", "-map", "0:a:0", "-map", "1:s:0", "-c", "copy", "-c:s", "mov_text",
               "-metadata:s:s:0", "language="+self.language, "-disposition:s:0", "default",
               "-movflags", "+faststart", str(target)]
        result = run_subprocess(cmd, timeout=timeout, cancel_event=cancel, max_capture_bytes=1024*1024)
        if result.returncode:
            raise RuntimeError("Не удалось добавить дорожку субтитров. "+result.stderr[-400:])
        # Verify the serialized track, not merely the presence of a subtitle stream.
        check = self.path.with_name("extracted.srt")
        result = run_subprocess([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(target),
                                 "-map", "0:s:0", str(check)], timeout=timeout,
                                cancel_event=cancel, max_capture_bytes=1024*1024)
        if result.returncode or not check.is_file():
            raise RuntimeError("Не удалось прочитать дорожку субтитров.")
        blocks = check.read_text(encoding="utf-8-sig").strip().split("\n\n")
        if len(blocks) != len(self.cues):
            raise RuntimeError("В дорожке субтитров изменилось число реплик.")
        for block, (start, end, text) in zip(blocks, self.cues):
            parts = block.splitlines()
            if (len(parts) < 3 or " ".join(parts[2:]) != text or
                    parts[1] != f"{_srt_timestamp(start)} --> {_srt_timestamp(end)}"):
                raise RuntimeError("Изменился текст или время показа субтитров в MP4.")
        return str(target)

    def publish_srt(self, output):
        target = Path(output).with_suffix(".srt")
        data = self.path.read_bytes()
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".vt-caption-", delete=False) as f:
            tmp = Path(f.name)
        try:
            with tmp.open("wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if not data or tmp.read_bytes() != data:
                raise OSError("Не удалось проверить сохранённые субтитры.")
            if os.name == "nt":
                os.rename(tmp, target)
            else:
                os.link(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
        return target


def prepare_captions(settings, segments, pauses, duration, directory, source_video, language, cancel):
    style = options(settings, strict=True)
    fmt = style["format"]
    cues = _cues(segments, pauses, duration)
    if fmt == "burn":
        path = Path(directory)/"translated.ass"
        w, h = source_video.get("width"), source_video.get("height")
        if not w or not h:
            raise ValueError("Не удалось определить размер кадра для субтитров.")
        aspect = (w / h) * source_video.get("sar", 1)
        if source_video.get("rotation", 0) % 180:
            aspect = 1 / aspect
        content = _ass(cues, style, aspect, cancel)
    else:
        path = Path(directory)/"translated.srt"
        content = "\n\n".join(f"{i}\n{_srt_timestamp(a)} --> {_srt_timestamp(b)}\n{text}"
                               for i,(a,b,text) in enumerate(cues,1))+"\n"
    path.write_text(content, encoding="utf-8", newline="\n")
    code = {"ru":"rus", "en":"eng", "uk":"ukr", "de":"deu", "fr":"fra", "es":"spa", "it":"ita",
            "pl":"pol", "pt":"por", "ja":"jpn", "ko":"kor", "zh":"zho"}.get(language, "und")
    return Captions(path, fmt, style["mode"]=="orig", _filter_path(path) if fmt=="burn" else "", code, cues)

def encode_original(ffmpeg, source, directory, timing, burn, timeout, encode, validate,
                    encoders, log, diagnostic, cancel):
    video, audio = timing["video"], timing["audio"]
    duration = timing["format_duration"]
    # One video pass for captions. Prefer a lossless remux for standard MP4 audio codecs.
    sound = ["-c:a", "copy"] if audio["codec"] in ("aac", "mp3", "ac3", "alac", "eac3") else [
        "-c:a", "aac", "-b:a", "192k"]
    def attempts():
        if not burn:
            yield "stream copy", ["-c:v", "copy"]
        yield from encoders(ffmpeg, 0, duration, log=log, diagnostic=diagnostic)
    error = ""
    for index, (name, args) in enumerate(attempts(), 1):
        output = str(Path(directory) / f"original_{index}.mp4")
        cmd = [ffmpeg, "-nostdin", "-y", "-i", source, "-map", f"0:{video['index']}",
               "-map", f"0:{audio['index']}", "-map_chapters", "-1",
               *(["-vf", burn] if burn else []), *args, *sound, "-movflags", "+faststart", output]
        if log:
            log(f"   Оригинальный звук · {name} · {sound[1]}")
        if diagnostic:
            diagnostic("video_encoder_attempt_started", encoder_name=name, attempt=index, timeout_sec=timeout)
        result = encode(cmd, timeout=timeout, log=log, cancel_event=cancel, heartbeat_cb=diagnostic)
        if not result.returncode and validate(output, encoder_name=name, return_code=0)[0]:
            if diagnostic:
                diagnostic("video_encoder_selected", encoder_name=name, attempt=index)
            return output
        error = (result.stderr or "")[-650:] if result.returncode else "Нарушена длительность или задержка звука."
        if diagnostic:
            diagnostic("video_encoder_attempt_failed", level="warning", encoder_name=name, attempt=index,
                       return_code=result.returncode, stderr_tail=error)
    raise RuntimeError("Не удалось собрать видео с исходным звуком. " + error)
