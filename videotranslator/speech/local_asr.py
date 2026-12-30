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
        raise ValueError("язык не определён или не входит в пакет")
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
            dict(engine="tinyasr", word_timestamps=True, precision="int4"))


def recognize(wav, cancel):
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
    deadline = time.monotonic() + 60 + frames/16000*2
    with tempfile.TemporaryFile() as output, subprocess.Popen(
            cmd, env=env, cwd=worker.parent, creationflags=no_console_creationflags(),
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL) as child:
        try:
            while child.poll() is None:
                if cancel.wait(.15):
                    raise CancelledError()
                if time.monotonic() > deadline:
                    raise TimeoutError("истекло время распознавания")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
        if cancel.is_set():
            raise CancelledError()
        if child.returncode or output.tell() > 16000000:
            raise ValueError(f"проверьте пакет TinyASR и Node.js (код {child.returncode})")
        output.seek(0)
        return convert(json.load(output), frames/16000)


def try_tiny(wav, cancel, log):
    if not available("tiny") or not node_runtime.find():
        return None
    try:
        result = recognize(wav, cancel)
    except (OSError, ValueError, TypeError, KeyError, IndexError, wave.Error, EOFError) as exc:
        log(f"TinyASR — {exc}. Пробую Whisper.")
        return None
    log(f"TinyASR · {result[0]['language']} · реплик {len(result[0]['segments'])}")
    return result
