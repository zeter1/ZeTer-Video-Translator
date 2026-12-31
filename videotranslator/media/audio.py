"""Owner module for: get_audio_duration, build_atempo_filter, ffmpeg_has_filter, ffmpeg_has_encoder, calc_final_encode_timeout...."""

from __future__ import annotations

from videotranslator.core.compat_bridge import call_legacy_override

import os
import re
import shutil
import wave
from videotranslator.config import FINAL_ENCODE_MAX_TIMEOUT, FINAL_ENCODE_MIN_TIMEOUT, HEAVY_PAUSE_SYNC_COUNT, MASTER_TRUE_PEAK, MAX_EMERGENCY_TEMPO, MIN_TEMPO, SAMPLE_RATE, VOICE_LIMIT, normalize_audio_settings
from videotranslator.core.cancel import CancelledError
from videotranslator.core.diagnostics import compact_exception
from videotranslator.media.process import run_subprocess as _legacy_run_subprocess


def run_subprocess(*args, **kwargs):
    return call_legacy_override('run_subprocess', _legacy_run_subprocess, *args, **kwargs)


def get_audio_duration(ffprobe: str, path: str, log=None) -> float:
    """Возвращает длительность аудио; WAV читается напрямую без отдельного ffprobe-процесса."""
    if str(path or "").lower().endswith(".wav"):
        try:
            with wave.open(path, "rb") as wav_file:
                frame_rate = wav_file.getframerate()
                if frame_rate > 0:
                    return float(wav_file.getnframes()) / float(frame_rate)
        except (OSError, EOFError, wave.Error) as exc:
            if log:
                log(f"      ⚠️ WAV-заголовок не прочитан, используется ffprobe: {compact_exception(exc)}")

    if ffprobe:
        try:
            cmd = [
                ffprobe, "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ]
            result = run_subprocess(cmd, timeout=15, log=log)
            if result.returncode == 0 and result.stdout.strip():
                return float(result.stdout.strip())
            if log and result.stderr:
                log(f"      ⚠️ ffprobe не смог прочитать длительность: {result.stderr[-250:].strip()}")
        except Exception as exc:
            if log:
                log(f"      ⚠️ ffprobe fallback: {exc}")

    try:
        from moviepy.editor import AudioFileClip
        clip = None
        try:
            clip = AudioFileClip(path)
            return float(clip.duration or 0.0)
        finally:
            if clip:
                clip.close()
    except Exception as exc:
        if log:
            log(f"      ⚠️ moviepy не смог прочитать длительность {os.path.basename(path)}: {exc}")
        return 0.0


def build_atempo_filter(speed: float) -> str:
    """ffmpeg atempo сохраняет pitch, но принимает 0.5–2.0 за один фильтр."""
    speed = max(0.25, min(8.0, float(speed or 1.0)))
    filters = []

    while speed > 2.0:
        filters.append("atempo=2.00000")
        speed /= 2.0

    while speed < 0.5:
        filters.append("atempo=0.50000")
        speed /= 0.5

    filters.append(f"atempo={speed:.5f}")
    return ",".join(filters)


def ffmpeg_has_filter(ffmpeg: str, filter_name: str, log=None) -> bool:
    """Проверяет, есть ли в сборке ffmpeg нужный аудиофильтр."""
    cache = getattr(ffmpeg_has_filter, "_cache", {})
    key = (ffmpeg, filter_name)
    if key in cache:
        return cache[key]

    try:
        result = run_subprocess([ffmpeg, "-hide_banner", "-filters"], timeout=20, log=log)
        ok = result.returncode == 0 and re.search(rf"\b{re.escape(filter_name)}\b", result.stdout or "") is not None
    except Exception:
        ok = False

    cache[key] = ok
    setattr(ffmpeg_has_filter, "_cache", cache)
    return ok


def build_original_voice_mix_tail(original_label: str, voice_label: str, *,
                                  output_label: str = "[aout]", duck_original: bool = False,
                                  label_prefix: str = "vtduck") -> str:
    """Build the final original+voice mix, optionally ducking background under speech.

    ``sidechaincompress`` processes the original (main input) from the translated
    voice (sidechain).  The voice is split because one filter output pad cannot be
    consumed twice.  The non-ducking branch intentionally mirrors the historical
    ``amix`` graph for compatibility with minimal FFmpeg builds.
    """
    if not duck_original:
        return (
            f"{original_label}{voice_label}"
            "amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95{output_label}"
        )

    prefix = re.sub(r"[^A-Za-z0-9_]", "_", str(label_prefix or "vtduck"))
    sidechain = f"[{prefix}_sc]"
    voice_mix = f"[{prefix}_voice]"
    ducked = f"[{prefix}_orig]"
    return (
        f"{voice_label}asplit=2{sidechain}{voice_mix};"
        f"{original_label}{sidechain}"
        "sidechaincompress=threshold=0.035:ratio=6:attack=12:release=250:knee=4:detection=rms"
        f"{ducked};"
        f"{ducked}{voice_mix}"
        "amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
        f"alimiter=limit=0.95{output_label}"
    )


def ffmpeg_has_encoder(ffmpeg: str, encoder_name: str, log=None) -> bool:
    """Проверяет, есть ли в сборке ffmpeg нужный видеокодер."""
    cache = getattr(ffmpeg_has_encoder, "_cache", {})
    if ffmpeg in cache:
        return encoder_name in cache[ffmpeg]

    try:
        result = run_subprocess([ffmpeg, "-hide_banner", "-encoders"], timeout=20, log=log)
        if result.returncode != 0:
            return False
        encoders = set(re.findall(r"^\s*[VAS][A-Z.]{5}\s+([A-Za-z0-9_-]+)\s", result.stdout or "", re.MULTILINE))
        if not encoders:
            return False
    except CancelledError:
        raise
    except Exception:
        return False

    cache[ffmpeg] = encoders
    setattr(ffmpeg_has_encoder, "_cache", cache)
    return encoder_name in encoders


def calc_final_encode_timeout(final_dur: float, pause_count: int = 0) -> int:
    """
    Динамический лимит для финальной сборки.
    Для 2–3-часовых видео с сотнями стоп-кадров один час часто недостаточен,
    поэтому лимит зависит от длительности результата и сложности pause-sync.
    """
    duration = max(0.0, float(final_dur or 0.0))
    pauses = max(0, int(pause_count or 0))
    timeout = int(duration * 2.2 + pauses * 3 + 900)
    timeout = max(FINAL_ENCODE_MIN_TIMEOUT, timeout)
    return min(FINAL_ENCODE_MAX_TIMEOUT, timeout)


def calc_audio_work_timeout(duration: float, min_timeout: int = 360,
                            factor: float = 0.75, extra: int = 240) -> int:
    """Динамический лимит для ffmpeg-операций над аудио длинных роликов."""
    duration = max(0.0, float(duration or 0.0))
    timeout = int(duration * factor + extra)
    return min(FINAL_ENCODE_MAX_TIMEOUT, max(int(min_timeout), timeout))


def final_video_encoder_attempts(ffmpeg: str, pause_count: int, final_dur: float, log=None,
                                 diagnostic=None) -> list[tuple[str, list[str]]]:
    """
    Возвращает список кодеров от быстрого к запасному.
    На тяжёлом Pause Sync сначала пробуем аппаратный H.264, затем быстрый x264.
    """
    heavy = int(pause_count or 0) >= HEAVY_PAUSE_SYNC_COUNT or float(final_dur or 0.0) >= 3600
    attempts: list[tuple[str, list[str]]] = []

    if heavy:
        nvenc_available = ffmpeg_has_encoder(ffmpeg, "h264_nvenc", log=log)
        if diagnostic:
            diagnostic("video_encoder_candidate", message="Проверен аппаратный кодер.",
                       encoder_name="NVIDIA NVENC H.264", codec="h264_nvenc",
                       hardware=True, available=nvenc_available)
        if nvenc_available:
            attempts.append((
                "NVIDIA NVENC H.264",
                ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "21", "-b:v", "0", "-pix_fmt", "yuv420p"],
            ))
        amf_available = ffmpeg_has_encoder(ffmpeg, "h264_amf", log=log)
        if diagnostic:
            diagnostic("video_encoder_candidate", message="Проверен аппаратный кодер.",
                       encoder_name="AMD AMF H.264", codec="h264_amf",
                       hardware=True, available=amf_available)
        if amf_available:
            attempts.append((
                "AMD AMF H.264",
                ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22", "-pix_fmt", "yuv420p"],
            ))
        qsv_available = ffmpeg_has_encoder(ffmpeg, "h264_qsv", log=log)
        if diagnostic:
            diagnostic("video_encoder_candidate", message="Проверен аппаратный кодер.",
                       encoder_name="Intel Quick Sync H.264", codec="h264_qsv",
                       hardware=True, available=qsv_available)
        if qsv_available:
            attempts.append((
                "Intel Quick Sync H.264",
                ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "23", "-pix_fmt", "yuv420p"],
            ))
        attempts.extend([
            ("libx264 veryfast", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]),
            ("libx264 ultrafast", ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p"]),
        ])
    else:
        attempts.append(("libx264 quality", ["-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p"]))

    attempts.append(("MPEG-4 fallback", ["-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p"]))
    if diagnostic:
        diagnostic(
            "video_encoder_plan",
            message="Сформирован порядок попыток видеокодирования.",
            heavy_pause_sync=heavy,
            attempts=[name for name, _args in attempts],
        )
    return attempts


def ffmpeg_audio_ok(path: str, min_size: int = 200) -> bool:
    return bool(path and os.path.exists(path) and os.path.getsize(path) > min_size)


def polish_tts_audio(ffmpeg: str, src: str, dst: str, log=None, cancel_event=None,
                     timeout: int = 90, audio_settings: dict | None = None) -> bool:
    """
    Приводит TTS-сегмент к единому WAV-формату и мягко чистит служебные артефакты.
    Важно: не вырезаем агрессивно внутренние паузы, чтобы речь не звучала рвано.
    """
    settings = normalize_audio_settings(audio_settings)
    filter_parts = [
        "aresample={}".format(SAMPLE_RATE),
        "aformat=sample_fmts=fltp:channel_layouts=stereo",
    ]
    # Apply the chosen EQ and noise reduction once, at final mastering.
    filter_parts.append("alimiter=limit={:.2f}".format(VOICE_LIMIT))
    filters = ",".join(filter_parts)
    cmd = [
        ffmpeg, "-y", "-i", src,
        "-af", filters,
        "-ar", str(SAMPLE_RATE),
        "-ac", "2",
        "-vn", dst,
    ]
    try:
        result = run_subprocess(cmd, timeout=timeout, log=log, cancel_event=cancel_event)
        ok = result.returncode == 0 and ffmpeg_audio_ok(dst)
        if not ok and log:
            log(f"      ⚠️ Ошибка подготовки TTS: {(result.stderr or '')[-350:].strip()}")
        return ok
    except CancelledError:
        raise
    except Exception as exc:
        if log:
            log(f"      ⚠️ Исключение при подготовке TTS: {exc}")
        return False


def time_stretch_audio(ffmpeg: str, src: str, dst: str, tempo: float, log=None,
                       cancel_event=None, timeout: int = 120) -> tuple[bool, str]:
    """
    Меняет tempo без изменения pitch.
    Сначала пробуем Rubber Band, если он есть в ffmpeg: обычно он чище на речи.
    Если фильтра нет или он упал — fallback на atempo, который тоже сохраняет pitch.
    """
    tempo = max(MIN_TEMPO, min(MAX_EMERGENCY_TEMPO, float(tempo or 1.0)))
    if abs(tempo - 1.0) < 0.015:
        try:
            shutil.copyfile(src, dst)
            return ffmpeg_audio_ok(dst), "copy"
        except Exception as exc:
            if log:
                log(f"      ⚠️ Не удалось скопировать аудио без tempo: {exc}")
            return False, "copy"

    common_tail = (
        f"aresample={SAMPLE_RATE},"
        "aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"alimiter=limit={VOICE_LIMIT:.2f}"
    )

    candidates = []
    if ffmpeg_has_filter(ffmpeg, "rubberband", log=log):
        candidates.append((
            "rubberband",
            f"aresample={SAMPLE_RATE},rubberband=tempo={tempo:.5f}:pitch=1.00000:formant=preserved:pitchq=consistency,{common_tail}",
        ))

    candidates.append(("atempo", f"{build_atempo_filter(tempo)},{common_tail}"))

    for method, filters in candidates:
        cmd = [
            ffmpeg, "-y", "-i", src,
            "-af", filters,
            "-ar", str(SAMPLE_RATE),
            "-ac", "2",
            "-vn", dst,
        ]
        try:
            result = run_subprocess(cmd, timeout=timeout, log=log, cancel_event=cancel_event)
            ok = result.returncode == 0 and ffmpeg_audio_ok(dst)
            if ok:
                return True, method
            if log:
                log(f"      ⚠️ {method} tempo ошибка: {(result.stderr or '')[-300:].strip()}")
        except CancelledError:
            raise
        except Exception as exc:
            if log:
                log(f"      ⚠️ {method} tempo исключение: {exc}")

    return False, "failed"


def sample_voice_audio_metrics(path):
    """Bounded PCM sample measurements; spectral centroid is not a timbre score."""
    try:
        import numpy as np
        with wave.open(os.fspath(path), "rb") as source:
            rate, count, channels = source.getframerate(), source.getnframes(), source.getnchannels()
            if source.getsampwidth() != 2 or rate <= 0 or count <= 0 or channels <= 0:
                return {}
            n = min(count, max(1, rate//8))
            rms, peaks, centroids = [], [], []
            for pos in sorted({0, max(0, (count-n)//2), max(0, count-n)}):
                source.setpos(pos)
                data = np.frombuffer(source.readframes(n), dtype="<i2").astype(np.float32)/32768
                if data.size < channels or data.size % channels:
                    continue
                mono = data.reshape(-1, channels).mean(axis=1)
                power = float(np.sqrt(np.mean(mono*mono)))
                peaks.append(float(np.max(np.abs(data))))
                if power < .003:
                    continue
                rms.append(power)
                spectrum = np.abs(np.fft.rfft(mono * np.hanning(len(mono))))
                total = float(spectrum.sum())
                if total > 0:
                    centroids.append(float(np.dot(spectrum, np.fft.rfftfreq(len(mono), 1/rate))/total))
            if not peaks:
                return {}
            return {"sampled_peak": round(max(peaks), 4),
                    "sampled_rms_dbfs": round(20*float(np.log10(np.median(rms))), 2) if rms else None,
                    "sampled_spectral_centroid_hz": round(float(np.median(centroids)), 1) if centroids else None,
                    "sampled_non_silent_windows": len(rms)}
    except Exception:
        return {}


def speed_audio(ffmpeg: str, src: str, dst: str, speed: float, log=None) -> bool:
    """Совместимость со старым названием: tempo меняется без изменения pitch."""
    ok, _method = time_stretch_audio(ffmpeg, src, dst, speed, log=log)
    return ok


def trim_audio(ffmpeg: str, src: str, dst: str, duration: float, log=None) -> bool:
    """Крайний случай: мягко обрезает хвост, чтобы не наехать на следующую реплику."""
    duration = max(0.05, float(duration or 0.05))
    fade = min(0.10, max(0.03, duration * 0.18))
    cmd = [
        ffmpeg, "-y", "-i", src,
        "-t", f"{duration:.3f}",
        "-af", "afade=t=out:st={:.3f}:d={:.3f},alimiter=limit={:.2f}".format(
            max(0.0, duration - fade), fade, VOICE_LIMIT
        ),
        "-ar", str(SAMPLE_RATE),
        "-ac", "2",
        "-vn", dst,
    ]
    try:
        result = run_subprocess(cmd, timeout=60, log=log)
        ok = result.returncode == 0 and ffmpeg_audio_ok(dst)
        if not ok and log:
            log(f"      ⚠️ Ошибка обрезки ffmpeg: {(result.stderr or '')[-350:].strip()}")
        return ok
    except Exception as exc:
        if log:
            log(f"      ⚠️ Исключение при обрезке аудио: {exc}")
        return False


def master_voice_audio(ffmpeg: str, src: str, dst: str, log=None, cancel_event=None,
                       timeout: int = 240, audio_settings: dict | None = None) -> str:
    """Финальный мягкий мастеринг новой голосовой дорожки: ровная громкость + защита от клиппинга."""
    settings = normalize_audio_settings(audio_settings)
    filter_parts = []
    if settings["noise_reduction"] and ffmpeg_has_filter(ffmpeg, "afftdn", log=log):
        filter_parts.append("afftdn=nf=-25")
    if settings["highpass_hz"] > 0:
        filter_parts.append(f"highpass=f={settings['highpass_hz']}")
    if settings["lowpass_hz"] > 0:
        filter_parts.append(f"lowpass=f={settings['lowpass_hz']}")
    filter_parts.extend([
        f"loudnorm=I={settings['master_loudness_i']}:TP={MASTER_TRUE_PEAK}:LRA=11",
        f"volume={settings['voice_volume_pct'] / 100.0:.4f}",
        f"alimiter=limit={VOICE_LIMIT:.2f}",
    ])
    filters = ",".join(filter_parts)
    cmd = [
        ffmpeg, "-y", "-i", src,
        "-af", filters,
        "-ar", str(SAMPLE_RATE),
        "-ac", "2",
        "-vn", dst,
    ]
    try:
        result = run_subprocess(cmd, timeout=timeout, log=log, cancel_event=cancel_event)
        if result.returncode == 0 and ffmpeg_audio_ok(dst, min_size=500):
            return dst
        if log:
            log(f"      ⚠️ Мастеринг голоса пропущен: {(result.stderr or '')[-350:].strip()}")
    except CancelledError:
        raise
    except Exception as exc:
        if log:
            log(f"      ⚠️ Мастеринг голоса не сработал: {exc}")
    return src


# Neutral v1 uses integer PCM compatible with StageRecovery's wave reader.
# Store a fixed -6.02 dB scale, not a user-selected volume. Undo it exactly once.
NEUTRAL_VOICE_VERSION = 1
NEUTRAL_VOICE_STORAGE_SCALE = 0.5


def neutral_voice_gain_filter(voice_volume_pct: int) -> str:
    """Restore neutral v1 storage scale, apply user gain and limit without makeup/delay."""
    settings = normalize_audio_settings({"voice_volume_pct": voice_volume_pct})
    gain = settings["voice_volume_pct"] / 100.0 / NEUTRAL_VOICE_STORAGE_SCALE
    return f"volume={gain:.4f},alimiter=limit={VOICE_LIMIT:.2f}:level=false:latency=true"


def master_neutral_voice_audio(ffmpeg: str, src: str, dst: str, log=None,
                               cancel_event=None, timeout: int = 240,
                               audio_settings: dict | None = None) -> str:
    """Create neutral v1 PCM32 WAV before user gain, or fail without publishing it.

    This is deliberately separate from legacy gain-baked mastering. Callers must
    opt into a versioned recovery contract and compensate the storage scale.
    """
    import tempfile

    if os.path.normcase(os.path.realpath(src)) == os.path.normcase(os.path.realpath(dst)):
        raise ValueError("Neutral voice destination must differ from source")
    if os.path.exists(dst) and os.path.samefile(src, dst):
        raise ValueError("Neutral voice destination must differ from source")
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    with wave.open(str(src), "rb") as source:
        frames, rate = source.getnframes(), source.getframerate()
        if frames <= 0 or rate <= 0:
            raise ValueError("Invalid source voice WAV")
        source.setpos(frames - 1)
        if len(source.readframes(1)) != source.getsampwidth() * source.getnchannels():
            raise ValueError("Truncated source voice WAV")
        expected_frames = round(frames * SAMPLE_RATE / rate)

    settings = normalize_audio_settings(audio_settings)
    filters = []
    if settings["noise_reduction"]:
        if not ffmpeg_has_filter(ffmpeg, "afftdn", log=log):
            raise RuntimeError("Neutral voice: noise reduction filter unavailable")
        filters.append("afftdn=nf=-25")
    if settings["highpass_hz"] > 0:
        filters.append(f"highpass=f={settings['highpass_hz']}")
    if settings["lowpass_hz"] > 0:
        filters.append(f"lowpass=f={settings['lowpass_hz']}")
    filters.extend([
        f"loudnorm=I={settings['master_loudness_i']}:TP={MASTER_TRUE_PEAK}:LRA=11",
        f"volume={NEUTRAL_VOICE_STORAGE_SCALE}",
    ])
    fd, temporary = tempfile.mkstemp(prefix=".neutral-", suffix=".wav",
                                     dir=os.path.dirname(os.path.abspath(dst)))
    os.close(fd)
    try:
        result = run_subprocess([
            ffmpeg, "-y", "-i", src, "-af", ",".join(filters),
            "-ar", str(SAMPLE_RATE), "-ac", "2", "-c:a", "pcm_s32le", "-vn", temporary,
        ], timeout=timeout, log=log, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()
        if result.returncode != 0:
            raise RuntimeError(f"Neutral voice mastering failed: {(result.stderr or '')[-350:].strip()}")
        with wave.open(temporary, "rb") as output:
            out_frames = output.getnframes()
            if (output.getsampwidth() != 4 or output.getnchannels() != 2
                    or output.getframerate() != SAMPLE_RATE or out_frames <= 0
                    or abs(out_frames - expected_frames) > 2):
                raise RuntimeError("Neutral voice WAV format or duration mismatch")
            output.setpos(out_frames - 1)
            if len(output.readframes(1)) != 8:
                raise RuntimeError("Truncated neutral voice WAV")
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()
        os.replace(temporary, dst)
        return dst
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
