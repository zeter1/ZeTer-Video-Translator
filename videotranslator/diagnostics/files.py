"""Owner module for: problem_log_relative_path, find_previous_problem_summary, archive_legacy_problem_logs, write_problem_logs_guide, _is_owned_problem_session...."""

from __future__ import annotations

from pathlib import Path
import importlib.metadata as importlib_metadata
import os
import re
from datetime import datetime
import time
from videotranslator.config import PROBLEM_LOG_MAX_FILES, PROBLEM_LOG_RETENTION_DAYS, PROBLEM_MANIFEST_SCHEMA_VERSION
from videotranslator.core.io import atomic_write_text, read_json_file


def problem_log_relative_path(root: Path, path: Path) -> str:
    """Возвращает переносимый путь внутри папки журналов."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return path.name


def find_previous_problem_summary(directory: Path) -> tuple[dict, Path | None]:
    """Находит сводку прошлой сессии в новой или старой структуре."""
    index = read_json_file(directory / "latest_session.json")
    files = index.get("files") if isinstance(index.get("files"), dict) else {}
    relative_summary = files.get("summary") or index.get("summary") or ""
    if relative_summary:
        try:
            candidate = (directory / str(relative_summary)).resolve()
            if (candidate.is_relative_to(directory.resolve()) and candidate.name == "summary.json"
                    and candidate.parent.name == f"session_{index.get('session_id')}"):
                summary = read_json_file(candidate)
                if summary and summary.get("session_id") == index.get("session_id"):
                    return summary, candidate
        except (OSError, ValueError):
            pass

    legacy_path = directory / "latest_problem_summary.json"
    legacy = read_json_file(legacy_path)
    if legacy:
        return legacy, legacy_path
    return {}, None


def archive_legacy_problem_logs(directory: Path) -> dict[str, Path]:
    """Переносит только известные старые журналы в legacy_flat_logs без удаления."""
    candidates = []
    for pattern in ("problems_*.jsonl", "session_summary_*.json", "latest_problem_summary.json"):
        candidates.extend(path for path in directory.glob(pattern) if path.is_file())
    if not candidates:
        return {}

    legacy_dir = directory / "legacy_flat_logs"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    moved = {}
    for source in sorted(set(candidates), key=lambda path: path.name.lower()):
        target = legacy_dir / source.name
        if target.exists():
            stem, suffix = source.stem, source.suffix
            counter = 2
            while target.exists():
                target = legacy_dir / f"{stem}_{counter}{suffix}"
                counter += 1
        try:
            source_key = str(source.resolve())
            os.replace(source, target)
            moved[source_key] = target
        except OSError:
            continue
    return moved


def write_problem_logs_guide(directory: Path):
    """Создаёт короткую инструкцию, с которой Codex начинает анализ журналов."""
    guide = """# Логи проблем — инструкция для Codex

Журналы находятся в папках `ГГГГ-ММ-ДД` по местной дате. Обычные текстовые журналы `video_translator*.txt` находятся рядом с папками `session_<ID>`. При переходе через полночь один ID сохраняется, события продолжаются в новой папке даты; сводки и счётчики накопительные. Старые журналы могут оставаться в прежней структуре.

## С чего начинать анализ

1. Начните с указанной пользователем сессии. Иначе выберите `latest_error_session.json` (ошибка), `latest_interrupted_session.json` (нет штатного завершения), `latest_success_session.json` (проверенный сохранённый перевод) или `latest_session.json` (последний запуск). Сверьте ID, дату, версию и наличие файлов. Старые указатели могут отсутствовать.
2. В папке сессии сначала прочитайте `report.md` и `summary.json`. Если есть `diagnostic_health.json`, часть данных могла не записаться.
   Сравните `last_failed_assembly` с последними запусками в `assemblies`. Сверьте sequence, этап, попытку кодера, конец звука и видео, проверку и сохранение. Скорость FFmpeg относится к записи видео, ускорение речи указано отдельно.
3. Затем изучите `problems.jsonl`: там только предупреждения и ошибки.
4. При необходимости объедините `events.jsonl` и `problems.jsonl` по `sequence` из всех дат с тем же ID сессии — это полная сохранённая хронология.
5. `manifest.json` описывает назначение файлов, версию схемы и границы проверки.

## Разбор и проверка исправления, схема 6

Сначала проверьте `build_info.json`, `diagnostics_quality` и `diagnostic_health.json`. Из `files_summary.json` выберите нужные `video_id` и `run_id`. Итоги пакета относятся только к последнему пакету. Сравните первую ошибку с последним успешным шагом и конечным состоянием этой попытки. В `incidents.jsonl` сверьте этап, номер фразы, исход и событие восстановления. В `quality.jsonl` указано время исходника. Пропущенные измерения нельзя считать нулевыми. При остановке сравните `observer.jsonl`, рост файла, кадры, загрузку и время без прогресса. Отсутствие отклика не доказывает зависание.

Для исправления сверьте traceback, source_frames и source_location с кодом нужной версии. Место регистрации может отличаться от причины. Проверьте гипотезу на воспроизводимом примере. После исправления сравните новую попытку с прежней по fingerprint, этапу, проверке дорожек и сохранению. Метки качества требуют проверки фрагмента. Данные раздела «Где ушло время» показывают измеренные максимумы, без оценки причины.

Сводка и отчёт содержат выборку. Дневные части дополняют друг друга. Ограничения, ошибки записи и пропуски проверяйте до вывода об отсутствии проблемы. Не передавайте сырые логи. Даже ZIP следует просмотреть перед отправкой.

## Правила интерпретации

- `summary.json` и `report.md` обновляются во время работы; статус `running` не является ошибкой.
- Сессия `interrupted` означает, что прошлый процесс не записал штатное завершение.
- Поле `codex_analysis` содержит подсказки, а не неподтверждённые факты.
- Одинаковые проблемы объединены по `signature`; `occurrences_total` показывает точное число повторов.
- В JSONL сохраняются первые 3 примера и редкие контрольные повторы; точная политика описана в `manifest.json`, а `stored_samples` показывает число строк на диске.
- Карточки `issue_cards` содержат доказательства, вероятную причину, место поиска, исправление и проверку.
- У warning/error в `diagnostic` есть стабильные `event_code`, `family`, `pipeline_stage`, `failure_kind`, `impact`, `recovery_action` и `signature`.
- Для перевода поле `response_validation` объясняет, почему строка провайдера признана Error/HTML/block page и была заблокирована до checkpoint/TTS.
- При исправлении начинайте с первой высокоприоритетной `issue_card`, затем ищите указанные `code_search`; не читайте весь проект без необходимости.
- Секреты в URL и полях токенов маскируются. Большие списки сокращаются с сохранением общего количества.
- Нельзя считать GUI, сеть, реальный FFmpeg или итоговое видео проверенными только по статическому анализу кода.

Старые журналы прежнего плоского формата сохранены в `legacy_flat_logs`.
"""
    atomic_write_text(directory / "README_FOR_CODEX.md", guide)


def _is_owned_problem_session(path: Path) -> bool:
    if not path.is_dir() or not re.fullmatch(r"session_[0-9]{8}_[0-9]{6}_[0-9]{6}_[0-9]+", path.name):
        return False
    manifest = read_json_file(path / "manifest.json")
    return (
        manifest.get("schema_version") == PROBLEM_MANIFEST_SCHEMA_VERSION
        and path.name == "session_" + str(manifest.get("session_id") or "")
        and manifest.get("artifact_type") == "video_translator_problem_session"
    )


def dated_diagnostic_directories(directory: Path) -> list[Path]:
    """Only real ISO-date subdirectories belong to the daily layout."""
    try:
        return sorted(
            path for path in directory.iterdir()
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", path.name)
            and path.is_dir() and not _linked(path)
        )
    except OSError:
        return []


def _linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def cleanup_old_problem_logs(directory: Path):
    """Only expired, completed groups. Never follow links or remove a folder with manual notes."""
    from .evidence import FILES
    result = {"bytes": 0, "failures": 0, "removed": 0, "sessions": 0}
    allowed = set(FILES) | {"report.md"}
    groups = {}
    try:
        cutoff = time.time() - PROBLEM_LOG_RETENTION_DAYS * 24 * 60 * 60
        for root in [directory, *dated_diagnostic_directories(directory)]:
            for path in root.glob("session_*"):
                if _linked(path) or not path.is_dir():
                    continue
                groups.setdefault(path.name, []).append(path)
        for paths in groups.values():
            try:
                members = [f for path in paths for f in path.iterdir()]
                if any(_linked(f) or not f.is_file() or f.name not in allowed for f in members):
                    continue
                if not all(_is_owned_problem_session(p) for p in paths):
                    continue
                size = sum(f.stat().st_size for f in members)
                result["bytes"] += size
                result["sessions"] += 1
                newest = max(paths, key=lambda path: path.parent.name)
                meta = read_json_file(newest / "manifest.json")
                if meta.get("status") != "closed" or not meta.get("updated_at"):
                    continue
                stamp = datetime.fromisoformat(meta["updated_at"])
                if stamp.tzinfo is None or stamp.timestamp() >= cutoff or result["removed"] >= PROBLEM_LOG_MAX_FILES:
                    continue
                if any(_linked(p.parent) or _linked(p) or not p.resolve().is_relative_to(directory.resolve())
                       or not _is_owned_problem_session(p) for p in paths):
                    continue
                for f in sorted(members, key=lambda x: x.name == "manifest.json"):
                    f.unlink()
                for path in paths:
                    path.rmdir()
                result["removed"] += 1
                result["bytes"] -= size
            except (OSError, ValueError, TypeError, OverflowError):
                result["failures"] += 1
    except OSError:
        result["failures"] += 1
    return result


def installed_package_versions() -> dict:
    versions = {}
    for package in ("openai-whisper", "torch", "edge-tts", "gTTS", "deep-translator", "moviepy", "numpy", "requests"):
        try:
            versions[package] = importlib_metadata.version(package)
        except importlib_metadata.PackageNotFoundError:
            versions[package] = "not-installed"
        except Exception as exc:
            versions[package] = f"unknown ({type(exc).__name__})"
    return versions
