"""Структурный контроль единого журнала изменений."""
import argparse
from datetime import datetime
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = r"\d{4}\.\d{2}\.\d{2}\.\d+"
SECTIONS = ("Причина изменения", "Что изменилось и что это даёт", "Подробности и проверки")
HEADER = re.compile(r"^## (.+)$", re.M)
VERSION_HEADER = re.compile(rf"^(?:\d{{4}}-\d{{2}}-\d{{2}}(?:T\d{{2}}:\d{{2}}:\d{{2}}[+-]\d{{2}}:\d{{2}})? — )?({VERSION})(?:\s|$)")
CONFIG = re.compile(rf'^APP_DIAGNOSTIC_VERSION\s*=\s*["\']({VERSION})["\']', re.M)
NEW_HEADER = re.compile(rf"^\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}:\d{{2}}:\d{{2}}[+-]\d{{2}}:\d{{2}} — ({VERSION}) · .+$")
CYRILLIC = re.compile(r"[А-Яа-яЁё]")
def version_of(config):
    match = CONFIG.search(config)
    return match.group(1) if match else None

def entries(history):
    matches = list(HEADER.finditer(history))
    return [(m.group(1), history[m.end():matches[i + 1].start() if i + 1 < len(matches) else len(history)]) for i, m in enumerate(matches)]

def verify(history, version, previous_version=None):
    errors = []
    versions = []
    for title, body in entries(history):
        match = VERSION_HEADER.match(title)
        if not match:
            continue
        number = match.group(1)
        versions.append(number)
        if not CYRILLIC.search(title):
            errors.append(f"{number}: заголовок должен быть на русском")
        for name in SECTIONS:
            pattern = rf"^### {re.escape(name)}\s*\n(.*?)(?=^### |\Z)"
            section = re.search(pattern, body, re.M | re.S)
            if not section or len(CYRILLIC.findall(section.group(1))) < 20:
                errors.append(f"{number}: пустой или недостаточный раздел «{name}»")
        if number == version and previous_version and previous_version != version:
            if not NEW_HEADER.fullmatch(title):
                errors.append(f"{number}: для новой версии требуется дата, время и смещение")
            else:
                try:
                    stamp = datetime.fromisoformat(title.split(" — ", 1)[0])
                    if stamp.strftime("%Y.%m.%d") != number.rsplit(".", 1)[0]:
                        errors.append(f"{number}: дата записи не соответствует номеру версии")
                except ValueError:
                    errors.append(f"{number}: недопустимые дата или время")
            if not re.search(r"^- \*\*Проверки:\*\*\s*\S", body, re.M):
                errors.append(f"{number}: отсутствует информация о проверках")
    if len(versions) != len(set(versions)):
        errors.append("Повторяющиеся номера версий")
    if not version or not versions or versions[0] != version:
        errors.append(f"Первая версия журнала должна совпадать с APP_DIAGNOSTIC_VERSION: {version}")
    if versions != sorted(versions, key=lambda x: tuple(map(int, x.split("."))), reverse=True):
        errors.append("Номера версий должны идти от новых к старым")
    return errors

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Базовый коммит для проверки новой версии")
    args = parser.parse_args()
    version = version_of((ROOT / "videotranslator/config.py").read_text(encoding="utf-8"))
    previous = None
    if args.base:
        proc = subprocess.run(["git", "show", f"{args.base}:videotranslator/config.py"], cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace")
        if proc.returncode:
            print("Не удалось прочитать базовую версию; проверка не выполнена.")
            return 1
        previous = version_of(proc.stdout)
        if not previous:
            print("В базовом коммите не найден номер версии.")
            return 1
    errors = verify((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), version, previous)
    extra = sorted(p.name for p in ROOT.iterdir() if p.is_file() and p.name.upper().startswith("CHANGELOG") and p.name != "CHANGELOG.md")
    if extra:
        errors.append("Запрещены дополнительные журналы: " + ", ".join(extra))
    if errors:
        print("\n".join(errors))
        return 1
    print(f"CHANGELOG: структура и версия {version} проверены.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
