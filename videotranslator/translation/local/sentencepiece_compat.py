"""Windows SentencePiece bridge for non-ASCII model paths.

Only the native file-loading entry point is adapted. Python opens the exact
same model; SentencePiece still parses and validates the serialized model.
"""
from pathlib import Path
import os
import threading

_lock = threading.Lock()


def _install_unicode_loader(processor_class):
    with _lock:
        original = processor_class.LoadFromFile
        if getattr(original, "_zeter_unicode_loader", False):
            return
        def load_from_file(self, arg):
            try:
                path = Path(os.fsdecode(arg))
            except (TypeError, ValueError):
                return original(self, arg)
            if str(path).isascii():
                return original(self, arg)
            # Do not silently fall back to another file or ignore malformed data.
            return self.LoadFromSerializedProto(path.read_bytes())
        load_from_file._zeter_unicode_loader = True
        processor_class.LoadFromFile = load_from_file
        if getattr(processor_class, "load_from_file", None) is original:
            processor_class.load_from_file = load_from_file


def enable_sentencepiece_unicode_paths():
    if os.name != "nt":
        return
    try:
        from sentencepiece import SentencePieceProcessor
    except ModuleNotFoundError as exc:
        if exc.name == "sentencepiece":
            return
        raise
    _install_unicode_loader(SentencePieceProcessor)
