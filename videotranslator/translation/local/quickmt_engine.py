"""Opt-in QuickMT EN->RU adapter using the local CTranslate2 model.

Not registered in the production routing/catalog until installation and native
Windows acceptance are implemented. No network access or implicit fallback.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import threading

MODEL_FILES = (
    "config.json", "model.bin", "source_vocabulary.json",
    "target_vocabulary.json", "src.spm.model", "tgt.spm.model",
)
MODEL_REPO = "quickmt/quickmt-en-ru"
MODEL_REVISION = "c1d88c45631270d507ec1a5bf6da1a0813f85cc1"
MAX_INPUT_TOKENS = 384
MAX_OUTPUT_TOKENS = 512


class QuickMTEngine:
    name = "quickmt"

    def __init__(self, path: str | Path, device: str = "cpu"):
        if device not in {"cpu", "cuda"}:
            raise ValueError("QuickMT device must be cpu or cuda")
        self.path = Path(path)
        self.device = device
        self._native = None
        self._lock = threading.RLock()

    @staticmethod
    def supports(source_lang, target_lang):
        return (str(source_lang).lower(), str(target_lang).lower()) == ("en", "ru")

    def _files_present(self):
        return all((self.path / name).is_file() and
                   (self.path / name).stat().st_size > 0 for name in MODEL_FILES)

    def available(self, source_lang="en", target_lang="ru"):
        try:
            return (self.supports(source_lang, target_lang) and self._files_present()
                    and importlib.util.find_spec("ctranslate2") is not None
                    and importlib.util.find_spec("sentencepiece") is not None)
        except (OSError, ImportError, ValueError):
            return False

    def _load(self):
        if self._native is None:
            import ctranslate2
            import sentencepiece
            # Serialized protos avoid native tokenizer path encoding issues.
            src = sentencepiece.SentencePieceProcessor(
                model_proto=(self.path / "src.spm.model").read_bytes())
            dst = sentencepiece.SentencePieceProcessor(
                model_proto=(self.path / "tgt.spm.model").read_bytes())
            translator = ctranslate2.Translator(
                str(self.path.resolve()), device=self.device,
                compute_type="default", inter_threads=1)
            self._native = (translator, src, dst)
        return self._native

    def unload(self):
        with self._lock:
            self._native = None

    def translate(self, text, source_lang, target_lang):
        return self.translate_many([text], source_lang, target_lang)[0]

    def translate_many(self, texts, source_lang, target_lang):
        if not self.supports(source_lang, target_lang):
            raise ValueError("QuickMT supports only en -> ru")
        values = [str(text or "") for text in texts]
        if not any(value.strip() for value in values):
            return values
        with self._lock:
            if not self._files_present():
                raise RuntimeError("QuickMT model directory is incomplete")
            runtime, src, dst = self._load()
            lines = [value.split("\n") for value in values]
            positions, rows = [], []
            for i, parts in enumerate(lines):
                for j, part in enumerate(parts):
                    if not part.strip():
                        continue
                    tokens = src.encode(part, out_type=str)
                    if not tokens:
                        raise RuntimeError("QuickMT tokenizer returned no input tokens")
                    # Never silently truncate; long-segment splitting will be
                    # integrated with the app's existing segmentation layer.
                    if len(tokens) + 1 > MAX_INPUT_TOKENS:
                        raise RuntimeError("QuickMT segment exceeds safe token limit")
                    positions.append((i, j))
                    rows.append(tokens + ["</s>"])
            result = runtime.translate_batch(
                rows, beam_size=5, disable_unk=True, max_batch_size=16,
                max_input_length=0, max_decoding_length=MAX_OUTPUT_TOKENS)
            if len(result) != len(rows):
                raise RuntimeError("QuickMT returned incorrect batch cardinality")
            for (i, j), row in zip(positions, result):
                if not row.hypotheses or not row.hypotheses[0]:
                    raise RuntimeError("QuickMT returned empty hypothesis")
                tokens = row.hypotheses[0]
                if len(tokens) >= MAX_OUTPUT_TOKENS:
                    raise RuntimeError("QuickMT output reached decoding limit")
                translated = dst.decode(tokens).strip()
                if not translated:
                    raise RuntimeError("QuickMT returned empty translation")
                lines[i][j] = translated
            return ["\n".join(parts) for parts in lines]
