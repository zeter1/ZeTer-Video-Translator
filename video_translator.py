"""ZeTer Video Translator — compatibility launcher."""

import importlib
import json
import subprocess
import sys
import os
from pathlib import Path

# Keep DLL-directory handles for the entire process. PyInstaller can deduplicate
# identical wheel DLLs into a different sibling .libs directory. In particular,
# SentencePiece's hashed MSVC DLL may be packaged only in numpy.libs.
_frozen_dll_handles = []
if getattr(sys, "frozen", False) and sys.platform == "win32":
    _bundle = Path(sys._MEIPASS)
    for _name in ("sentencepiece.libs", "numpy.libs", "ctranslate2", "ctranslate2.libs", "llvmlite.libs"):
        _directory = _bundle / _name
        if _directory.is_dir():
            _frozen_dll_handles.append(os.add_dll_directory(str(_directory)))

# PyInstaller --windowed can set both console streams to None. Several
# dependencies (including tqdm) assume these are writable.
if getattr(sys, "frozen", False):
    for _stream in ("stdout", "stderr"):
        if getattr(sys, _stream) is None:
            setattr(sys, _stream, open(os.devnull, "w", encoding="utf-8"))

# NONE is not implemented in Argos 1.11.0. Select its supported MINISBD
# dispatch before any optional engine imports. The Argos adapter registers
# a bounded offline splitter before building the language graph.
if __name__ == "__main__" or getattr(sys, "frozen", False):
    os.environ["ARGOS_CHUNK_TYPE"] = "MINISBD"

if __name__ == "__main__" and "--model-self-test" in sys.argv[1:]:
    from videotranslator.models.packaged_probe import configure_probe_environment
    _model_probe_root = configure_probe_environment()

from videotranslator.core.paths import get_bundled_resource_dir
from videotranslator.public_api import *  # noqa: F401,F403
from videotranslator.bootstrap import main


def _run_packaged_self_test() -> int:
    """Check bundled imports and media tools without starting the GUI or a model."""
    module_names = (
        "numpy", "torch", "whisper", "edge_tts", "gtts",
        "moviepy", "ctranslate2", "sentencepiece", "sentencepiece._sentencepiece",
        "videotranslator.translation.exchange", "videotranslator.ui.qwen",
        "huggingface_hub", "piper", "onnxruntime",
    )
    modules = {}
    for name in module_names:
        try:
            importlib.import_module(name)
            modules[name] = True
        except Exception as exc:
            modules[name] = f"{type(exc).__name__}: {exc}"

    runtime_dir = get_bundled_resource_dir()
    media_tools = {}
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        path = runtime_dir / name
        item = {"exists": path.is_file(), "returncode": None}
        if path.is_file():
            try:
                completed = subprocess.run(
                    [str(path), "-version"], stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, timeout=20,
                )
                item["returncode"] = completed.returncode
            except Exception as exc:
                item["error"] = f"{type(exc).__name__}: {exc}"
        media_tools[name] = item

    # Exercise the original failure boundary in the actual windowed EXE:
    # no console, tqdm, fresh checkpoint, checksum, cache hit and cancellation.
    model_download = True
    try:
        import hashlib
        import io
        import tempfile
        import threading
        import time
        from pathlib import Path
        from tqdm import tqdm
        from videotranslator.speech import whisper as loader
        from videotranslator.core.cancel import CancelledError
        with tqdm(total=1, file=sys.stderr) as bar:
            bar.update(1)
        payload = b"ZeTer packaged synthetic checkpoint"
        digest = hashlib.sha256(payload).hexdigest()
        url = f"https://example.invalid/{digest}/base.pt"
        original_urlopen = loader.urllib.request.urlopen
        calls = []
        class Response(io.BytesIO):
            headers = {"Content-Length": str(len(payload))}
        def fake_open(*args, **kwargs):
            calls.append(1)
            return Response(payload)
        try:
            loader.urllib.request.urlopen = fake_open
            with tempfile.TemporaryDirectory() as folder:
                cancel = threading.Event()
                path = loader._ensure_model_checkpoint(url, Path(folder), cancel, lambda *a, **k: None, time.monotonic()+10)
                if path.read_bytes() != payload:
                    raise RuntimeError("Checkpoint bytes differ")
                loader._ensure_model_checkpoint(url, Path(folder), cancel, lambda *a, **k: None, time.monotonic()+10)
                if len(calls) != 1:
                    raise RuntimeError("Verified cache was downloaded twice")
                cancel.set()
                try:
                    loader._ensure_model_checkpoint(url, Path(folder), cancel, lambda *a, **k: None, time.monotonic()+10)
                except CancelledError:
                    pass
                else:
                    raise RuntimeError("Cancellation not respected")
        finally:
            loader.urllib.request.urlopen = original_urlopen
    except Exception as exc:
        model_download = f"{type(exc).__name__}: {exc}"

    # Reproduce the original clean-Windows FFmpeg lookup failure inside the
    # actual frozen EXE. An isolated PATH must not prevent decoding.
    whisper_audio = True
    previous_path = os.environ.get("PATH")
    try:
        import struct
        import tempfile
        import wave
        import numpy as np
        from videotranslator.speech.whisper import _load_whisper_audio
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "аудио с пробелами.wav"
            samples = [-32768, -16384, 0, 16384, 32767] * 3200
            with wave.open(str(source), "wb") as stream:
                stream.setnchannels(1)
                stream.setsampwidth(2)
                stream.setframerate(16000)
                stream.writeframes(struct.pack("<" + "h" * len(samples), *samples))
            os.environ["PATH"] = ""
            decoded = _load_whisper_audio(str(source))
            expected = np.asarray(samples, dtype=np.float32) / 32768.0
            if decoded.dtype != np.float32 or not np.array_equal(decoded, expected):
                raise RuntimeError("Whisper decoded PCM differs from source")
    except Exception as exc:
        whisper_audio = f"{type(exc).__name__}: {exc}"
    finally:
        if previous_path is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = previous_path

    # Mandatory release gate: use the actual packaged FFmpeg and production
    # Pause Sync assembler on synthetic media, not just "-version".
    pause_sync = False
    pause_sync_evidence = {}
    try:
        from videotranslator.models.packaged_probe import run_pause_sync_probe
        pause_sync_evidence = run_pause_sync_probe(
            str(runtime_dir / "ffmpeg.exe"), str(runtime_dir / "ffprobe.exe"),
        )
        pause_sync = True
    except Exception as exc:
        import traceback
        pause_sync_evidence = {"error": f"{type(exc).__name__}: {exc}",
                               "traceback": traceback.format_exc()}

    diagnostic_probe = False
    try:
        import tempfile
        import zipfile
        from types import SimpleNamespace
        from videotranslator.config import APP_DIAGNOSTIC_VERSION
        from videotranslator.diagnostics.evidence import (
            DiagnosticObserver, build_identity, export_diagnostics, queue_evidence,
        )
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            identity = build_identity(runtime_dir, runtime_dir, APP_DIAGNOSTIC_VERSION)
            if getattr(sys, "frozen", False):
                if identity.get("source") != "embedded_build_manifest" or not identity.get("git_sha"):
                    raise RuntimeError("Missing embedded build identity")
                expected_sha = os.environ.get("GITHUB_SHA")
                if expected_sha and identity["git_sha"] != expected_sha:
                    raise RuntimeError("Packaged build identity differs from CI checkout")
            logger = SimpleNamespace(root_dir=root, session_id="20261231_100000_000001_123")
            observer = DiagnosticObserver(logger, clock=lambda: 0,
                                          queue_snapshot=lambda: queue_evidence({"tasks": []}))
            observer.sample()
            archive = root / "probe.zip"
            evidence = export_diagnostics(root, logger.session_id, archive)
            with zipfile.ZipFile(archive) as file:
                if not any(name.endswith("/observer.jsonl") for name in file.namelist()) or not any(
                        name.endswith("/tasks_state.json") for name in file.namelist()):
                    raise RuntimeError("Missing diagnostic probe files")
                if file.testzip() is not None:
                    raise RuntimeError("Corrupt diagnostic ZIP")
            diagnostic_probe = True
    except Exception as exc:
        diagnostic_probe = f"{type(exc).__name__}: {exc}"

    report = {"diagnostic_probe": diagnostic_probe, "model_download": model_download, "whisper_audio": whisper_audio,
              "pause_sync": pause_sync, "pause_sync_evidence": pause_sync_evidence,
              "frozen": bool(getattr(sys, "frozen", False)),
              "modules": modules, "tools": media_tools}
    output = json.dumps(report, ensure_ascii=False, sort_keys=True)
    if os.environ.get("ZETER_SELF_TEST_REPORT"):
        Path(os.environ["ZETER_SELF_TEST_REPORT"]).write_text(output, encoding="utf-8")
    print(output)
    return 0 if (diagnostic_probe is True and model_download is True and whisper_audio is True and pause_sync is True
                 and all(value is True for value in modules.values())
                 and all(item["exists"] and item["returncode"] == 0
                         for item in media_tools.values())) else 1


if __name__ == "__main__":
    if "--self-test" in sys.argv[1:]:
        raise SystemExit(_run_packaged_self_test())
    if "--model-self-test" in sys.argv[1:]:
        from videotranslator.models.packaged_probe import run_model_probe
        raise SystemExit(run_model_probe(_model_probe_root))
    main()
