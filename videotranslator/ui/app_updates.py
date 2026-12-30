"""Read the public Windows release metadata. Installation is always manual."""
from __future__ import annotations

from datetime import date
from http.client import HTTPException
import json
import logging
import os
import re
import threading
from urllib.request import Request, urlopen

from videotranslator.config import APP_DIAGNOSTIC_VERSION
from . import dialogs
from .notifications import show_topmost_notification

RELEASES = "https://github.com/zeter1/ZeTer-Video-Translator/releases"
LATEST = "https://api.github.com/repos/zeter1/ZeTer-Video-Translator/releases/latest"
EXE = "ZeTer-Video-Translator.exe"
_MAX_BYTES = 512 * 1024
_VERSION = r"([0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]{1,9})"
_FAILED = "Не удалось проверить версию на GitHub. Попробуйте позже."


def version_key(version):
    if not re.fullmatch(_VERSION, version):
        raise ValueError("Invalid version")
    year, month, day, revision = map(int, version.split("."))
    return date(year, month, day), revision


def release_version(data):
    if (not isinstance(data, dict) or data.get("draft") is not False
            or data.get("prerelease") is not False or not isinstance(data.get("assets"), list)):
        raise ValueError("No stable release")
    if not any(isinstance(asset, dict) and asset.get("name") == EXE
               and asset.get("state") == "uploaded" and type(asset.get("size")) is int
               and asset["size"] > 0 for asset in data["assets"]):
        raise ValueError("No Windows executable")

    # build-<sha> tags are not sortable. Older builds put the version in the first H2.
    match = re.match(r"ZeTer Video Translator v?" + _VERSION + r"(?=\s|$)", str(data.get("name")))
    if not match:
        match = re.fullmatch("v?" + _VERSION, str(data.get("tag_name")))
    if not match:
        heading = re.search(r"^##[ \t]+(.*)$", str(data.get("body")), re.MULTILINE)
        if heading:
            match = re.match("v?" + _VERSION + r"(?=\s|$)", heading[1])
    if not match:
        raise ValueError("Missing version")
    version_key(match[1])
    return match[1]


def latest_version():
    request = Request(LATEST, headers={"Accept": "application/vnd.github+json",
                                      "User-Agent": "ZeTer-Video-Translator"})
    with urlopen(request, timeout=8) as response:
        payload = response.read(_MAX_BYTES + 1)
    if len(payload) > _MAX_BYTES:
        raise ValueError("Oversized response")
    return release_version(json.loads(payload))


def open_releases(root):
    try:
        os.startfile(RELEASES)
    except OSError:
        dialogs.showerror("Не удалось открыть браузер", "Откройте страницу вручную\n" + RELEASES,
                          parent=root)


def instructions(version):
    return (
        f"Установлена версия {APP_DIAGNOSTIC_VERSION}.\n"
        f"На GitHub доступна {version}.\n\n"
        "1. Откройте GitHub Releases по кнопке ниже.\n"
        "2. Дождитесь окончания задач и полностью закройте программу.\n"
        "3. Сделайте резервную копию папки программы.\n"
        f"4. В последнем выпуске (Latest) откройте Assets и скачайте {EXE}.\n"
        "5. Замените старый EXE в папке программы скачанным файлом и запустите его.\n\n"
        "Остальные файлы и папки оставьте на месте. Повторно скачивать модели не нужно."
    )


def check_for_updates(app, *, manual=False):
    """Enter on the GUI thread. Route worker results through the existing Tk queue."""
    if app._closing or getattr(app, "_checking_release", False):
        return
    if not manual and (not app.var_auto_update_local_ai.get() or hasattr(app, "_release_status")):
        return
    app._checking_release = True
    app._release_status = "Проверяем версию на GitHub…"

    def finish(version):
        if app._closing:
            return
        app._checking_release = False
        if not version:
            app._release_status = _FAILED
        elif version_key(version) <= version_key(APP_DIAGNOSTIC_VERSION):
            app._release_status = "Новых версий нет."
        else:
            app._release_status = f"Доступна версия {version}. Инструкция в уведомлениях."
            view = getattr(app.root, "_vt_desktop", None)
            message = instructions(version)
            if view and any(n[5] == "update" and n[1] == message for n in view.notices):
                return
            show_topmost_notification(
                app.root, "Доступно обновление программы", message, kind="update",
                action=("Открыть GitHub Releases", lambda: open_releases(app.root)),
            )

    def run():
        try:
            version = latest_version()
        except (OSError, HTTPException, ValueError, RecursionError) as exc:
            logging.getLogger(__name__).debug("GitHub release check: %s", type(exc).__name__)
            version = None
        app._safe_after(0, finish, version)

    try:
        threading.Thread(target=run, daemon=True, name="github-release-check").start()
    except RuntimeError:
        finish(None)
