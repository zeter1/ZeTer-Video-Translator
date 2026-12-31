"""Whisper model loading, video-oriented transcription options and quality telemetry."""

from __future__ import annotations

import os
import math
import subprocess
from pathlib import Path
import re
import threading
import hashlib
import queue
import tempfile
import time
import urllib.request
import urllib.error
import ssl
import socket
import errno
from urllib.parse import urlsplit

from videotranslator.core.cancel import CancelledError

from videotranslator.config import (
    WHISPER_HALLUCINATION_SILENCE_THRESHOLD_SEC,
    WHISPER_WORD_TIMESTAMPS,
)


_whisper_cache = {}
_whisper_lock = threading.Lock()


def is_cuda_available() -> bool:
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


def automatic_whisper_model(cuda: bool) -> str:
    """Prefer a cached multilingual model. Avoid downloading an optional larger model."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home()/".cache")/"whisper"
    sizes = {"medium": 1_500_000_000, "small": 480_000_000, "base": 140_000_000}
    candidates = ["base", "small"]
    if cuda:
        candidates = ["small", "base"]
        try:
            import torch
            free, _ = torch.cuda.mem_get_info()
            if free >= 8 * 1024**3:
                candidates.insert(0, "medium")
            elif free < 3 * 1024**3 and ("small", "cuda") not in _whisper_cache:
                candidates = ["base", "small"]
        except (ImportError, RuntimeError, AttributeError):
            pass  # Older torch releases may not expose free device memory.
    for size in candidates:
        try:
            if (size, "cuda" if cuda else "cpu") in _whisper_cache or (
                    cache / (size + ".pt")).stat().st_size >= sizes[size]:
                return size
        except OSError:
            continue
    return "base"


WHISPER_DOWNLOAD_ATTEMPTS = 3
WHISPER_IO_TIMEOUT = 15
WHISPER_LOAD_TIMEOUT = 1200


class WhisperModelError(RuntimeError):
    """Model preparation failed before recognition."""

    def __init__(self, code, message):
        super().__init__(message)
        self.diagnostic_code = code


def _check_model_wait(cancel, deadline):
    if cancel.is_set():
        raise CancelledError()
    if time.monotonic() >= deadline:
        raise WhisperModelError("whisper_model_timeout", "Whisper: exceeded model preparation time limit")


def _ensure_model_checkpoint(url, cache, cancel, emit, deadline, *, local_only=False):
    """Download only the official checkpoint; validate before atomic publication."""
    parts = urlsplit(url)
    expected, filename = parts.path.rsplit("/", 2)[-2:]
    if parts.scheme != "https" or not re.fullmatch(r"[a-f0-9]{64}", expected) or not re.fullmatch(r"[A-Za-z0-9._-]+[.]pt", filename):
        raise WhisperModelError("whisper_model_metadata", "Invalid Whisper checkpoint metadata")
    if not local_only:
        cache.mkdir(parents=True, exist_ok=True)
    target = cache / filename
    if target.is_file():
        emit("whisper_model_cache_check", bytes_on_disk=target.stat().st_size)
        digest = hashlib.sha256()
        with target.open("rb") as source:
            while True:
                _check_model_wait(cancel, deadline)
                block = source.read(1024 * 1024)
                if not block:
                    break
                digest.update(block)
        if digest.hexdigest() == expected:
            emit("whisper_model_cache_hit", bytes_on_disk=target.stat().st_size, integrity="sha256_verified")
            return target
        emit("whisper_model_cache_invalid", level="warning", bytes_on_disk=target.stat().st_size, expected_sha256=expected, observed_sha256=digest.hexdigest())
    if local_only:
        raise WhisperModelError("local_only", "Нет проверенной локальной модели Whisper. Откройте «Модели» → «Распознавание речи» и установите Whisper Base или Small.")
    for attempt in range(1, WHISPER_DOWNLOAD_ATTEMPTS + 1):
        _check_model_wait(cancel, deadline)
        started = time.monotonic()
        received = 0
        total = None
        temp = None
        emit("whisper_model_download_started", attempt=attempt, host=parts.hostname,
             socket_timeout_sec=WHISPER_IO_TIMEOUT, max_attempts=WHISPER_DOWNLOAD_ATTEMPTS)
        try:
            with urllib.request.urlopen(url, timeout=WHISPER_IO_TIMEOUT) as source:
                try:
                    total = int(source.headers.get("Content-Length") or 0) or None
                except (TypeError, ValueError):
                    total = None
                digest = hashlib.sha256()
                last_report = 0.0
                with tempfile.NamedTemporaryFile(dir=cache, prefix=filename+".", suffix=".part", delete=False) as output:
                    temp = Path(output.name)
                    read = getattr(source, "read1", source.read)
                    while True:
                        _check_model_wait(cancel, deadline)
                        block = read(128 * 1024)
                        _check_model_wait(cancel, deadline)
                        if not block:
                            break
                        received += len(block)
                        if total and received > total:
                            raise WhisperModelError("whisper_model_length", "Whisper checkpoint exceeds Content-Length")
                        output.write(block)
                        digest.update(block)
                        now = time.monotonic()
                        if now - last_report >= 1 or received == total:
                            elapsed = max(now-started, 0.001)
                            emit("whisper_model_download_progress", attempt=attempt, bytes_received=received,
                                 bytes_total=total, bytes_per_sec=round(received/elapsed), elapsed_sec=round(elapsed, 2))
                            last_report = now
                    output.flush()
                    os.fsync(output.fileno())
                if total and received != total:
                    raise WhisperModelError("whisper_model_length", "Incomplete Whisper checkpoint download")
                if digest.hexdigest() != expected:
                    raise WhisperModelError("whisper_model_checksum", "Whisper checkpoint checksum mismatch")
                _check_model_wait(cancel, deadline)
                os.replace(temp, target)
                emit("whisper_model_download_verified", attempt=attempt, bytes_received=received,
                     bytes_total=total, integrity="sha256_verified", elapsed_sec=round(time.monotonic()-started, 2))
                return target
        except CancelledError:
            raise
        except Exception as exc:
            cause = getattr(exc, "reason", exc)
            code = getattr(exc, "diagnostic_code", None)
            if not code:
                if isinstance(exc, urllib.error.HTTPError):
                    code = "whisper_model_http_error"
                elif isinstance(cause, (TimeoutError, socket.timeout)):
                    code = "whisper_model_io_timeout"
                elif isinstance(cause, socket.gaierror):
                    code = "whisper_model_dns"
                elif isinstance(cause, ssl.SSLError):
                    code = "whisper_model_tls"
                elif isinstance(exc, PermissionError):
                    code = "whisper_model_permission"
                elif getattr(exc, "errno", None) == errno.ENOSPC:
                    code = "whisper_model_disk_full"
                else:
                    code = "whisper_model_download_failed"
            retry = attempt < WHISPER_DOWNLOAD_ATTEMPTS and code not in {"whisper_model_permission", "whisper_model_disk_full"}
            delay = min(2**attempt, max(0, deadline-time.monotonic())) if retry else 0
            emit("whisper_model_download_failed", level="warning", attempt=attempt, bytes_received=received,
                 bytes_total=total, failure_kind=code, exception_type=type(exc).__name__, error=str(exc),
                 elapsed_sec=round(time.monotonic()-started, 2), will_retry=retry,
                 http_status=getattr(exc, "code", None), errno=getattr(cause, "errno", None),
                 retry_delay_sec=delay, root_exception_type=type(cause).__name__)
            _check_model_wait(cancel, deadline)
            if not retry:
                raise WhisperModelError(code, f"Whisper download failed: {exc}") from exc
            if cancel.wait(delay):
                raise CancelledError()
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass


def _load_model_worker(size, device, cancel, emit, deadline, *, local_only=False):
    import whisper
    if size not in whisper._MODELS:
        raise WhisperModelError("whisper_model_unknown", f"Unsupported Whisper model: {size}")
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home()/".cache")/"whisper"
    checkpoint = _ensure_model_checkpoint(whisper._MODELS[size], cache, cancel, emit, deadline,
                                          **({"local_only": True} if local_only else {}))
    _check_model_wait(cancel, deadline)
    emit("whisper_model_initializing", checkpoint_bytes=checkpoint.stat().st_size, device=device)
    # Loading a verified path bypasses Whisper's console-only downloader.
    model = whisper.load_model(str(checkpoint), device=device)
    # Preserve official alignment heads used by word timestamps.
    heads = whisper._ALIGNMENT_HEADS.get(size)
    if heads is not None:
        model.set_alignment_heads(heads)
    _check_model_wait(cancel, deadline)
    return model


def get_whisper_model(size: str, *, cancel_event=None, event_cb=None, local_only=False):
    """Cancellable caller; at most one model worker, even after timeout/cancel."""
    deadline = time.monotonic() + WHISPER_LOAD_TIMEOUT
    stop = threading.Event()
    updates = queue.SimpleQueue()
    result = []
    done = threading.Event()

    def notify(event, **details):
        if event_cb:
            event_cb(event, model=size, **details)

    def check():
        if cancel_event is not None and cancel_event.is_set():
            stop.set()
            raise CancelledError()
        _check_model_wait(stop, deadline)

    acquired = False
    started = False
    device = "unknown"
    try:
        # Lock acquisition must also respect cancellation. CUDA detection and
        # native model initialization are both inside the isolated worker.
        notify("whisper_model_preparation_started", timeout_sec=WHISPER_LOAD_TIMEOUT)
        while not acquired:
            check()
            acquired = _whisper_lock.acquire(timeout=0.1)

        def run():
            try:
                selected = "cuda" if is_cuda_available() else "cpu"
                key = (size, selected)
                _check_model_wait(stop, deadline)
                if key in _whisper_cache:
                    updates.put(("whisper_model_memory_hit", {"device": selected}))
                    model = _whisper_cache[key]
                else:
                    model = _load_model_worker(size, selected, stop,
                        lambda e, **d: updates.put((e, d)), deadline,
                        **({"local_only": True} if local_only else {}))
                    _check_model_wait(stop, deadline)
                    _whisper_cache[key] = model
                result.append((model, None, selected))
            except BaseException as exc:
                result.append((None, exc, "unknown"))
            finally:
                _whisper_lock.release()
                done.set()

        thread = threading.Thread(target=run, daemon=True, name="whisper-model-preparation")
        thread.start()
        started = True
        while True:
            check()
            while True:
                try:
                    event, details = updates.get_nowait()
                except queue.Empty:
                    break
                notify(event, **details)
            if done.wait(0.1):
                # Drain events emitted just before the worker completed.
                while not updates.empty():
                    event, details = updates.get_nowait()
                    notify(event, **details)
                check()
                model, error, device = result[0]
                if error is not None:
                    raise error
                notify("whisper_model_ready", device=device)
                return model
    except CancelledError:
        stop.set()
        notify("whisper_model_cancelled", level="warning", worker_still_running=started and not done.is_set())
        raise
    except Exception as exc:
        stop.set()
        notify("whisper_model_preparation_failed", level="error",
               failure_kind=getattr(exc, "diagnostic_code", "whisper_model_initialization"),
               exception_type=type(exc).__name__, error=str(exc), worker_still_running=started and not done.is_set())
        raise
    finally:
        if acquired and not started:
            _whisper_lock.release()



WHISPER_SAMPLE_RATE = 16_000
WHISPER_CANCEL_CHUNK_SECONDS = 30.0
WHISPER_BOUNDARY_CONTEXT_SEC = 2.0


def _load_whisper_audio(audio_path: str):
    """Match Whisper's mono 16 kHz PCM decoder without relying on system PATH."""
    import numpy as np
    from videotranslator.media.process import find_ffmpeg
    from videotranslator.core.process_flags import no_console_creationflags

    if not os.path.isfile(audio_path):
        raise FileNotFoundError(f"Исходное аудио для Whisper не найдено: {audio_path}")
    ffmpeg = os.path.abspath(find_ffmpeg())
    cmd = [
        ffmpeg, "-nostdin", "-threads", "0", "-i", os.fspath(audio_path),
        "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le",
        "-ar", str(WHISPER_SAMPLE_RATE), "-",
    ]
    try:
        completed = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, check=True, timeout=600,
            creationflags=no_console_creationflags(),
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Не удалось запустить FFmpeg для Whisper: {ffmpeg}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", "replace")[-2000:]
        raise RuntimeError(f"FFmpeg не смог декодировать аудио для Whisper (код {exc.returncode}): {detail}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Превышено время декодирования аудио для Whisper") from exc
    if not completed.stdout or len(completed.stdout) % 2:
        raise RuntimeError("FFmpeg вернул пустой или неполный PCM-поток для Whisper")
    return np.frombuffer(completed.stdout, dtype="<i2").astype(np.float32) / 32768.0


def looks_like_russian_text(text: str, *, min_cyrillic_letters: int = 6, min_ratio: float = 0.45) -> bool:
    """Guard destructive Russian passthrough against an isolated language mis-detection."""
    letters = [char.lower() for char in str(text or "") if char.isalpha()]
    if not letters:
        return False
    cyrillic = sum(("а" <= char <= "я") or char == "ё" for char in letters)
    return cyrillic >= int(min_cyrillic_letters) and (cyrillic / len(letters)) >= float(min_ratio)


def _whisper_chunk_bounds(audio, chunk_samples, context_samples):
    """Choose a quiet core boundary when possible; decode both sides as context."""
    count = len(audio)
    boundaries = [0]
    if context_samples:
        import numpy as np
        half = WHISPER_SAMPLE_RATE // 100
        for nominal in range(chunk_samples, count, chunk_samples):
            radius = min(WHISPER_SAMPLE_RATE, chunk_samples // 5)
            if nominal+radius >= count:
                boundaries.append(nominal)
                continue
            levels = []
            for pos in range(nominal-radius, nominal+radius+1, 2*half):
                a = np.asarray(audio[pos-half:pos+half], dtype=np.float32)
                levels.append((pos,float(np.sqrt(np.mean(a*a)))))
            typical = float(np.median([v for _,v in levels])) if levels else 0
            quiet = [pos for pos,rms in levels if rms <= min(.008,typical*.35)]
            boundaries.append(min(quiet,key=lambda pos:abs(pos-nominal)) if quiet else nominal)
    else:
        boundaries.extend(range(chunk_samples,count,chunk_samples))
    boundaries.append(count)
    return [(lo,hi,max(0,lo-context_samples),min(count,hi+context_samples))
            for lo,hi in zip(boundaries,boundaries[1:]) if hi>lo]


def _whisper_has_word_times(result):
    segments = result.get("segments") or []
    if not segments:
        return not str(result.get("text") or "").strip()
    for segment in segments:
        if not str(segment.get("text") or "").strip():
            continue
        words = segment.get("words") or []
        if not words:
            return False
        for word in words:
            try:
                lo,hi=float(word["start"]),float(word["end"])
                if not (math.isfinite(lo) and math.isfinite(hi) and 0<=lo<=hi):
                    return False
                if not isinstance(word.get("word"),str):
                    return False
            except (TypeError,ValueError,KeyError):
                return False
    return True


def _whisper_core_segments(result, offset, core_start, core_end, last_core, previous_words):
    """Assign words to a core by midpoint; deduplicate only matching text/time."""
    retained=[]
    removed=duplicates=0
    for raw in result.get("segments") or []:
        words=[]
        raw_words=raw.get("words") or []
        for original in raw_words:
            w=dict(original)
            lo,hi=float(w["start"])+offset,float(w["end"])+offset
            mid=(lo+hi)/2
            if mid<core_start or mid>core_end or (mid==core_end and not last_core):
                removed+=1
                continue
            token=re.sub(r"[^\w]+","",w["word"].casefold())
            if token and mid-core_start<1.0 and any(
                token==re.sub(r"[^\w]+","",str(old.get("word","")).casefold())
                and min(hi,old["end"])-max(lo,old["start"])>.04 for old in previous_words
            ):
                duplicates+=1
                continue
            w["start"],w["end"]=lo,hi
            words.append(w)
        if not words:
            continue
        segment=dict(raw)
        segment["words"]=words
        segment["start"],segment["end"]=words[0]["start"],words[-1]["end"]
        segment["text"]=("".join(w["word"] for w in words).strip()
                         if len(words)!=len(raw_words) else str(raw.get("text") or "").strip())
        if segment["text"]:
            retained.append(segment)
    return retained,removed,duplicates


def transcribe_video(
    model,
    audio_path: str,
    *,
    use_cuda: bool,
    initial_prompt: str | None = None,
    cancel_event=None,
    chunk_seconds: float = WHISPER_CANCEL_CHUNK_SECONDS,
    stop_after_detected_languages=None,
    event_cb=None,
) -> tuple[dict, dict]:
    """Transcribe with timing safeguards and bounded cancellation latency.

    Without a cancellation event this keeps the historical single-call behavior.
    Runtime video processing supplies the event, so real audio is decoded once and
    passed to Whisper in bounded chunks. Cancellation is checked between chunks;
    segment/word timestamps are shifted back to the original media timeline.
    """
    options = {
        # CUDA FP16 produced non-finite logits on a GTX 1660 SUPER. FP32 fixes
        # the same audio without moving the model off CUDA or retrying a file.
        "fp16": False,
        "verbose": False,
        "language": None,
        "task": "transcribe",
        "condition_on_previous_text": True,
    }
    enhanced = []
    prompt = str(initial_prompt or "").strip()
    if prompt:
        options["initial_prompt"] = prompt
        enhanced.append("initial_prompt")
        options["carry_initial_prompt"] = True
        enhanced.append("carry_initial_prompt")
    if WHISPER_WORD_TIMESTAMPS:
        options["word_timestamps"] = True
        enhanced.append("word_timestamps")
        threshold = float(WHISPER_HALLUCINATION_SILENCE_THRESHOLD_SEC)
        if threshold > 0:
            options["hallucination_silence_threshold"] = threshold
            enhanced.append("hallucination_silence_threshold")

    disabled = []
    boundary_context = 0.0
    boundary_stats = {"context_words_removed": 0, "seam_duplicates_removed": 0,
                      "word_time_fallback_chunks": 0, "quiet_boundaries": 0}

    def report(event, **details):
        if event_cb:
            try:
                event_cb(event, **details)
            except Exception:
                pass

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()

    def call_transcribe(audio):
        while True:
            try:
                return model.transcribe(audio, **options)
            except TypeError as exc:
                message = str(exc)
                if "unexpected keyword argument" not in message:
                    raise
                match = re.search(r"""unexpected keyword argument ['"]([^'"]+)['"]""", message)
                unsupported = match.group(1) if match else None
                if unsupported not in options or unsupported not in enhanced:
                    raise
                options.pop(unsupported, None)
                disabled.append(unsupported)
                if unsupported == "initial_prompt" and "carry_initial_prompt" in options:
                    options.pop("carry_initial_prompt", None)
                    disabled.append("carry_initial_prompt")
                if unsupported == "word_timestamps" and "hallucination_silence_threshold" in options:
                    options.pop("hallucination_silence_threshold", None)
                    disabled.append("hallucination_silence_threshold")

    def features(*, chunked: bool, chunks_processed: int = 1, early_language_stop: bool = False):
        return {
            "precision": "float32",
            "fp16": bool(options["fp16"]),
            "word_timestamps": bool(options.get("word_timestamps")),
            "hallucination_silence_threshold_sec": options.get("hallucination_silence_threshold"),
            "initial_prompt_used": bool(options.get("initial_prompt")),
            "initial_prompt_chars": len(str(options.get("initial_prompt") or "")),
            "carry_initial_prompt": bool(options.get("carry_initial_prompt")),
            "compat_disabled": tuple(disabled),
            "cancellable_chunks": bool(chunked),
            "chunk_seconds": float(chunk_seconds) if chunked else None,
            "chunks_processed": int(chunks_processed),
            "early_language_stop": bool(early_language_stop),
            "boundary_context_sec": boundary_context,
            **boundary_stats,
        }

    check_cancel()
    # Unit/compatibility callers often provide a synthetic path. Keep their old
    # one-call contract; production always has the extracted WAV on disk.
    if cancel_event is None or not os.path.isfile(audio_path):
        # A real path always uses our explicit decoder, including direct callers.
        # Keep synthetic-path compatibility for existing mock-based callers.
        audio = _load_whisper_audio(audio_path) if os.path.isfile(audio_path) else audio_path
        result = call_transcribe(audio)
        check_cancel()
        return result, features(chunked=False)

    audio = _load_whisper_audio(audio_path)
    check_cancel()
    sample_count = len(audio)
    chunk_samples = max(1, int(max(1.0, float(chunk_seconds)) * WHISPER_SAMPLE_RATE))
    boundary_context = WHISPER_BOUNDARY_CONTEXT_SEC if chunk_seconds >= 10 and sample_count > chunk_samples else 0.0
    bounds = _whisper_chunk_bounds(audio, chunk_samples, int(boundary_context * WHISPER_SAMPLE_RATE))
    boundary_stats["quiet_boundaries"] = sum(lo != i*chunk_samples for i,(lo,_,_,_) in enumerate(bounds))
    stop_languages = {
        str(value or "").lower().split("-")[0]
        for value in (stop_after_detected_languages or ())
        if str(value or "").strip()
    }

    merged_segments = []
    text_parts = []
    detected_language = ""
    processed_chunks = 0
    early_language_stop = False
    sampled = {}
    mixed_source = False
    # Short synthetic/legacy callers can still opt into the original early stop.
    verify_russian = "ru" in stop_languages and sample_count > WHISPER_SAMPLE_RATE * 30

    for chunk_index, (sample_start, sample_end, decode_start, decode_end) in enumerate(bounds):
        check_cancel()
        chunk = audio[decode_start:decode_end]
        if detected_language:
            options["language"] = detected_language

        if mixed_source:
            options["language"] = None
        chunk_result = sampled.pop(chunk_index, None)
        if chunk_result is None:
            chunk_result = call_transcribe(chunk)
        processed_chunks += 1
        check_cancel()
        use_context = bool(boundary_context and (decode_start != sample_start or decode_end != sample_end))
        if use_context and not _whisper_has_word_times(chunk_result):
            chunk_result = call_transcribe(audio[sample_start:sample_end])
            check_cancel()
            use_context = False
            boundary_stats["word_time_fallback_chunks"] += 1
            report("whisper_boundary_fallback", level="warning", stage="asr",
                   chunk=chunk_index+1, core_start_sec=sample_start/WHISPER_SAMPLE_RATE,
                   core_end_sec=sample_end/WHISPER_SAMPLE_RATE,
                   message="Нет точных меток слов; повторён фрагмент без перекрытия.")

        chunk_text = str(chunk_result.get("text") or "").strip()
        candidate_language = str(chunk_result.get("language") or "").lower().split("-")[0]
        if not detected_language and chunk_text and candidate_language:
            detected_language = candidate_language

        offset = sample_start / float(WHISPER_SAMPLE_RATE)
        chunk_segments = list(chunk_result.get("segments") or [])
        if use_context:
            seam = sample_start / WHISPER_SAMPLE_RATE
            previous_words = [w for seg in merged_segments[-6:] for w in seg.get("words", [])
                              if isinstance(w, dict) and isinstance(w.get("start"), (int, float))
                              and isinstance(w.get("end"), (int, float)) and w["end"] >= seam-1.0]
            chunk_segments, removed, duplicates = _whisper_core_segments(
                chunk_result, decode_start/WHISPER_SAMPLE_RATE, seam, sample_end/WHISPER_SAMPLE_RATE,
                sample_end == sample_count, previous_words)
            boundary_stats["context_words_removed"] += removed
            boundary_stats["seam_duplicates_removed"] += duplicates
            chunk_text = " ".join(str(seg.get("text") or "") for seg in chunk_segments).strip()
            offset = 0.0
        for raw_segment in chunk_segments:
            segment = dict(raw_segment)
            if candidate_language:
                segment["_language"] = candidate_language
            for key in ("start", "end"):
                try:
                    segment[key] = float(segment.get(key, 0.0)) + offset
                except (TypeError, ValueError):
                    pass
            words = []
            for raw_word in segment.get("words") or []:
                if not isinstance(raw_word, dict):
                    words.append(raw_word)
                    continue
                word = dict(raw_word)
                for key in ("start", "end"):
                    try:
                        word[key] = float(word.get(key, 0.0)) + offset
                    except (TypeError, ValueError):
                        pass
                words.append(word)
            if words:
                segment["words"] = words
            segment["id"] = len(merged_segments)
            merged_segments.append(segment)

        if chunk_text:
            text_parts.append(chunk_text)
        report("whisper_chunk_quality", stage="asr", chunk=chunk_index+1, chunks_total=len(bounds),
               core_start_sec=sample_start/WHISPER_SAMPLE_RATE, core_end_sec=sample_end/WHISPER_SAMPLE_RATE,
               decode_start_sec=decode_start/WHISPER_SAMPLE_RATE, decode_end_sec=decode_end/WHISPER_SAMPLE_RATE,
               context_used=use_context, language=candidate_language, text_length=len(chunk_text),
               **summarize_transcription_quality(chunk_segments))

        if (
            detected_language
            and detected_language in stop_languages
            and chunk_text
            and chunk_segments
            and (detected_language != "ru" or looks_like_russian_text(chunk_text))
        ):
            if verify_russian:
                # Probe actual speech independently. Never force Russian on the samples.
                last = len(bounds)-1
                probes = sorted({last // 2, max(0, last - 1), last} - set(range(processed_chunks)))
                confirmed = bool(probes)
                other = ""
                for pos in probes:
                    check_cancel()
                    _, _, probe_lo, probe_hi = bounds[pos]
                    options["language"] = None
                    probe = call_transcribe(audio[probe_lo:probe_hi])
                    check_cancel()
                    sampled[pos] = probe
                    code = str(probe.get("language") or "").lower().split("-")[0]
                    phrase = str(probe.get("text") or "").strip()
                    if code != "ru" or not looks_like_russian_text(phrase) or not probe.get("segments"):
                        confirmed = False
                        if code and code != "ru" and phrase:
                            other = other or code
                if not confirmed:
                    mixed_source = True
                    detected_language = other or "ru"
                    stop_languages.clear()
                    continue
            early_language_stop = True
            break

    if mixed_source and detected_language == "ru":
        detected_language = next((s["_language"] for s in merged_segments
                                  if s.get("_language") and s["_language"] != "ru"
                                  and str(s.get("text") or "").strip()), "ru")
    result = {
        "text": " ".join(text_parts).strip(),
        "language": detected_language or str(options.get("language") or ""),
        "segments": merged_segments,
    }
    if mixed_source and detected_language == "ru":
        result["uncertain_language"] = True
    return result, features(
        chunked=True,
        chunks_processed=processed_chunks,
        early_language_stop=early_language_stop,
    )

def summarize_transcription_quality(segments: list[dict] | None) -> dict:
    """Return bounded ASR quality telemetry without discarding recognized speech."""
    from videotranslator.diagnostics.quality import MAX_SPANS, span
    segments = list(segments or [])
    low_logprob = 0
    high_compression = 0
    high_no_speech = 0
    temperature_fallback = 0
    word_timed = 0
    suspicious_segments = 0
    normalized_texts = []
    review = []
    review_total = 0

    for index, segment in enumerate(segments, 1):
        segment_suspicious = False
        low_confidence = False
        try:
            if float(segment.get("avg_logprob")) < -0.9:
                low_logprob += 1
                low_confidence = True
                segment_suspicious = True
        except (TypeError, ValueError):
            pass
        try:
            if float(segment.get("compression_ratio")) > 2.4:
                high_compression += 1
                segment_suspicious = True
        except (TypeError, ValueError):
            pass
        try:
            if float(segment.get("no_speech_prob")) > 0.6:
                high_no_speech += 1
        except (TypeError, ValueError):
            pass
        try:
            if float(segment.get("temperature")) > 0.5:
                temperature_fallback += 1
        except (TypeError, ValueError):
            pass
        if segment.get("words"):
            word_timed += 1
        if segment_suspicious:
            suspicious_segments += 1
        normalized = " ".join(re.findall(r"\w+", str(segment.get("text") or "").lower(), flags=re.UNICODE))
        repeat = bool(normalized and normalized_texts and normalized == normalized_texts[-1])
        if segment_suspicious or repeat:
            review_total += 1
            if len(review) < MAX_SPANS:
                reason = "asr_low_confidence" if low_confidence else ("asr_repeat" if repeat else "asr_compression")
                review.append(span(reason, index, segment))
        normalized_texts.append(normalized)

    repeated_adjacent = 0
    longest_repeat_run = 0
    run = 0
    previous = None
    for text in normalized_texts:
        if text and text == previous:
            run += 1
            repeated_adjacent += 1
        else:
            run = 1 if text else 0
        longest_repeat_run = max(longest_repeat_run, run)
        previous = text if text else None

    total = len(segments)
    return {
        "segments": total,
        "word_timed_segments": word_timed,
        "low_logprob_segments": low_logprob,
        "review_spans": review, "review_total": review_total, "review_omitted": review_total-len(review),
        "high_compression_segments": high_compression,
        "high_no_speech_segments": high_no_speech,
        "temperature_fallback_segments": temperature_fallback,
        "repeated_adjacent_segments": repeated_adjacent,
        "longest_repeat_run": longest_repeat_run,
        "suspicious_ratio": round(suspicious_segments / total, 4) if total else 0.0,
    }
