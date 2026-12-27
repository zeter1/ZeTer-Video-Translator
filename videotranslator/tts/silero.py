"""Local Silero v5.6 adapter. No automatic downloads or cloud fallback."""
from __future__ import annotations

from array import array
from dataclasses import dataclass
import hashlib
import importlib
import math
import os
import re
from pathlib import Path
import sys
import tempfile
import threading
import wave

from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest


@dataclass(frozen=True)
class SileroResult:
    path: Path
    sample_rate: int
    duration: float
    device: str


def _check_cancel(cancelled):
    if cancelled():
        raise LocalTTSError("CANCELLED", "Озвучивание отменено")



# Conservative initial character limit; real model/quality validation is pending.
_MAX_SEGMENT_CHARS = 400


def _segments(text):
    """Prefer sentence boundaries, then word boundaries; never discard text."""
    while len(text) > _MAX_SEGMENT_CHARS:
        window = text[:_MAX_SEGMENT_CHARS + 1]
        boundaries = [m.start() for m in re.finditer(r"\s+", window)
                      if 0 < m.start() <= _MAX_SEGMENT_CHARS]
        sentences = [i for i in boundaries if window[i - 1] in ".!?…"
                     and i >= _MAX_SEGMENT_CHARS // 2]
        cut = (sentences or boundaries or [_MAX_SEGMENT_CHARS])[-1]
        chunk = text[:cut].strip()
        if chunk:
            yield chunk
        text = text[cut:].lstrip()
    if text.strip():
        yield text.strip()


def _is_oom(exc, torch):
    oom = getattr(torch, "OutOfMemoryError", None)
    cuda_oom = getattr(getattr(torch, "cuda", None), "OutOfMemoryError", None)
    classes = tuple(cls for cls in (oom, cuda_oom) if isinstance(cls, type)
                    and issubclass(cls, BaseException))
    return isinstance(exc, (MemoryError,) + classes)


def _to_pcm(values):
    if not isinstance(values, list) or not values or not all(
            isinstance(x, (int, float)) and math.isfinite(x) for x in values):
        raise LocalTTSError("INVALID_AUDIO", "Silero вернул некорректный звук")
    peak = max(abs(x) for x in values)
    if peak == 0:
        raise LocalTTSError("INVALID_AUDIO", "Silero вернул тишину")
    scale = 32767 / max(1.0, peak)
    pcm = array("h", (round(x * scale) for x in values))
    if not any(pcm):
        raise LocalTTSError("INVALID_AUDIO", "Звук Silero слишком тихий")
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm


class SileroAdapter:
    """The trusted digest must come from the verified model catalog, not user input.

    Call close() when the task is finished. Inference itself is synchronous;
    hard cancellation during native inference belongs to the worker layer.
    """

    def __init__(self, model_path: Path, trusted_sha256: str):
        self._path = Path(model_path)
        self._sha = trusted_sha256
        self._lock = threading.RLock()
        self._model = self._package = self._torch = None

    def close(self):
        with self._lock:
            self._model = None
            if self._package is not None:
                self._package.close()
                self._package = None
            self._torch = None

    def _get_model(self, request, cancelled):
        if self._model is None:
            # Hash exactly the private copy passed to the executable package importer.
            package = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
            torch = None
            try:
                digest = hashlib.sha256()
                with self._path.open("rb") as source:
                    while chunk := source.read(1024 * 1024):
                        _check_cancel(cancelled)
                        digest.update(chunk)
                        package.write(chunk)
                if digest.hexdigest() != self._sha:
                    raise LocalTTSError("MODEL_INTEGRITY", "Контрольная сумма Silero не совпадает")
                package.seek(0)
                torch = importlib.import_module("torch")
                self._model = torch.package.PackageImporter(package).load_pickle("tts_models", "model", map_location="cpu")
                self._torch = torch
                self._package = package
            except LocalTTSError:
                package.close()
                raise
            except FileNotFoundError:
                package.close()
                raise LocalTTSError("MODEL_MISSING", "Модель Silero не установлена") from None
            except ImportError:
                package.close()
                raise LocalTTSError("RUNTIME_MISSING", "PyTorch недоступен") from None
            except Exception as exc:
                package.close()
                code = "OUT_OF_MEMORY" if _is_oom(exc, torch) else "MODEL_LOAD_FAILED"
                raise LocalTTSError(code, "Не удалось загрузить модель Silero") from None
        device = "cuda" if request.device == "cuda" else "cpu"
        if device == "cuda" and not self._torch.cuda.is_available():
            raise LocalTTSError("DEVICE_UNAVAILABLE", "CUDA недоступна")
        self._model.to(device)
        return self._model, device

    def synthesize(self, request: LocalTTSRequest, output: Path, cancelled=lambda: False) -> SileroResult:
        request.validate()
        if request.engine != "silero" or request.model_sha256 != self._sha:
            raise LocalTTSError("MODEL_INTEGRITY", "Модель не соответствует доверенному каталогу")
        output = Path(output)
        with self._lock:
            _check_cancel(cancelled)
            temp = None
            frames = 0
            try:
                model, device = self._get_model(request, cancelled)
                _check_cancel(cancelled)
                fd, temp = tempfile.mkstemp(prefix=".silero-", suffix=".wav", dir=output.parent)
                os.close(fd)
                with wave.open(temp, "wb") as stream:
                    stream.setnchannels(1)
                    stream.setsampwidth(2)
                    stream.setframerate(request.sample_rate)
                    for chunk in _segments(request.normalized_text):
                        _check_cancel(cancelled)
                        with self._torch.inference_mode():
                            audio = model.apply_tts(text=chunk, speaker=request.voice,
                                                    sample_rate=request.sample_rate)
                        _check_cancel(cancelled)
                        pcm = _to_pcm(audio.detach().cpu().tolist())
                        del audio
                        stream.writeframesraw(pcm.tobytes())
                        frames += len(pcm)
                        del pcm
                if not frames:
                    raise LocalTTSError("INVALID_AUDIO", "Silero вернул некорректный звук")
                _check_cancel(cancelled)
                os.replace(temp, output)
            except LocalTTSError:
                raise
            except OSError:
                raise LocalTTSError("OUTPUT_FAILED", "Не удалось сохранить звук Silero") from None
            except Exception as exc:
                code = "OUT_OF_MEMORY" if _is_oom(exc, self._torch) else "SYNTHESIS_FAILED"
                raise LocalTTSError(code, "Не удалось синтезировать речь Silero") from None
            finally:
                if temp is not None:
                    try:
                        Path(temp).unlink(missing_ok=True)
                    except OSError:
                        pass
            return SileroResult(output, request.sample_rate, frames / request.sample_rate, device)
