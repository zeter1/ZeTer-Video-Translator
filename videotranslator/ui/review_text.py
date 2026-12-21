"""One TXT format shared by the Windows and classic review views."""
from pathlib import Path
import re
from tkinter import filedialog
from videotranslator.ui import dialogs as messagebox
from videotranslator.core.diagnostics import safe_log_filename
from videotranslator.core.paths import get_translated_texts_dir
from videotranslator.core.io import atomic_write_text
from videotranslator.core.timefmt import fmt_time


def format_source(segments_copy) -> str:
    lines = []
    for idx, seg in enumerate(segments_copy, 1):
        lines.append(f"### {idx:03d} | {fmt_time(seg.get('start', 0.0))} -> {fmt_time(seg.get('end', 0.0))}")
        lines.append((seg.get("source") or "").strip())
        lines.append("")
    return "\n".join(lines).strip() + "\n"

def format_translation(segments_copy) -> str:
    lines = [
        "# Файл правки перевода.",
        "# Можно менять только текст после строки ПЕРЕВОД:",
        "# Строки вида ### 001 | 00:00 -> 00:05 и ### END лучше не менять.",
        "",
    ]
    for idx, seg in enumerate(segments_copy, 1):
        lines.append(f"### {idx:03d} | {fmt_time(seg.get('start', 0.0))} -> {fmt_time(seg.get('end', 0.0))}")
        lines.append("ИСХОДНЫЙ:")
        lines.append((seg.get("source") or "").strip())
        lines.append("ПЕРЕВОД:")
        lines.append((seg.get("translated") or "").strip())
        lines.append("### END")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"

def parse_translation(text: str, segments_copy) -> dict[int, str]:
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    pattern = re.compile(
        r"(?ms)^###\s+(\d+)\s+\|[^\n]*\nИСХОДНЫЙ:\n.*?\nПЕРЕВОД:\n(.*?)^### END\s*$"
    )
    updates = {}
    for match in pattern.finditer(normalized):
        idx = int(match.group(1)) - 1
        if 0 <= idx < len(segments_copy):
            updates[idx] = match.group(2).strip()
    return updates

def save_text(text: str, parent_window, input_path, target_info) -> str:
    default_name = safe_log_filename(Path(input_path).stem or "translation")
    target_code = str(target_info.get("code") or "target").replace("-", "_")
    path = filedialog.asksaveasfilename(
        parent=parent_window,
        title="Сохранить текст перевода",
        initialdir=str(get_translated_texts_dir()),
        initialfile=f"{default_name}_{target_code}_edit.txt",
        defaultextension=".txt",
        filetypes=[("Текстовый файл", "*.txt"), ("Все файлы", "*.*")],
    )
    if not path:
        return ""
    atomic_write_text(Path(path), text)
    messagebox.showinfo("TXT сохранён", path, parent=parent_window)
    return path
