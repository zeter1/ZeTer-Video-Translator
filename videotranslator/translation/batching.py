"""Owner module for: build_translation_batch, parse_translation_batch, split_translation_batches."""

from __future__ import annotations

import hashlib
import math
import re
from videotranslator.config import TRANSLATION_BATCH_MAX_CHARS, TRANSLATION_BATCH_MAX_SEGMENTS


def split_translation_text(text: str) -> list[str]:
    """Bound a single long phrase without dropping any source characters."""
    limit = TRANSLATION_BATCH_MAX_CHARS
    parts = []
    offset = 0
    while len(text) - offset > limit:
        window = text[offset:offset + limit]
        # Prefer a word boundary near the end; unbroken text still progresses.
        boundaries = [match.end() for match in re.finditer(r"\s+", window)
                      if match.end() >= limit // 2]
        end = offset + (boundaries[-1] if boundaries else limit)
        parts.append(text[offset:end])
        offset = end
    if offset < len(text):
        parts.append(text[offset:])
    return parts


def build_translation_batch(items: list[tuple[int, str]]) -> tuple[str, list[tuple[int, str, str]]]:
    """Упаковывает сегменты в один запрос с уникальными парными разделителями."""
    digest_source = "\n".join(f"{index}:{text}" for index, text in items)
    nonce = hashlib.sha256(digest_source.encode("utf-8", errors="replace")).hexdigest()[:10].upper()
    markers = []
    blocks = []
    for order, (index, text) in enumerate(items, 1):
        start = f"__VTSEG_{nonce}_{order:04d}_START__"
        end = f"__VTSEG_{nonce}_{order:04d}_END__"
        markers.append((index, start, end))
        blocks.append(f"{start}\n{text.strip()}\n{end}")
    return "\n".join(blocks), markers


def parse_translation_batch(translated: str, markers: list[tuple[int, str, str]]) -> dict[int, str]:
    """Строго проверяет число, порядок и целостность разделителей пакетного ответа."""
    translated = translated or ""
    for index, start_marker, end_marker in markers:
        if translated.count(start_marker) != 1 or translated.count(end_marker) != 1:
            raise ValueError(f"разделители сегмента {index} отсутствуют или повторяются")
    cursor = 0
    result = {}
    for index, start_marker, end_marker in markers:
        start_pos = translated.find(start_marker, cursor)
        if start_pos < 0 or translated[cursor:start_pos].strip():
            raise ValueError(f"не найден или нарушен начальный разделитель сегмента {index}")
        content_start = start_pos + len(start_marker)
        end_pos = translated.find(end_marker, content_start)
        if end_pos < 0:
            raise ValueError(f"не найден конечный разделитель сегмента {index}")
        value = translated[content_start:end_pos].strip()
        if not value:
            raise ValueError(f"пустой перевод сегмента {index}")
        if start_marker in value or end_marker in value:
            raise ValueError(f"дублирован разделитель сегмента {index}")
        result[index] = value
        cursor = end_pos + len(end_marker)
    if translated[cursor:].strip():
        raise ValueError("после последнего разделителя найден посторонний текст")
    if len(result) != len(markers):
        raise ValueError("число переведённых сегментов не совпадает с запросом")
    return result


_CONTEXT_MAX_SECONDS = 35.0
_CONTEXT_MAX_GAP = 0.8
_CONTEXT_NON_SPEECH = re.compile(r"^\s*(?:[♪♫]|\[(?:music|музыка|applause|silence|тишина|аплодисменты)\]|\((?:music|музыка|applause|silence)\))", re.I)


def context_window_metadata(segments, raw_segments):
    """Use only uniquely identifiable, unchanged ASR rows for expanded context.

    Legacy merge/join still determines checkpoint and subtitle rows. A merged
    or ambiguous row remains translatable but is isolated from other rows.
    Raw positions also prevent crossing a hidden/filtered ASR fragment.
    """
    def signature(row):
        if not isinstance(row, dict):
            return None
        try:
            start, end = float(row["start"]), float(row["end"])
        except (KeyError, ValueError, TypeError, OverflowError):
            return None
        text = str(row.get("text") or "").strip()
        if not text or not math.isfinite(start) or not math.isfinite(end) or end <= start:
            return None
        return start, end, text

    positions = {}
    for position, row in enumerate(raw_segments):
        key = signature(row)
        if key is not None:
            positions.setdefault(key, []).append(position)
    metadata = []
    for row in segments:
        matches = positions.get(signature(row), [])
        if len(matches) != 1:
            metadata.append(None)
            continue
        position = matches[0]
        raw = dict(raw_segments[position])
        raw["_context_raw_index"] = position
        metadata.append(raw)
    return metadata


def _context_boundary(previous, following, first, segments):
    """Treat unavailable timing/metadata as a boundary; never mutate recovery rows."""
    old_id, old = previous
    new_id, new = following
    if new_id != old_id + 1 or old_id < 1 or new_id > len(segments):
        return True
    for record in (old, new):
        if (record.get("manual") or record.get("skip_tts") or record.get("translated")
                or not str(record.get("source") or "").strip()
                or _CONTEXT_NON_SPEECH.search(str(record.get("source") or ""))):
            return True
    try:
        start, end = float(old["start"]), float(old["end"])
        next_start, next_end = float(new["start"]), float(new["end"])
        window_start = float(first[1]["start"])
    except (KeyError, ValueError, TypeError, OverflowError):
        return True
    if (not all(math.isfinite(x) for x in (start, end, next_start, next_end, window_start))
            or end <= start or next_end <= next_start or next_start < start
            or not -.12 <= next_start - end <= _CONTEXT_MAX_GAP
            or next_end - window_start > _CONTEXT_MAX_SECONDS):
        return True
    old_meta, new_meta = segments[old_id-1], segments[new_id-1]
    if not isinstance(old_meta, dict) or not isinstance(new_meta, dict):
        return True
    if "_context_raw_index" in old_meta or "_context_raw_index" in new_meta:
        if ("_context_raw_index" not in old_meta or "_context_raw_index" not in new_meta
                or new_meta["_context_raw_index"] != old_meta["_context_raw_index"] + 1):
            return True
    for keys in (("_language", "language"), ("_speaker", "speaker", "speaker_id")):
        old_value = next((old_meta[k] for k in keys if old_meta.get(k) is not None), None)
        new_value = next((new_meta[k] for k in keys if new_meta.get(k) is not None), None)
        if old_value != new_value:
            return True
    return False


def split_translation_batches(records: list[tuple[int, dict]], *,
                              context_segments=None) -> list[list[tuple[int, dict]]]:
    """Legacy batching by default; opt-in contiguous bounded windows for smart/max.

    IDs, source, times and checkpoint records are untouched. Metadata is the
    original 1-based segment ordering, not persisted as a new checkpoint schema.
    Tagged provider responses still require strict parsing; this is window
    planning, not a guarantee of contextual translation or semantic alignment.
    """
    batches = []
    current = []
    current_chars = 0
    for index, record in records:
        text = str(record.get("source") or "")
        estimated = len(text) + 100
        if current and (len(current) >= TRANSLATION_BATCH_MAX_SEGMENTS
                        or current_chars + estimated > TRANSLATION_BATCH_MAX_CHARS
                        or (context_segments is not None and _context_boundary(
                            current[-1], (index, record), current[0], context_segments))):
            batches.append(current)
            current = []
            current_chars = 0
        current.append((index, record))
        current_chars += estimated
    if current:
        batches.append(current)
    return batches
