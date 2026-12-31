"""Low-overhead diagnostic evidence; no model imports or network requests."""
from __future__ import annotations

from datetime import datetime
from collections import Counter
import faulthandler
import hashlib
import json
import ntpath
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
FILES = ("manifest.json", "summary.json", "diagnostic_health.json", "system.json", "build_info.json",
         "files_summary.json", "incidents.jsonl", "quality.jsonl",
         "problems.jsonl", "lifecycle.json", "tasks_state.json", "fatal_python.log", "observer.jsonl", "events.jsonl")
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
                location["function"] in {"_problem", "_emit_problem"} and location["file"] in {
                    "videotranslator/ui/app.py", "videotranslator/pipeline/translator.py"}):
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


def windows_video_inventory():
    """Driver inventory for all Windows adapters. AdapterRAM is unreliable above 4 GiB."""
    if os.name != "nt":
        return {"status": "not_windows"}
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not executable.is_file():
        return {"status": "tool_unavailable"}
    command = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-CimInstance Win32_VideoController | "
               "Select-Object Name,DriverVersion,Status,VideoProcessor | ConvertTo-Json -Compress")
    try:
        proc = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-Command", command],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=8,
                              encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode:
            return {"status": "probe_failed", "returncode": proc.returncode}
        data = json.loads(proc.stdout.lstrip("\ufeff"))
        rows = data if isinstance(data, list) else [data]
        devices = [{"name": str(row.get("Name") or ""), "driver": str(row.get("DriverVersion") or ""),
                    "status": str(row.get("Status") or ""), "processor": str(row.get("VideoProcessor") or "")}
                   for row in rows[:16] if isinstance(row, dict)]
        return {"status": "ok" if devices else "no_devices", "devices": devices,
                "live_vram": None, "live_vram_status": "not_available_from_WMI"}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"status": "probe_failed_or_timed_out"}


def queue_evidence(state, active_id=None, dirty=False):
    """Bounded, content-free view; caller holds the queue lock."""
    tasks = state.get("tasks") or []
    totals = Counter()
    rows = []
    for task in tasks:
        status = str(task.get("status") or "unknown")
        totals[status] += 1
        batch = task.get("batch_state") or {}
        files = batch.get("files") or []
        runtime = task.get("runtime") or {}
        file_states = Counter(str(f.get("status") or "unknown") for f in files)
        settings = batch.get("settings") or {}
        item = {"task_id": str(task.get("id") or task.get("task_id") or batch.get("batch_id") or ""),
                "status": status, "file_states": dict(file_states), "file_count": len(files),
                "progress": runtime.get("progress"), "file_index": runtime.get("file_index"),
                "files_total": runtime.get("files_total"), "updated_at": task.get("updated_at"),
                "settings": {key: settings[key] for key in ("model", "voice", "target_language", "keep_original_audio")
                             if key in settings and isinstance(settings[key], (str, bool, int, float))},
                "files": [{"index": i + 1, "status": str(f.get("status") or "unknown"),
                           "external_job": str(f.get("external_job") or ""),
                           "has_output_path": bool(f.get("output_path")),
                           "has_completion_receipt": bool(f.get("completion_receipt") or f.get("output_receipt"))}
                          for i, f in enumerate(files[:100])],
                "files_omitted": max(0, len(files) - 100)}
        if len(rows) < 100:
            rows.append(item)
        elif item["task_id"] == active_id:
            rows[-1] = item
    return {"status": "captured", "task_count": len(tasks), "task_states": dict(totals),
            "active_task_id": active_id, "queue_dirty": bool(dirty),
            "tasks": rows, "tasks_omitted": max(0, len(tasks) - len(rows)),
            "note": "State is not proof of output existence or media integrity; no files are opened."}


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
        self.progress = getattr(logger, "progress_probe", None)
        self.last_progress = None
        self.interval = max(1, interval)
        self.hang_seconds = max(1, hang_seconds)
        self.clock = clock
        self.last_ui_tick = clock()
        self.started = self.last_ui_tick
        self.hang_reported = False
        self.closing = False
        self.stop_event = threading.Event()
        self.thread = None
        # Only immutable JSON crosses the UI/observer boundary. In particular,
        # never retain a bound App method or a Tk-owned object in this daemon.
        self._queue_snapshot_json = None
        self._queue_snapshot_status = "not_captured"
        self.inventory = None
        self.fatal_file = None
        self.fatal_day = None
        self.owns_faulthandler = False

    def _directory(self):
        day = datetime.now().date().isoformat()
        directory = self.root_dir / day / self.session
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _lifecycle(self, state):
        try:
            atomic_write_json(self._directory() / "lifecycle.json",
                              {"state": state, "pid": os.getpid(),
                               "timestamp": datetime.now().astimezone().isoformat(),
                               "session_id": self.session.removeprefix("session_")})
        except OSError:
            pass

    def _rotate_fatal(self):
        day = datetime.now().date().isoformat()
        if self.fatal_day == day:
            return
        if faulthandler.is_enabled() and not self.owns_faulthandler:
            return
        handle = None
        try:
            handle = (self._directory() / "fatal_python.log").open("ab", buffering=0)
            faulthandler.enable(file=handle, all_threads=True)
        except (OSError, RuntimeError, ValueError):
            if handle is not None:
                handle.close()
            return
        previous = self.fatal_file
        self.fatal_file, self.fatal_day = handle, day
        self.owns_faulthandler = True
        if previous is not None:
            previous.close()

    def _close_fatal(self):
        if self.owns_faulthandler:
            try:
                faulthandler.disable()
            finally:
                self.owns_faulthandler = False
                if self.fatal_file is not None:
                    self.fatal_file.close()
                    self.fatal_file = None

    def pulse(self):
        self.last_ui_tick = self.clock()

    def offer_queue_snapshot(self, snapshot):
        """Receive a plain-data snapshot from the GUI thread; no disk I/O here."""
        status = snapshot.get("status", "unknown")
        if status == "captured":
            value = dict(snapshot)
            value["timestamp"] = datetime.now().astimezone().isoformat()
            self._queue_snapshot_json = json.dumps(value, ensure_ascii=False, allow_nan=False)
        self._queue_snapshot_status = status

    def start(self):
        if self.thread is None:
            self._lifecycle("observer_running")
            self._rotate_fatal()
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
        extra["queue_snapshot_status"] = self._queue_snapshot_status
        if self.progress:
            current = self.progress.sample()
            prior = self.last_progress
            if current:
                extra["processing"] = current
                if (prior and current["run_id"] == prior["run_id"] and
                        current["operation_sequence"] == prior["operation_sequence"] and
                        "output_size" in current and "output_size" in prior):
                    current["output_growth_bytes"] = current["output_size"] - prior["output_size"]
            self.last_progress = current
        snapshot_json = self._queue_snapshot_json
        if snapshot_json is not None:
            try:
                snapshot = json.loads(snapshot_json)
                extra["queue_snapshot_timestamp"] = snapshot.get("timestamp")
                atomic_write_json(self._directory() / "tasks_state.json", snapshot)
            except Exception as exc:
                extra["queue_snapshot_status"] = type(exc).__name__
        if self.inventory is not None:
            extra["windows_video_inventory"] = self.inventory
        self._write({"timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                     "session_id": self.session.removeprefix("session_"), "event": event,
                     "ui_heartbeat_age_sec": round(age, 2), "closing": self.closing,
                     "resources": resource_snapshot(self.root_dir), "gpu": gpu_snapshot(), **extra})

    def _run(self):
        try:
            self.inventory = windows_video_inventory()
            while not self.stop_event.is_set():
                try:
                    if self.owns_faulthandler:
                        self._rotate_fatal()
                    self.sample()
                except Exception:
                    # Independent diagnostics must not terminate the application.
                    pass
                if self.stop_event.wait(self.interval):
                    break
        finally:
            self._lifecycle("observer_stopped")
            self._close_fatal()


PRIVATE_KEYS = {"source_preview", "preview", "source_text", "translated_text", "transcript",
                "response_preview", "raw_text", "translation", "input_text", "output_text",
                "transcription", "translation_text", "raw_response", "invalid_samples",
                "glossary", "pronunciation", "prompt", "text", "source", "translated"}


MEDIA = re.compile(r"(?i)\.(?:mp4|m4v|mov|mkv|avi|wmv|webm|flv|mpe?g|ts|mts|m2ts|3gp|vob|wav|mp3|m4a|srt|ass)(?!\w)")
LOCAL_PATH = re.compile(r"""(?i)(?:[a-z]:[\\/]|\\\\|//[^/\s]|(?<![\w.:/])/(?!/))[^"'\r\n<>|]*""")


class ExportAliases:
    """Ephemeral. Never resolve a path from evidence against the host filesystem."""
    def __init__(self):
        self.names = {}
        self.inputs = {}

    def register(self, details):
        path, video = details.get("input_path"), details.get("video_id")
        if isinstance(path, str) and path and re.fullmatch(r"VIDEO_\d{3,}", str(video)):
            self.inputs[ntpath.normcase(ntpath.normpath(path))] = video

    def alias(self, value):
        normalized = ntpath.normcase(ntpath.normpath(value.strip(" \"'")))
        if normalized in self.inputs:
            return self.inputs[normalized]
        if len(self.names) >= 10000 and normalized not in self.names:
            return "<path>"
        prefix = "FILE" if self.inputs or not MEDIA.search(value) else "VIDEO"
        return self.names.setdefault(normalized, f"{prefix}_{len(self.names)+1:03d}")

    def text(self, value):
        text = redact_diagnostic_text(value, max_len=30000)
        if not (LOCAL_PATH.search(text) or MEDIA.search(text)):
            return text
        if "\n" not in text and "\r" not in text and (
                ntpath.isabs(text) or MEDIA.search(text) and MEDIA.search(text).end() == len(text)):
            return self.alias(text)
        # A partial filename in an arbitrary error line is ambiguous. Retain safe neighbouring lines.
        return "\n".join("<path omitted>" if LOCAL_PATH.search(line) or MEDIA.search(line) else line
                         for line in text.splitlines())


def share_text(value, aliases=None):
    if aliases:
        return aliases.text(value)
    text = redact_diagnostic_text(value, max_len=30000)
    home = str(Path.home())
    if home and home not in ("/", "\\"):
        text = re.sub(re.escape(home), "<HOME>", text, flags=re.IGNORECASE)
        text = re.sub(re.escape(home.replace("\\", "/")), "<HOME>", text, flags=re.IGNORECASE)
    text = re.sub(r"(?i)([A-Z]:[\\/](?:Users|Documents and Settings)[\\/])[^\\/:\r\n\"']+", r"\1<USER>", text)
    return text


def share_value(value, aliases=None):
    aliases = aliases or ExportAliases()
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key.lower() in PRIVATE_KEYS or re.search(r"(?i)password|secret|token|api.?key|authorization|cookie", key):
                clean = "<omitted>"
            elif isinstance(item, str) and item and (key.lower() in ("path", "filename", "basename", "file_name")
                    or key.lower().endswith(("_path", "_dir", "_filename"))):
                clean = aliases.alias(item)
            else:
                clean = share_value(item, aliases)
            safe_key = aliases.text(key)
            if safe_key in result:
                safe_key = f"<redacted key {len(result)+1}>"
            result[safe_key] = clean
        return result
    if isinstance(value, list):
        return [share_value(item, aliases) for item in value]
    if isinstance(value, str):
        return share_text(value, aliases)
    return value


def process_presence(pid):
    """Read-only process existence probe. PID reuse is ambiguous, not proof of activity."""
    if type(pid) is not int or pid <= 0 or pid > 0xFFFFFFFF:
        return "unknown"
    if pid == os.getpid():
        return "present"
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
            if not handle:
                return "absent" if ctypes.get_last_error() == 87 else "unknown"
            try:
                status = kernel.WaitForSingleObject(handle, 0)
                return "absent" if status == 0 else ("present" if status == 258 else "unknown")
            finally:
                kernel.CloseHandle(handle)
        os.kill(pid, 0)
        return "present"
    except ProcessLookupError:
        return "absent"
    except (OSError, OverflowError, AttributeError):
        return "unknown"


def interruption_evidence(folder, session_id):
    """Inspect only app-owned marker and fatal stack size, never infer crash cause from absence."""
    if not folder:
        return {}
    folder = Path(folder)
    marker = folder / "lifecycle.json"
    try:
        if marker.is_symlink() or marker.stat().st_size > 64 * 1024:
            return {}
        value = json.loads(marker.read_text(encoding="utf-8"))
        if value.get("session_id") != session_id:
            return {}
        result = {"observer_state": value.get("state"), "marker_timestamp": value.get("timestamp"),
                  "pid": value.get("pid"), "process_presence": process_presence(value.get("pid")),
                  "interpretation": "Missing orderly close with absent process is interruption, not proof of crash or hard kill."}
        fatal = folder / "fatal_python.log"
        result["fatal_stack_present"] = fatal.is_file() and not fatal.is_symlink() and fatal.stat().st_size > 0
        return result
    except (OSError, ValueError, AttributeError):
        return {}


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
    Raw application logs, transcripts, videos, memory dumps and arbitrary files are never copied.
    Only the dedicated fatal Python stack log is exported after best-effort redaction.
    A snapshot can race an active writer: incomplete JSONL lines are explicitly counted.
    """
    root, destination = Path(root), Path(destination)
    session = "session_" + session_id
    if not SESSION.fullmatch(session):
        raise ValueError("Invalid diagnostic session identifier")
    if destination.exists():
        raise FileExistsError(destination)
    from .files import _linked
    folders = [p / session for p in sorted(root.iterdir())
               if DAY.fullmatch(p.name) and p.is_dir() and not _linked(p)]
    folders = [p for p in folders if p.is_dir() and not _linked(p)]
    if not folders:
        raise FileNotFoundError("No matching diagnostic session")
    manifest = {"session_id": session_id, "included": [], "omitted": [], "incomplete_jsonl_lines": 0,
                "privacy": "Best-effort redaction; inspect before sharing. No raw media or task archives."}
    remaining = MAX_EXPORT_BYTES
    aliases = ExportAliases()
    # Seed aliases from the first event of each file, before processing summaries or commands.
    budget = MAX_EXPORT_BYTES
    for folder in folders:
        path = folder / "events.jsonl"
        if not path.is_file() or path.is_symlink() or budget <= 0:
            continue
        try:
            with path.open("rb") as stream:
                while budget > 0:
                    line = stream.readline(min(MAX_LINE_BYTES + 1, budget))
                    if not line:
                        break
                    budget -= len(line)
                    if b'"video_id"' in line and b'"input_path"' in line:
                        try:
                            aliases.register(json.loads(line).get("details") or {})
                        except (ValueError, AttributeError, RecursionError, TypeError):
                            continue
        except OSError:
            continue  # The export pass below reports any unreadable artifact.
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
                        if name == "fatal_python.log":
                            if not raw:
                                continue
                            data = share_text(raw.decode("utf-8", errors="replace"), aliases).encode("utf-8")
                            if len(data) < len(raw):
                                manifest["omitted"].append({"file": label, "reason": "fatal_text_redacted_or_truncated"})
                        elif name.endswith(".jsonl"):
                            lines = []
                            for line in raw.splitlines():
                                try:
                                    if len(line) > MAX_LINE_BYTES:
                                        raise ValueError("oversized line")
                                    lines.append(json.dumps(share_value(json.loads(line), aliases), ensure_ascii=False))
                                except (ValueError, UnicodeError, RecursionError):
                                    manifest["incomplete_jsonl_lines"] += 1
                            data = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
                        else:
                            data = json.dumps(share_value(json.loads(raw), aliases), ensure_ascii=False, indent=2).encode("utf-8")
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
            included_names = {Path(item["file"]).name for item in manifest["included"]}
            required = {"manifest.json", "summary.json", "problems.jsonl", "events.jsonl", "build_info.json", "system.json"}
            optional = {"observer.jsonl", "lifecycle.json", "tasks_state.json", "fatal_python.log"}
            if included_names.intersection({"files_summary.json", "incidents.jsonl", "quality.jsonl"}):
                required.update({"files_summary.json", "incidents.jsonl", "quality.jsonl"})
            manifest["diagnostic_coverage"] = {
                "required_missing": sorted(required - included_names),
                "optional_missing": sorted(optional - included_names),
                "complete_required_artifact_types": required <= included_names,
                "has_data_loss": bool(manifest["omitted"] or manifest["incomplete_jsonl_lines"]),
                "scope": "Presence of types, not proof of complete events or successful media processing."}
            archive.writestr("export_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    except BaseException:
        if created:
            destination.unlink(missing_ok=True)
        raise
    return manifest
