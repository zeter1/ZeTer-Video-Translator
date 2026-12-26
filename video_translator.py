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

if __name__ == "__main__" and "--model-self-test" in sys.argv[1:]:
    from videotranslator.models.packaged_probe import configure_probe_environment
    _model_probe_root = configure_probe_environment()

from videotranslator.core.paths import get_bundled_resource_dir
from videotranslator.public_api import *  # noqa: F401,F403
from videotranslator.bootstrap import main


def _run_packaged_self_test() -> int:
    """Check bundled imports and media tools without starting the GUI or a model."""
    module_names = (
        "numpy", "torch", "whisper", "edge_tts", "gtts", "deep_translator",
        "moviepy", "argostranslate", "argostranslate.package", "argostranslate.translate",
        "argostranslate.tokenizer", "ctranslate2", "stanza", "minisbd", "spacy",
        "sacremoses", "transformers", "sentencepiece", "sentencepiece._sentencepiece",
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

    report = {"model_download": model_download, "frozen": bool(getattr(sys, "frozen", False)),
              "modules": modules, "tools": media_tools}
    output = json.dumps(report, ensure_ascii=False, sort_keys=True)
    if os.environ.get("ZETER_SELF_TEST_REPORT"):
        Path(os.environ["ZETER_SELF_TEST_REPORT"]).write_text(output, encoding="utf-8")
    print(output)
    return 0 if (model_download is True and all(value is True for value in modules.values())
                 and all(item["exists"] and item["returncode"] == 0
                         for item in media_tools.values())) else 1


if __name__ == "__main__":
    if "--self-test" in sys.argv[1:]:
        raise SystemExit(_run_packaged_self_test())
    if "--model-self-test" in sys.argv[1:]:
        from videotranslator.models.packaged_probe import run_model_probe
        raise SystemExit(run_model_probe(_model_probe_root))
    main()
