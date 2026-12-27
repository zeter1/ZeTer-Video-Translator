"""Posters from the selected local inputs and byte ranges for the embedded player."""
from __future__ import annotations

import base64
import collections
import json
import math
from array import array
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import threading

from videotranslator.core.process_flags import no_console_creationflags
from videotranslator.media.process import find_ffmpeg, find_ffprobe
from .host import ORIGIN

TYPES = {".mp4":"video/mp4", ".mov":"video/quicktime", ".mkv":"video/x-matroska",
         ".webm":"video/webm", ".avi":"video/x-msvideo", ".flv":"video/x-flv", ".ts":"video/mp2t"}
FORMATS = "mov,matroska,webm,avi,flv,mpegts,mpeg,asf,ogg,mpegvideo,m4v,h264,hevc"


def video_range(value, size):
    if not value:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", value.strip())
    if not match or not any(match.groups()):
        return None
    start, end = match.groups()
    if not start:
        return (max(0, size - int(end)), size - 1) if int(end) else None
    a, b = int(start), min(size - 1, int(end)) if end else size - 1
    return (a, b) if a <= b else None


def inspect_clip(path, stop, at=None, *, waveform=False):
    """Bounded single-item probes. Never decode remote references or write next to the file."""
    result = {}
    def run(argv):
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=no_console_creationflags()) as proc:
            try:
                for _ in range(32):
                    if stop.is_set():
                        return b""
                    try:
                        data, _ = proc.communicate(timeout=0.25)
                        return data if not proc.returncode else b""
                    except subprocess.TimeoutExpired:
                        continue
                return b""
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
    try:
        if stop.is_set() or not os.path.isfile(path):
            return {"error":True}
        result["size"] = os.stat(path).st_size
        exe = find_ffmpeg()
        flags = ["-v","error","-protocol_whitelist","file","-format_whitelist",FORMATS]
        if at is None:
            data = run([find_ffprobe(exe), *flags, "-select_streams", "V:0", "-show_entries",
                        "stream=width,height:format=duration","-of","json","-i",path])
            meta = json.loads(data or b"{}")
            streams = meta.get("streams") or [{}]
            if streams[0].get("width"):
                result["res"] = f"{streams[0]['width']} × {streams[0]['height']}"
            duration = float(meta.get("format", {}).get("duration") or 0)
            if math.isfinite(duration) and duration > 0:
                result["dur"] = duration
            at = min(3, result.get("dur", 0) * .1)
        if not stop.is_set():
            jpg = run([exe, "-nostdin", *flags, "-threads", "1", "-ss", str(at), "-i", path, "-map", "0:V:0",
                       "-frames:v", "1","-vf","scale=640:360:force_original_aspect_ratio=decrease",
                       "-threads","1","-q:v","4","-f","image2pipe","-c:v","mjpeg","pipe:1"])
            if jpg.startswith(b"\xff\xd8") and jpg.endswith(b"\xff\xd9"):
                result["poster"] = "data:image/jpeg;base64," + base64.b64encode(jpg).decode("ascii")
            else:
                result["error"] = True
        # A bounded, low-rate envelope for the open player only. Long videos keep the seek bar.
        if waveform and not stop.is_set() and 0 < result.get("dur", 0) <= 180:
            pcm = run([exe, "-nostdin", *flags, "-threads", "1", "-i", path, "-map", "0:a:0",
                       "-t", "180", "-ac", "1", "-ar", "2000", "-f", "s16le", "pipe:1"])
            if pcm and len(pcm) % 2 == 0:
                samples = array("h", pcm)
                span = max(1, round(result["dur"] * 2000 / 108))
                peaks = [max(map(abs, samples[i*span:(i+1)*span]), default=0) for i in range(108)]
                scale = max(1, max(peaks))
                result["levels"] = [round(100 * math.sqrt(p / scale)) for p in peaks]
    except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
        result["error"] = True
    return result


class Media:
    def __init__(self):
        self.by_id = {}
        self.by_path = {}
        self.stop = threading.Event()
        self.requests = queue.SimpleQueue()
        self.replies = queue.SimpleQueue()
        self.busy = set()
        self.cache = collections.OrderedDict()
        self.thread = None
        self.players = set()
        self._audio_lock = threading.RLock()
        self._audio_task = None
        self._audio_directory = None
        self._audio_handles = {}

    def begin_audio_task(self, task_id, directory):
        root = Path(directory).resolve(strict=True)
        if not task_id or not root.is_dir():
            raise ValueError("invalid audio preview task")
        with self._audio_lock:
            if self.stop.is_set():
                raise ValueError("media is closed")
            self._revoke_audio()
            self._audio_task, self._audio_directory = task_id, root

    def _revoke_audio(self):
        for key in self._audio_handles:
            self.by_id.pop(key, None)
        self._audio_handles.clear()
        self._audio_task = self._audio_directory = None

    @staticmethod
    def _audio_identity(path):
        stat = path.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    @staticmethod
    def _opened_audio_identity(stream):
        """Check the actual Windows handle, not a path that can change after stat."""
        import ctypes
        from ctypes import wintypes
        import msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.DuplicateHandle.argtypes = (
            wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
            ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL,
            wintypes.DWORD)
        kernel.DuplicateHandle.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        process = kernel.GetCurrentProcess()
        handle = stream.SafeFileHandle.DangerousGetHandle().ToInt64()
        duplicate = wintypes.HANDLE()
        if not kernel.DuplicateHandle(process, handle, process, ctypes.byref(duplicate),
                                      0, False, 2):  # DUPLICATE_SAME_ACCESS
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(duplicate.value, os.O_RDONLY | os.O_BINARY)
        except Exception:
            kernel.CloseHandle(duplicate)
            raise
        try:
            stat = os.fstat(fd)
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
        finally:
            os.close(fd)

    def register_audio(self, task_id, path):
        with self._audio_lock:
            if self.stop.is_set() or task_id != self._audio_task or self._audio_directory is None:
                raise ValueError("inactive audio preview task")
            path = Path(path).resolve(strict=True)
            if (not path.is_relative_to(self._audio_directory)
                    or path.suffix.lower() != ".m4a" or not path.is_file()):
                raise ValueError("unapproved audio preview file")
            key = secrets.token_hex(16)
            self._audio_handles[key] = (path, self._audio_identity(path))
            self.by_id[key] = str(path)
            return key

    def release_audio_task(self, task_id):
        with self._audio_lock:
            if task_id == self._audio_task:
                self._revoke_audio()

    def release_audio(self, task_id, key):
        with self._audio_lock:
            if task_id == self._audio_task and key in self._audio_handles:
                self._audio_handles.pop(key)
                self.by_id.pop(key, None)

    def identify(self, path):
        if not path or Path(path).suffix.lower() == ".m4a":
            return ""
        if path not in self.by_path:
            key = secrets.token_hex(16)
            self.by_path[path] = key
            self.by_id[key] = path
        return self.by_path[path]

    def request(self, key, *, player=False):
        if key in self._audio_handles:
            return
        if player and key in self.by_id:
            self.players.add(key)
            if key in self.cache and "levels" not in self.cache[key]:
                self.cache.pop(key)
        if key in self.busy or key not in self.by_id:
            return
        if key in self.cache:
            self.cache.move_to_end(key)
            self.replies.put((key, self.cache[key]))
            return
        if self.thread is None:
            self.thread = threading.Thread(target=self._work, name="video-posters", daemon=True)
            self.thread.start()
        self.busy.add(key)
        self.requests.put((key,self.by_id[key]))

    def _work(self):
        while not self.stop.is_set():
            item = self.requests.get()
            if item is None:
                break
            key, path = item
            if key not in self.by_id:
                continue
            self.replies.put((key, inspect_clip(path, self.stop, waveform=key in self.players)))

    def collect(self):
        for _ in range(6):
            if self.replies.empty():
                return
            k, result = self.replies.get()
            self.busy.discard(k)
            if k not in self.by_id:
                continue
            self.cache[k] = result
            if len(self.cache) > 80:
                self.cache.popitem(last=False)
            yield k,result

    def release(self, path):
        key = self.by_path.pop(path, "")
        self.cache.pop(key, None)
        self.players.discard(key)
        self.by_id.pop(key, None)

    def close(self):
        if self.stop.is_set():
            return
        with self._audio_lock:
            self.stop.set()
            self._revoke_audio()
            self.requests.put(None)
            self.by_id.clear()

    def response(self, env, request):
        """Respond locally, using only an opaque handle issued by this instance."""
        url = str(request.Uri)
        if not url.startswith(ORIGIN):
            return None
        key = url[len(ORIGIN):]
        with self._audio_lock:
            path = self.by_id.get(key)
            audio = self._audio_handles.get(key)
            if audio is not None:
                registered, identity = audio
                try:
                    if (self._audio_task is None or self._audio_directory is None
                            or registered.resolve(strict=True) != registered
                            or not registered.is_relative_to(self._audio_directory)
                            or self._audio_identity(registered) != identity):
                        return None
                except OSError:
                    return None
                mime = "audio/mp4"
            else:
                if not path or Path(path).suffix.lower() not in TYPES or not os.path.isfile(path):
                    return None
                mime = TYPES[Path(path).suffix.lower()]
            from System.IO import FileStream, FileMode, FileAccess, FileShare, MemoryStream
            from System import Array, Byte
            video = FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)
            try:
                if audio is not None and self._opened_audio_identity(video) != identity:
                    return None
                size = video.Length
                raw = str(request.Headers.GetHeader("Range")) if request.Headers.Contains("Range") else ""
                bounds = video_range(raw, size)
                if not bounds or size <= 0:
                    return env.CreateWebResourceResponse(None, 416, "Range Not Satisfiable",
                                                         f"Content-Range: bytes */{size}")
                first, last = bounds
                headers = ("Content-Type: " + mime +
                           "\r\nCache-Control: no-store\r\nAccept-Ranges: bytes\r\nX-Content-Type-Options: nosniff\r\n")
                if not raw:
                    response = env.CreateWebResourceResponse(video, 200, "OK", headers+f"Content-Length: {size}")
                    video = None  # WebView2 owns this stream for the lifetime of the response.
                    return response
                last = min(last, first + 1024*1024 - 1)
                buf = Array.CreateInstance(Byte, last-first+1)
                video.Position = first
                length = video.Read(buf, 0, buf.Length)
                if length <= 0:
                    return None
                headers += f"Content-Range: bytes {first}-{first+length-1}/{size}\r\nContent-Length: {length}"
                return env.CreateWebResourceResponse(MemoryStream(buf, 0, length, False), 206, "Partial Content", headers)
            finally:
                if video is not None:
                    video.Dispose()
