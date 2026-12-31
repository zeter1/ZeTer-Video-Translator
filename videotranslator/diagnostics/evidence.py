"""Low-overhead diagnostic evidence; no model imports or network requests."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile

from videotranslator.core.diagnostics import redact_diagnostic_text
from videotranslator.core.io import atomic_write_json

REPOSITORY = "https://github.com/zeter1/ZeTer-Video-Translator"
SHA = re.compile(r"^[0-9a-f]{40}$")
SESSION = re.compile(r"^session_[0-9]{8}_[0-9]{6}_[0-9]{6}_[0-9]+$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FILES = ("manifest.json", "summary.json", "system.json", "build_info.json",
         "problems.jsonl", "observer.jsonl", "events.jsonl")
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_EXPORT_BYTES = 64 * 1024 * 1024
MAX_LINE_BYTES = 512 * 1024


def source_location(filename, function, line):
    normalized = str(filename).replace("\\", "/")
    marker = "/videotranslator/"
    if marker in normalized:
        path = "videotranslator/" + normalized.rsplit(marker, 1)[1]
    elif normalized.startswith("videotranslator/"):
        path = normalized
    elif normalized.rsplit("/", 1)[-1] == "video_translator.py":
        path = "video_translator.py"
    else:
        return None
    if ".." in path.split("/"):
        return None
    return {"file": path, "function": str(function), "line": int(line)}


def caller_location():
    frame = sys._getframe(1)
    try:
        for _ in range(24):
            if frame is None:
                break
            location = source_location(frame.f_code.co_filename, frame.f_code.co_name, frame.f_lineno)
            if location and not location["file"].startswith("videotranslator/diagnostics/") and not (
                location["file"] == "videotranslator/ui/app.py" and location["function"] == "_problem"
            ):
                return location
            frame = frame.f_back
        return {}
    finally:
        del frame


def exception_locations(exc):
    frames = []
    seen = set()
    while exc is not None and id(exc) not in seen and len(seen) < 12:
        seen.add(id(exc))
        tb = exc.__traceback__
        while tb is not None:
            location = source_location(tb.tb_frame.f_code.co_filename, tb.tb_frame.f_code.co_name, tb.tb_lineno)
            if location:
                frames.append(location)
            tb = tb.tb_next
        exc = exc.__cause__ or exc.__context__
    return frames[-24:]


def build_identity(program_dir, bundled_dir, version):
    info = {"version": version, "repository": REPOSITORY, "frozen": bool(getattr(sys, "frozen", False)),
            "git_sha": None, "source": "unavailable", "dirty": None}
    if info["frozen"]:
        try:
            value = json.loads((Path(bundled_dir) / "zeter_build_info.json").read_text(encoding="utf-8"))
            if SHA.fullmatch(str(value.get("git_sha") or "")):
                info.update(git_sha=value["git_sha"], source="embedded_build_manifest",
                            dirty=value.get("dirty"), built_at=value.get("built_at"))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    else:
        try:
            git = Path(program_dir) / ".git"
            if git.is_file():
                pointer = git.read_text(encoding="utf-8").strip()
                if pointer.startswith("gitdir: "):
                    git = (git.parent / pointer[8:]).resolve()
            head = (git / "HEAD").read_text(encoding="utf-8").strip()
            if head.startswith("ref: "):
                ref = head[5:]
                if not ref.startswith("refs/") or ".." in ref.split("/"):
                    return info
                try:
                    head = (git / ref).read_text(encoding="utf-8").strip()
                except OSError:
                    lines = (git / "packed-refs").read_text(encoding="utf-8").splitlines()
                    head = next((line.split(" ", 1)[0] for line in lines if line.endswith(" " + ref)), "")
            if SHA.fullmatch(head):
                info.update(git_sha=head, source="checkout_head_dirty_unknown")
        except (OSError, ValueError):
            pass
    return info


def resource_snapshot(directory):
    data = {"process_cpu_seconds": round(time.process_time(), 3),
            "threads": threading.active_count(), "logical_cpus": os.cpu_count(),
            "ram_total_bytes": None, "ram_available_bytes": None,
            "process_rss_bytes": None, "disk_free_bytes": None,
            "gpu_status": "not_sampled", "missing": []}
    try:
        data["disk_free_bytes"] = shutil.disk_usage(directory).free
    except OSError:
        data["missing"].append("disk")
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Memory(ctypes.Structure):
                _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
                    (name, ctypes.c_ulonglong) for name in
                    ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]
            memory = Memory()
            memory.length = ctypes.sizeof(memory)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
                data.update(ram_total_bytes=memory.total, ram_available_bytes=memory.available)

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in
                    ("peak", "working", "quota_peak_paged", "quota_paged",
                     "quota_peak_nonpaged", "quota_nonpaged", "pagefile", "peak_pagefile")]
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            kernel = ctypes.windll.kernel32
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.windll.psapi
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                data["process_rss_bytes"] = counters.working
        elif hasattr(os, "sysconf"):
            data["ram_total_bytes"] = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
            try:
                for line in Path("/proc/meminfo").read_text().splitlines():
                    if line.startswith("MemAvailable:"):
                        data["ram_available_bytes"] = int(line.split()[1]) * 1024
                        break
                for line in Path("/proc/self/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        data["process_rss_bytes"] = int(line.split()[1]) * 1024
                        break
            except OSError:
                pass
    except (OSError, ValueError, AttributeError, ImportError):
        pass
    for key in ("ram_total_bytes", "ram_available_bytes", "process_rss_bytes"):
        if data[key] is None:
            data["missing"].append(key)
    return data


def gpu_snapshot():
    """Optional bounded NVIDIA probe; never imports or initializes CUDA."""
    executable = shutil.which("nvidia-smi")
    if not executable:
        return {"status": "tool_unavailable"}
    try:
        completed = subprocess.run(
            [executable, "--query-gpu=name,driver_version,memory.total,memory.used,memory.free,utilization.gpu",
             "--format=csv,noheader,nounits"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if completed.returncode:
            return {"status": "probe_failed", "returncode": completed.returncode}
        import csv
        devices = []
        for row in list(csv.reader(completed.stdout.splitlines()))[:8]:
            if len(row) != 6:
                continue
            def number(value):
                try:
                    return int(value.strip())
                except ValueError:
                    return None
            devices.append({"name": row[0].strip(), "driver": row[1].strip(),
                            "vram_total_mib": number(row[2]), "vram_used_mib": number(row[3]),
                            "vram_free_mib": number(row[4]), "utilization_pct": number(row[5])})
        return {"status": "ok" if devices else "no_valid_devices", "devices": devices}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"status": "probe_failed_or_timed_out"}


def system_snapshot(directory):
    return {"platform": platform.platform(), "architecture": platform.machine(),
            "processor": platform.processor(), "python": platform.python_version(),
            "resources": resource_snapshot(directory),
            "gpu_note": "GPU is not initialized by diagnostics; use ASR/TTS device events."}


def thread_stacks():
    result = []
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    for ident, frame in list(sys._current_frames().items())[:48]:
        frames = []
        while frame is not None and len(frames) < 32:
            loc = source_location(frame.f_code.co_filename, frame.f_code.co_name, frame.f_lineno)
            if loc:
                frames.append(loc)
            else:
                frames.append({"file": str(frame.f_code.co_filename).replace("\\", "/").rsplit("/", 1)[-1],
                               "function": frame.f_code.co_name, "line": frame.f_lineno})
            frame = frame.f_back
        result.append({"thread_id": ident, "name": names.get(ident, "unknown"), "frames": frames})
    return result


class DiagnosticObserver:
    """Independent daemon: no Tk calls or ProblemLogger locks from observer thread."""

    def __init__(self, logger, *, interval=15, hang_seconds=30, clock=time.monotonic):
        self.root_dir = Path(logger.root_dir)
        self.session = "session_" + logger.session_id
        self.interval = max(1, interval)
        self.hang_seconds = max(1, hang_seconds)
        self.clock = clock
        self.last_ui_tick = clock()
        self.started = self.last_ui_tick
        self.hang_reported = False
        self.closing = False
        self.stop_event = threading.Event()
        self.thread = None

    def pulse(self):
        self.last_ui_tick = self.clock()

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name="diagnostic-observer", daemon=True)
            self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _write(self, record):
        day = datetime.now().date().isoformat()
        directory = self.root_dir / day / self.session
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "observer.jsonl"
        # Bound independent evidence even if the primary logger is locked.
        if path.exists() and path.stat().st_size >= 8 * 1024 * 1024:
            return
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
            file.flush()
            if record["event"] == "ui_unresponsive":
                os.fsync(file.fileno())

    def sample(self):
        age = max(0, self.clock() - self.last_ui_tick)
        event = "resource_sample"
        extra = {}
        if age >= self.hang_seconds and not self.hang_reported:
            event = "ui_unresponsive"
            extra["stacks"] = thread_stacks()
            extra["interpretation"] = "No GUI heartbeat; blocking is observed, deadlock/root cause not proved."
            self.hang_reported = True
        elif age < self.hang_seconds and self.hang_reported:
            event = "ui_responsive_again"
            self.hang_reported = False
        self._write({"timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                     "session_id": self.session.removeprefix("session_"), "event": event,
                     "ui_heartbeat_age_sec": round(age, 2), "closing": self.closing,
                     "resources": resource_snapshot(self.root_dir), "gpu": gpu_snapshot(), **extra})

    def _run(self):
        while not self.stop_event.wait(self.interval):
            try:
                self.sample()
            except Exception:
                # The observer cannot be allowed to break the application.
                continue


PRIVATE_KEYS = {"source_preview", "preview", "source_text", "translated_text", "transcript",
                "transcription", "translation_text", "raw_response", "invalid_samples",
                "glossary", "pronunciation", "prompt", "text", "source", "translated"}


def share_text(value):
    text = redact_diagnostic_text(value, max_len=30000)
    home = str(Path.home())
    if home and home not in ("/", "\\"):
        text = re.sub(re.escape(home), "<HOME>", text, flags=re.IGNORECASE)
        text = re.sub(re.escape(home.replace("\\", "/")), "<HOME>", text, flags=re.IGNORECASE)
    text = re.sub(r"(?i)([A-Z]:[\\/](?:Users|Documents and Settings)[\\/])[^\\/:\r\n\"']+", r"\1<USER>", text)
    return text


def share_value(value):
    if isinstance(value, dict):
        return {key: ("<omitted>" if key.lower() in PRIVATE_KEYS or
                      re.search(r"(?i)password|secret|token|api.?key|authorization|cookie", key)
                      else share_value(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [share_value(item) for item in value]
    if isinstance(value, str):
        return share_text(value)
    return value


def previous_diagnostic_session(root, current_id):
    """Newest other app-owned session, even if it ended normally."""
    root = Path(root)
    candidates = []
    for day in root.iterdir():
        if not DAY.fullmatch(day.name) or day.is_symlink() or not day.is_dir():
            continue
        for folder in day.iterdir():
            if not SESSION.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            session_id = folder.name.removeprefix("session_")
            if session_id == current_id:
                continue
            try:
                marker = folder / "manifest.json"
                if marker.is_symlink() or marker.stat().st_size > 1024 * 1024:
                    continue
                value = json.loads(marker.read_text(encoding="utf-8"))
                if value.get("artifact_type") == "video_translator_problem_session" and value.get("session_id") == session_id:
                    candidates.append((marker.stat().st_mtime, session_id))
            except (OSError, ValueError, AttributeError):
                continue
    return max(candidates)[1] if candidates else None


def export_diagnostics(root, session_id, destination):
    """Export bounded, sanitized JSON evidence for one session across calendar days.
    Raw logs, transcripts, videos, crash dumps and arbitrary files are never copied.
    A snapshot can race an active writer: incomplete JSONL lines are explicitly counted.
    """
    root, destination = Path(root), Path(destination)
    session = "session_" + session_id
    if not SESSION.fullmatch(session):
        raise ValueError("Invalid diagnostic session identifier")
    if destination.exists():
        raise FileExistsError(destination)
    folders = [p / session for p in sorted(root.iterdir())
               if DAY.fullmatch(p.name) and p.is_dir() and not p.is_symlink()]
    folders = [p for p in folders if p.is_dir() and not p.is_symlink()]
    if not folders:
        raise FileNotFoundError("No matching diagnostic session")
    manifest = {"session_id": session_id, "included": [], "omitted": [], "incomplete_jsonl_lines": 0,
                "privacy": "Best-effort redaction; inspect before sharing. No raw media or task archives."}
    remaining = MAX_EXPORT_BYTES
    created = False
    try:
        with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            created = True
            for folder in folders:
                for name in FILES:
                    path = folder / name
                    label = folder.parent.name + "/" + name
                    if not path.is_file() or path.is_symlink():
                        continue
                    size = path.stat().st_size
                    limit = min(remaining, MAX_FILE_BYTES)
                    if limit <= 0 or (size > limit and not name.endswith(".jsonl")):
                        manifest["omitted"].append({"file": label, "reason": "size_budget"})
                        continue
                    try:
                        with path.open("rb") as file:
                            if name.endswith(".jsonl") and size > limit:
                                file.seek(max(0, size - limit))
                                file.readline(MAX_LINE_BYTES + 1)
                                manifest["omitted"].append({"file": label, "reason": "earlier_jsonl_bytes_omitted",
                                                            "original_size": size})
                            raw = file.read(limit + 1)
                        if len(raw) > limit:
                            manifest["omitted"].append({"file": label, "reason": "size_budget"})
                            continue
                        if name.endswith(".jsonl"):
                            lines = []
                            for line in raw.splitlines():
                                try:
                                    if len(line) > MAX_LINE_BYTES:
                                        raise ValueError("oversized line")
                                    lines.append(json.dumps(share_value(json.loads(line)), ensure_ascii=False))
                                except (ValueError, UnicodeError, RecursionError):
                                    manifest["incomplete_jsonl_lines"] += 1
                            data = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
                        else:
                            data = json.dumps(share_value(json.loads(raw)), ensure_ascii=False, indent=2).encode("utf-8")
                        if len(data) > limit:
                            manifest["omitted"].append({"file": label, "reason": "sanitized_size_budget"})
                            continue
                        archive.writestr(label, data)
                        remaining -= len(data)
                        manifest["included"].append({"file": label, "bytes": len(data),
                                                     "sha256": hashlib.sha256(data).hexdigest()})
                    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
                        manifest["omitted"].append({"file": label, "reason": type(exc).__name__})
            archive.writestr("00_READ_FIRST.md",
                             "# ZeTer Video Translator — диагностика\n\n"
                             "Начните с export_manifest.json, затем summary.json и problems.jsonl. "
                             "Сопоставляйте events.jsonl по sequence, observer.jsonl по timestamp. "
                             "build_info.json связывает ошибку с Git SHA, если он известен. "
                             "Проверяйте доказательства, а не только вероятные причины. "
                             "Часть данных может отсутствовать или быть скрыта. "
                             "Не публикуйте архив без проверки: сообщения могут содержать личные сведения.\n")
            archive.writestr("export_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    except BaseException:
        if created:
            destination.unlink(missing_ok=True)
        raise
    return manifest
