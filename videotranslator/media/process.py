"""Owner module for: find_ffmpeg, find_ffprobe, format_subprocess_command, log_subprocess_result, run_subprocess."""

from __future__ import annotations

from pathlib import Path
from functools import lru_cache
import re
import os
import shutil
import subprocess
import threading
import time
from videotranslator.core.paths import get_bundled_resource_dir, get_program_dir
from videotranslator.core.cancel import CancelledError
from videotranslator.core.diagnostics import redact_diagnostic_text
from videotranslator.core.process_flags import no_console_creationflags
from videotranslator.core.timefmt import fmt_time


def find_ffmpeg() -> str:
    # Prefer the exact binary bundled with the artifact, then an external
    # portable pair next to the launcher.  PyInstaller 6 ONEDIR may place
    # bundled data under _internal and ONEFILE extracts it under _MEIPASS, so
    # bundled resources are resolved from __file__, not sys.executable.
    resource_dirs = [get_bundled_resource_dir(), get_program_dir()]
    seen = set()
    for directory in resource_dirs:
        key = os.path.normcase(os.path.abspath(str(directory)))
        if key in seen:
            continue
        seen.add(key)
        for name in ("ffmpeg.exe", "ffmpeg"):
            path = Path(directory) / name
            if path.is_file():
                return str(path)

    for candidate in ("ffmpeg", "ffmpeg.exe"):
        path = shutil.which(candidate)
        if path:
            return path

    raise RuntimeError(
        "ffmpeg не найден!\n"
        "Положите ffmpeg.exe рядом с программой или добавьте ffmpeg в PATH."
    )


def find_ffprobe(ffmpeg_path: str) -> str:
    """Ищет ffprobe рядом с ffmpeg или в PATH."""
    ffmpeg_dir = os.path.dirname(ffmpeg_path)
    for name in ("ffprobe.exe", "ffprobe"):
        local = os.path.join(ffmpeg_dir, name) if ffmpeg_dir else name
        if os.path.exists(local):
            return local

    path = shutil.which("ffprobe") or shutil.which("ffprobe.exe")
    if path:
        return path

    raise RuntimeError(
        "ffprobe не найден!\n"
        "Положите ffprobe.exe рядом с ffmpeg.exe или добавьте ffprobe в PATH."
    )


@lru_cache(maxsize=16)
def _filter_script_option(ffmpeg: str) -> str:
    """Use the actual binary's help, not an assumed version or build vendor."""
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-h", "full"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", timeout=15,
        creationflags=no_console_creationflags(),
    )
    if result.returncode:
        raise RuntimeError(f"FFmpeg help failed: exit {result.returncode}")
    help_text = result.stdout or ""
    # New FFmpeg removes the old option. Transitional versions document
    # the slash syntax beside the deprecated legacy option.
    if "-/filter_complex" in help_text:
        return "-/filter_complex"
    if re.search(r"(?m)^\s*-filter_complex_script(?:\s|$)", help_text):
        return "-filter_complex_script"
    return "-/filter_complex"


def filter_script_args(ffmpeg: str, script) -> list[str]:
    """Keep long filter graphs in files (Windows command-line length limit)."""
    try:
        option = _filter_script_option(os.fspath(ffmpeg))
    except (OSError, subprocess.SubprocessError, RuntimeError):
        # A failed help probe must not become a permanent cache entry.
        # Let the real invocation report its own FFmpeg error.
        option = "-/filter_complex"
    return [option, os.fspath(script)]


def format_subprocess_command(cmd: list, max_len: int = 4000) -> str:
    try:
        rendered = subprocess.list2cmdline([str(part) for part in (cmd or [])])
    except Exception:
        rendered = " ".join(str(part) for part in (cmd or []))
    return redact_diagnostic_text(rendered, max_len=max_len)


def log_subprocess_result(result: subprocess.CompletedProcess, cmd: list, log=None):
    if not log or result.returncode == 0:
        return
    log(f"      ⚠️ Внешний процесс завершился с кодом {result.returncode}")
    log(f"      ⚠️ Команда внешнего процесса: {format_subprocess_command(cmd)}")
    stderr = redact_diagnostic_text((result.stderr or "")[-4000:], max_len=4000).strip()
    stdout = redact_diagnostic_text((result.stdout or "")[-2000:], max_len=2000).strip()
    if stderr:
        log(f"      stderr (хвост): {stderr}")
    elif stdout:
        log(f"      stdout (хвост): {stdout}")


def read_encode_progress(path):
    """Read the latest complete FFmpeg -progress record, not a partial write."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 32768))
            data = f.read()
        if not data.endswith(b"\n"):
            data = data.rsplit(b"\n", 1)[0] + b"\n" if b"\n" in data else b""
        record, latest = {}, {}
        for line in data.decode("ascii", errors="ignore").splitlines():
            key, sep, value = line.partition("=")
            if not sep:
                continue
            record[key] = value.strip()
            if key == "progress":
                if value.strip() in ("continue", "end") and "out_time_us" in record:
                    latest = record
                record = {}
        return latest
    except OSError:
        return {}


def _bounded_capture(cmd, timeout, cancel_event, limit, consume_stdout=None):
    """Bound combined pipe bytes while the child is alive, not after communicate."""
    if type(limit) is not int or limit <= 0:
        raise ValueError("invalid capture limit")
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    started = time.monotonic()
    process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, creationflags=no_console_creationflags())
    buffers = [bytearray(), bytearray()]
    lock = threading.Lock()
    overflow = threading.Event()
    failures = []

    def read_pipe(pipe, target):
        try:
            while not overflow.is_set():
                chunk = pipe.read1(65536)
                if not chunk:
                    return
                if target is buffers[0] and consume_stdout is not None:
                    consume_stdout(chunk)
                    continue
                with lock:
                    if len(buffers[0]) + len(buffers[1]) + len(chunk) > limit:
                        overflow.set()
                        return
                    target.extend(chunk)
        except Exception as exc:
            # Relay reader/stream validator failures to the owning thread.
            failures.append(exc)

    readers = [threading.Thread(target=read_pipe, args=(pipe, target), daemon=True)
               for pipe, target in zip((process.stdout, process.stderr), buffers)]
    try:
        for reader in readers:
            reader.start()
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            if overflow.is_set():
                raise ValueError("subprocess capture limit exceeded")
            if failures:
                raise failures[0]
            if process.poll() is not None and not any(r.is_alive() for r in readers):
                break
            if timeout is not None and time.monotonic() - started >= timeout:
                raise subprocess.TimeoutExpired(cmd, timeout)
            time.sleep(.025)
        # Recheck flags after EOF to avoid a fast-exiting overflowing child.
        if overflow.is_set():
            raise ValueError("subprocess capture limit exceeded")
        if failures:
            raise failures[0]
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()
        return subprocess.CompletedProcess(cmd, process.returncode,
                    buffers[0].decode("utf-8", "replace"), buffers[1].decode("utf-8", "replace"))
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        for reader in readers:
            if reader.ident is not None:
                reader.join()
        process.stdout.close()
        process.stderr.close()


def run_subprocess(cmd: list, timeout: int, log=None, cancel_event=None,
                   heartbeat_cb=None, *, max_capture_bytes=None, consume_stdout=None) -> subprocess.CompletedProcess:
    # Only explicit probe callers opt in; leave the legacy FFmpeg progress
    # and watchdog path unchanged.
    if consume_stdout is not None and max_capture_bytes is None:
        raise ValueError("streaming needs a bounded stderr")
    if max_capture_bytes is not None:
        if heartbeat_cb is not None or "-progress" in cmd:
            raise ValueError("bounded capture cannot consume encode progress")
        result = _bounded_capture(cmd, timeout, cancel_event, max_capture_bytes, consume_stdout)
        log_subprocess_result(result, cmd, log=log)
        return result
    try:
        progress_path = cmd[cmd.index("-progress") + 1] if "-progress" in cmd else None
        if cancel_event is None and progress_path is None:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                creationflags=no_console_creationflags(),
            )
            log_subprocess_result(result, cmd, log=log)
            return result

        started_at = time.monotonic()
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            creationflags=no_console_creationflags(),
        )
        last_heartbeat_at = started_at
        last_report_at = started_at - 2
        last_advance = started_at
        high_water = (0, 0, 0)
        output_high_water = 0
        finished_encoding = False
        duration = None

        def encode_timeout(reason, seconds, stdout, stderr):
            if heartbeat_cb and progress_path is not None:
                now = time.monotonic()
                try:
                    heartbeat_cb("video_encode_timeout", level="warning", failure_kind=reason,
                                 timeout_sec=seconds, elapsed_sec=round(now-started_at, 2),
                                 stalled_sec=round(now-last_advance, 2), near_end=finished_encoding,
                                 frame=high_water[0], encoded_seconds=high_water[1]/1_000_000,
                                 output_size=output_high_water,
                                 stderr_tail=redact_diagnostic_text((stderr or "")[-1500:], max_len=1500))
                except Exception:
                    # Always propagate the actual timeout even if diagnostics are unavailable.
                    pass
            raise subprocess.TimeoutExpired(cmd, seconds, output=stdout, stderr=stderr)

        if progress_path is not None:
            try:
                duration = float(cmd[cmd.index("-t") + 1])
            except (ValueError, IndexError):
                pass

        while True:
            if cancel_event is not None and cancel_event.is_set():
                process.kill()
                stdout, stderr = process.communicate()
                raise CancelledError()

            if timeout is not None:
                remaining = timeout - (time.monotonic() - started_at)
                if remaining <= 0:
                    process.kill()
                    stdout, stderr = process.communicate()
                    encode_timeout("deadline", timeout, stdout, stderr)
                wait_time = min(0.25, remaining)
            else:
                wait_time = 0.25

            now = time.monotonic()
            if progress_path is not None:
                record = read_encode_progress(progress_path)
                def number(key):
                    try:
                        return max(0, int(record.get(key, 0)))
                    except (TypeError, ValueError):
                        return 0
                state = (number("frame"), number("out_time_us"), number("total_size"))
                try:
                    output_size = os.path.getsize(cmd[-1])
                except OSError:
                    output_size = 0
                if any(a > b for a, b in zip(state, high_water)) or output_size > output_high_water:
                    last_advance = now
                    high_water = tuple(max(a, b) for a, b in zip(state, high_water))
                    output_high_water = max(output_high_water, output_size)
                seconds = high_water[1] / 1_000_000
                # MP4 faststart can legitimately spend a long time rewriting metadata.
                if record.get("progress") == "end" or (
                    duration and duration > 0 and seconds >= max(duration - 2, duration * 0.98)
                ):
                    finished_encoding = True
                if record and heartbeat_cb and now - last_report_at >= 2:
                    try:
                        heartbeat_cb("video_encode_progress", message="FFmpeg: прогресс кодирования.",
                                     encoded_seconds=seconds, frame=high_water[0],
                                     output_size=output_high_water, speed=record.get("speed", ""))
                    except Exception:
                        pass
                    last_report_at = now
                # Conservative no-progress watchdog; never confuse faststart with a hang.
                if not finished_encoding and now - last_advance >= 600:
                    process.kill()
                    stdout, stderr = process.communicate()
                    if log:
                        log("      ⚠️ FFmpeg: 10 минут без продвижения кадров или размера файла.")
                    encode_timeout("no_progress", 600, stdout, stderr)
            if (log or heartbeat_cb) and now - last_heartbeat_at >= 60:
                executable = os.path.basename(str(cmd[0])) if cmd else "процесс"
                elapsed = int(now - started_at)
                timeout_text = f", лимит {timeout}с" if timeout is not None else ""
                if log:
                    log(f"      ⏳ {executable} продолжает работать: прошло {fmt_time(elapsed)}{timeout_text}")
                if heartbeat_cb:
                    heartbeat_cb(
                        "activity_heartbeat",
                        message="Внешний процесс продолжает выполняться.",
                        operation=executable,
                        elapsed_sec=elapsed,
                        timeout_sec=timeout,
                    )
                last_heartbeat_at = now

            try:
                stdout, stderr = process.communicate(timeout=wait_time)
                if progress_path is not None and heartbeat_cb:
                    record = read_encode_progress(progress_path)
                    if record:
                        try:
                            heartbeat_cb("video_encode_progress", message="FFmpeg: итог кодирования.",
                                         encoded_seconds=max(high_water[1], int(record.get("out_time_us", 0))) / 1_000_000,
                                         frame=max(high_water[0], int(record.get("frame", 0))),
                                         output_size=max(output_high_water, os.path.getsize(cmd[-1])),
                                         speed=record.get("speed", ""))
                        except Exception:
                            pass
                result = subprocess.CompletedProcess(cmd, process.returncode, stdout, stderr)
                log_subprocess_result(result, cmd, log=log)
                return result
            except subprocess.TimeoutExpired:
                continue
    except subprocess.TimeoutExpired as exc:
        if log:
            log(f"      ⚠️ ffmpeg timeout: {exc.timeout}с")
            log(f"      ⚠️ Команда внешнего процесса: {format_subprocess_command(cmd)}")
            stderr = redact_diagnostic_text((getattr(exc, "stderr", "") or "")[-4000:], max_len=4000).strip()
            if stderr:
                log(f"      stderr до timeout (хвост): {stderr}")
        raise exc
