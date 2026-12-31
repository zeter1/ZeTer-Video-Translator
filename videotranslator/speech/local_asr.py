"""Opt-in model installation and offline TinyASR recognition. No network during Auto."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request
import wave

from . import node_runtime
from videotranslator.core.cancel import CancelledError
from videotranslator.core.process_flags import no_console_creationflags

REV = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84"
TINY = {
    "tinyasr.wasm": (885977, "feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7"),
    "en-ru-uk.tzf.gz": (33400935, "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53"),
    "silero_vad.onnx.gz": (1936861, "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"),
    "tinylid.bin.gz": (3878012, "3c5a84e8ef21c8245f07a9fe1f3ea2c0bf1366b2a2db7ecc26668d491ecf8e79"),
}
WHISPER = {
    "base": (145262807, "ed3a0b6b1c0edf879ad9b11b1af5a0e6ab5db9205f891f668f8b0e6c6326e34e"),
    "small": (483617219, "9ecf779972d90ba49c06d968637d720dd632c55bbf19d441fb42bf17a411e794"),
}


def tiny_dir():
    return Path(os.environ.get("VIDEO_TRANSLATOR_MODELS_DIR") or Path.home()/".video_translator_models")/"tinyasr"


def files(key):
    if key == "tiny":
        for name, (size, sha) in TINY.items():
            folder = "web" if name.endswith(".wasm") else "models"
            url = f"https://raw.githubusercontent.com/dkaraush/tinyasr/{REV}/{folder}/{name}"
            yield tiny_dir()/name, url, size, sha
    else:
        size, sha = WHISPER[key]
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home()/".cache")/"whisper"
        yield cache/(key+".pt"), f"https://openaipublic.azureedge.net/main/whisper/models/{sha}/{key}.pt", size, sha


def available(key):
    try:
        return all(p.is_file() and p.stat().st_size == n for p, _, n, _ in files(key))
    except OSError:
        return False


def download(dest, url, size, sha, stop, progress):
    if stop.is_set():
        raise CancelledError()
    dest.parent.mkdir(parents=True, exist_ok=True)
    existed = dest.exists()
    partial = None
    deadline = time.monotonic()+1200
    try:
        digest = hashlib.sha256()
        n = 0
        with dest.open("rb") if existed else urllib.request.urlopen(url, timeout=15) as stream:
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False, suffix=".part") as output:
                partial = Path(output.name)
                while True:
                    if stop.is_set():
                        raise CancelledError()
                    if time.monotonic() > deadline:
                        raise TimeoutError("Превышено время загрузки модели")
                    chunk = stream.read(256*1024)
                    if not chunk:
                        break
                    n += len(chunk)
                    if n > size:
                        raise ValueError("Размер модели больше ожидаемого")
                    digest.update(chunk)
                    if not existed:
                        output.write(chunk)
                    progress(dest.name, n, size)
                if n != size or digest.hexdigest() != sha:
                    raise ValueError(f"{dest.name} не прошёл проверку SHA-256. Существующий файл сохранён.")
                if not existed:
                    output.flush()
                    os.fsync(output.fileno())
        if stop.is_set():
            raise CancelledError()
        if not existed:
            if os.name == "nt":
                os.rename(partial, dest)
            else:
                os.link(partial, dest)
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)


def install(key, stop, progress):
    for entry in files(key):
        download(*entry, stop, progress)


def convert(data, duration):
    lang = data["lang"]
    if lang not in ("en", "ru", "uk") or not .50 <= data["prob"] <= 1:
        raise ValueError(f"язык не определён или не входит в пакет: {lang}, уверенность={data['prob']:.3f}")
    segments = []
    end = 0
    for group in data["groups"]:
        if not group:
            continue
        start = group[0]["start"]
        parts = []
        for word in group:
            if not (end <= word["start"] < word["end"] <= duration+.1):
                raise ValueError("неверные метки времени")
            end = word["end"]
            parts.append(("" if word.get("join") else " ")+word["text"])
        text = "".join(parts).strip()
        if not text or len(text)>20000 or len(segments)>=10000:
            raise ValueError("неверная длина реплики")
        segments.append(dict(start=start, end=min(end, duration), text=text, words=group))
    if not segments:
        raise ValueError("речь не найдена")
    from .whisper import summarize_transcription_quality
    if summarize_transcription_quality(segments).get("longest_repeat_run", 0) >= 3:
        raise ValueError("повторяющиеся реплики")
    return (dict(language=lang, text=" ".join(x["text"] for x in segments), segments=segments),
            dict(engine="tinyasr", word_timestamps=True, precision="int4",
                 language_confidence=data["prob"], language_samples=data.get("samples", [])))


class ProgressReader:
    """Read bounded, complete telemetry lines without touching result stdout."""
    def __init__(self, stream, total):
        self.stream, self.total, self.done = stream, total, 0
        self.discard = False

    def poll(self):
        old = self.done
        # A separate read handle never moves the child's write offset.
        for _ in range(256):
            pos = self.stream.tell()
            line = self.stream.readline(256)
            if not line:
                break
            if not line.endswith(b"\n"):
                if len(line) < 256:
                    self.stream.seek(pos)
                    break
                self.discard = True
                continue
            if self.discard:
                self.discard = False
                continue
            fields = line.split()
            if len(fields) != 3 or fields[0] != b"TINYASR_PROGRESS":
                continue
            if not fields[1].isdigit() or not fields[2].isdigit():
                continue
            done, total = int(fields[1]), int(fields[2])
            if total == self.total and self.done < done <= total:
                self.done = done
        return self.done if self.done > old else None


def progress_status(done, total, elapsed):
    from videotranslator.core.timefmt import fmt_time
    fraction = min(1.0, max(0.0, done / max(total, 1)))
    percent = 14 + int(13 * fraction)
    speed = done / 16000 / max(elapsed, .001)
    message = (f"TinyASR · {int(100*fraction)}% · "
               f"{fmt_time(done/16000)} / {fmt_time(total/16000)}")
    if done >= total:
        message += " · завершение распознавания"
    elif elapsed >= 1 and done > 0:
        message += f" · {speed:.1f}× · осталось ≈ {fmt_time((total-done)/16000/speed)}"
    return percent, message


def recognize(wav, cancel, *, progress=None, event_cb=None):
    if cancel.is_set():
        raise CancelledError()
    with wave.open(str(wav), "rb") as audio:
        if audio.getparams()[:3] != (1, 2, 16000):
            raise ValueError("нужен моно PCM 16 кГц")
        frames = audio.getnframes()
    # Read the RIFF data offset, including optional FFmpeg metadata chunks.
    with open(wav, "rb") as stream:
        stream.seek(12)
        for _ in range(128):
            header = stream.read(8)
            if len(header) != 8:
                raise ValueError("оборван WAV")
            if header[:4] == b"data":
                break
            size = int.from_bytes(header[4:], "little")
            stream.seek(size + size % 2, 1)
        else:
            raise ValueError("нет аудио")
        offset = stream.tell()
    worker = Path(__file__).with_name("tinyasr.cjs").resolve()
    cmd = [node_runtime.executable(), worker, tiny_dir().resolve(), Path(wav).resolve(), str(offset), str(frames), json.dumps(TINY)]
    env = {k:v for k,v in os.environ.items() if k.upper() in ("SYSTEMROOT","WINDIR","TEMP","TMP")}
    started = time.monotonic()
    # Allow slower hardware; progress watchdog prevents indefinite hangs.
    deadline = started + 600 + frames/16000*6
    last_progress = started
    with tempfile.TemporaryDirectory(prefix="tinyasr-progress-") as tmp, tempfile.TemporaryFile() as output:
        telemetry = Path(tmp)/"progress.log"
        with telemetry.open("wb") as error, telemetry.open("rb") as reader, subprocess.Popen(
                cmd, env=env, cwd=worker.parent, creationflags=no_console_creationflags(),
                stdin=subprocess.DEVNULL, stdout=output, stderr=error) as child:
            monitor = ProgressReader(reader, frames)

            def report():
                nonlocal last_progress
                done = monitor.poll()
                if done is not None:
                    last_progress = time.monotonic()
                    if progress is not None:
                        progress(done, frames, last_progress-started)

            try:
                while child.poll() is None:
                    if cancel.wait(.15):
                        raise CancelledError()
                    if time.monotonic() > deadline or time.monotonic() - last_progress > 600:
                        raise TimeoutError("TinyASR: превышено время распознавания или нет прогресса 600 секунд")
                    report()
                if cancel.is_set():
                    raise CancelledError()
                report()
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
            if cancel.is_set():
                raise CancelledError()
            from videotranslator.core.diagnostics import redact_diagnostic_text
            with telemetry.open("rb") as diagnostic:
                diagnostic.seek(max(0, telemetry.stat().st_size - 32768))
                tail = diagnostic.read().decode("utf-8", errors="replace")
            language_line = next((line[len("TINYASR_LANGUAGE "):] for line in reversed(tail.splitlines())
                                  if line.startswith("TINYASR_LANGUAGE ")), "")
            if event_cb and language_line:
                try:
                    language_data = json.loads(language_line)
                    event_cb("tinyasr_language_detection", language=language_data.get("lang"),
                             confidence=language_data.get("prob"), samples=language_data.get("samples", []))
                except (ValueError, TypeError):
                    pass
            if child.returncode or output.tell() > 16000000:
                detail = redact_diagnostic_text("\n".join(line for line in tail.splitlines()
                    if not line.startswith("TINYASR_PROGRESS ")), max_len=4000)
                if event_cb:
                    event_cb("tinyasr_worker_failed", level="warning", returncode=child.returncode,
                             stderr=detail, processed_frames=monitor.done, total_frames=frames)
                if not child.returncode:
                    raise ValueError("TinyASR: превышен безопасный предел размера результата (16 МБ)")
                raise ValueError(f"TinyASR/Node.js (код {child.returncode}): {detail}")
            output.seek(0)
            data = json.load(output)
            if event_cb:
                event_cb("tinyasr_language_result", language=data.get("lang"),
                         confidence=data.get("prob"), samples=data.get("samples", []))
            return convert(data, frames/16000)


def try_tiny(wav, cancel, log, *, progress=None, event_cb=None):
    if not available("tiny") or not node_runtime.find():
        return None
    try:
        result = recognize(wav, cancel, progress=progress, **({"event_cb": event_cb} if event_cb else {}))
    except (OSError, ValueError, TypeError, KeyError, IndexError, wave.Error, EOFError) as exc:
        if event_cb:
            from videotranslator.core.diagnostics import compact_exception
            event_cb("tinyasr_fallback", level="warning", error=compact_exception(exc))
        log(f"TinyASR — {exc}. Пробую Whisper.")
        return None
    log(f"TinyASR · {result[0]['language']} · реплик {len(result[0]['segments'])}")
    return result


# The external-ASR selector is independent of the old automatic translation mode.
# All budgets are conservative heuristics, not model benchmarks.
GIB = 1024**3


def choose_automatic(installed, tiny_ready, *, ram, vram, cores, cuda):
    """Choose among installed models; return (try TinyASR, Whisper fallback, reason)."""
    installed = set(installed)
    # Prefer broad multilingual Whisper when it fits. TinyASR has only EN/RU/UK.
    if cuda and vram >= 8*GIB and ram >= 3*GIB:
        order = ("medium", "small", "base", "tiny")
    elif cuda and vram >= 3*GIB and ram >= 2*GIB:
        order = ("small", "base", "tiny")
    elif cuda and vram >= int(1.5*GIB) and ram >= 2*GIB:
        order = ("base", "tiny")
    elif not cuda and ram >= 6*GIB and cores >= 8:
        order = ("small", "base", "tiny")
    elif not cuda and ram >= 2*GIB:
        order = ("base", "tiny")
    else:
        order = ("tiny", "base")
    suitable = next((name for name in order if name in installed), None)
    # Never choose a larger installed model solely because smaller ones are absent.
    # The local-only Whisper loader reports missing Base without downloading it.
    fallback = suitable or "base"
    sufficient = (ram >= 2*GIB and (not cuda or vram >= int(1.5*GIB)))
    prefer_tiny = tiny_ready and (not sufficient or suitable is None)
    resources = f"RAM {ram/GIB:.1f} GiB, VRAM {vram/GIB:.1f} GiB, CPU {cores}"
    choice = f"TinyASR; fallback Whisper {fallback}" if prefer_tiny else f"Whisper {fallback}"
    return prefer_tiny, fallback, f"{choice} ({resources})"


def _free_ram():
    try:
        import psutil
        return int(psutil.virtual_memory().available)
    except (ImportError, OSError, AttributeError):
        pass
    if os.name == "nt":
        try:
            import ctypes
            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (k, ctypes.c_ulonglong) for k in ("total", "available", "page_total",
                    "page_available", "virtual_total", "virtual_available", "extended")]
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.available)
        except (OSError, AttributeError):
            pass
    return 0


def select_automatic(cuda):
    """Inspect local resources at recognition time; never fetch models."""
    from .whisper import _whisper_cache
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home()/".cache")/"whisper"
    installed = set()
    for name, minimum in (("tiny", 70_000_000), ("base", 140_000_000),
                          ("small", 480_000_000), ("medium", 1_500_000_000)):
        if (name, "cuda" if cuda else "cpu") in _whisper_cache:
            installed.add(name)
            continue
        try:
            if ((name in WHISPER and available(name))
                    or (name not in WHISPER and (cache/(name+".pt")).stat().st_size >= minimum)):
                installed.add(name)
        except OSError:
            pass
    vram = 0
    if cuda:
        try:
            import torch
            vram = int(torch.cuda.mem_get_info()[0])
        except (ImportError, RuntimeError, AttributeError, OSError):
            pass
    return choose_automatic(installed, available("tiny") and bool(node_runtime.find()),
                            ram=_free_ram(), vram=vram, cores=os.cpu_count() or 1, cuda=cuda)
