"""Persistent, validated checkpoints for completed ASR and voice timeline stages."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import wave

from videotranslator.config import voice_artifact_version as _voice_artifact_version
from videotranslator.core.cancel import CancelledError
from videotranslator.core.io import read_json_file

# Admission limits, not a destructive eviction policy. Keep completed stages
# until their job succeeds, even when an interrupted job is old.
MAX_STAGE_RECOVERY_BYTES = 32 * 1024 ** 3
MIN_STAGE_RECOVERY_FREE_BYTES = 1024 ** 3


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _identity(path):
    stat = path.stat()
    return [os.path.normcase(str(path.resolve())), stat.st_size, stat.st_mtime_ns,
            stat.st_dev, stat.st_ino]


def _check_recovery_entry(path, *, directory=False):
    """Check trusted recovery paths without following aliases or shared files."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise OSError("Recovery: unexpected link or reparse point")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise OSError("Recovery: expected directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("Recovery: expected exclusively owned regular file")


def _valid_asr(result):
    if not isinstance(result, dict) or not str(result.get("text") or "").strip():
        return False
    if not isinstance(result.get("language"), str) or not result["language"]:
        return False
    segments = result.get("segments")
    if not isinstance(segments, list) or not segments:
        return False
    for seg in segments:
        if not isinstance(seg, dict) or not isinstance(seg.get("text"), str):
            return False
        start, end = float(seg["start"]), float(seg["end"])
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end < start:
            return False
    return True


_VOICE_ARTIFACT_VERSION_KEY = "voice_artifact_version"


def build_audio_recovery_settings(voice, target, audio_settings, video_duration,
                                  translated, *, neutral_version=None):
    """Keep legacy key identity; neutral v1 excludes only post-master mix controls."""
    settings = {"voice": voice, "target": target,
                "audio_settings": audio_settings, "video_duration": video_duration,
                "translated": translated}
    if neutral_version is not None:
        settings[_VOICE_ARTIFACT_VERSION_KEY] = neutral_version
        _voice_artifact_version(settings)
        settings["audio_settings"] = {
            key: value for key, value in audio_settings.items()
            if key not in ("voice_volume_pct", "duck_original")
        }
    return settings


def _check_audio(path, duration, *, neutral_version=None):
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("invalid timeline duration")
    with wave.open(str(path), "rb") as wav:
        frames, rate = wav.getnframes(), wav.getframerate()
        if neutral_version == 1 and (wav.getsampwidth(), wav.getnchannels(), rate) != (4, 2, 44100):
            raise ValueError("neutral voice v1 requires PCM32 stereo 44100 Hz")
        if rate <= 0 or frames <= 0 or abs(frames / rate - duration) > max(0.5, 2 / rate):
            raise ValueError("voice duration mismatch")
        if frames * wav.getsampwidth() * wav.getnchannels() > path.stat().st_size:
            raise ValueError("truncated voice WAV")
        wav.setpos(frames - 1)
        if len(wav.readframes(1)) != wav.getsampwidth() * wav.getnchannels():
            raise ValueError("truncated voice WAV")


def _valid_pauses(pauses, duration):
    if not isinstance(pauses, list):
        return False
    for item in pauses:
        start, length = float(item["at"]), float(item["duration"])
        if not math.isfinite(start) or not math.isfinite(length) or start < 0 or length <= 0 or start + length > duration + 1:
            return False
    return True


class StageRecovery:
    """Never reuse an incomplete or mismatched stage; no source files are modified."""
    def __init__(self, root, source, settings, cancel_event=None):
        self.source = Path(source)
        self.identity = _identity(self.source)
        self.root = Path(root) / _digest([1, self.identity, settings])
        self.cancel_event = cancel_event

    def _check_cancel(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise CancelledError()

    def _current(self):
        return _identity(self.source) == self.identity

    def _check_root(self):
        path = self.root.absolute()
        if ".." in path.parts:
            raise OSError("Recovery: unsafe root traversal")
        for parent in (*reversed(path.parents), path):
            _check_recovery_entry(parent, directory=True)

    def _check_files(self, *paths):
        self._check_root()
        for path in paths:
            _check_recovery_entry(path)

    def _write_manifest(self, path, envelope):
        # Exclusive temp file: do not open a predictable pre-existing link.
        self._check_files(path)
        fd, name = tempfile.mkstemp(prefix=".stage-receipt-", suffix=".tmp", dir=self.root)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
                json.dump(envelope, out, ensure_ascii=False, indent=2, allow_nan=False)
                out.flush()
                os.fsync(out.fileno())
            self._check_files(tmp, path)
            os.replace(tmp, path)
        finally:
            self._check_files(tmp)
            tmp.unlink(missing_ok=True)

    def _ensure_capacity(self, incoming_bytes):
        self._check_cancel()
        self._check_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self._check_root()
        if shutil.disk_usage(self.root).free < incoming_bytes + MIN_STAGE_RECOVERY_FREE_BYTES:
            raise OSError("Stage recovery: insufficient free space; existing checkpoints preserved")
        used = 0
        for directory in self.root.parent.iterdir():
            self._check_cancel()
            if not re.fullmatch(r"[0-9a-f]{64}", directory.name):
                continue
            try:
                _check_recovery_entry(directory, directory=True)
            except OSError:
                continue
            for entry in directory.iterdir():
                self._check_cancel()
                info = entry.lstat()
                if (stat.S_ISREG(info.st_mode)
                        and not getattr(info, "st_file_attributes", 0) & 0x400):
                    used += info.st_size
            if used + incoming_bytes > MAX_STAGE_RECOVERY_BYTES:
                raise OSError("Stage recovery: storage limit reached; existing checkpoints preserved")
        if used + incoming_bytes > MAX_STAGE_RECOVERY_BYTES:
            raise OSError("Stage recovery: storage limit reached; existing checkpoints preserved")

    def _hash(self, path):
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                self._check_cancel()
                block = f.read(1024 * 1024)
                if not block:
                    break
                digest.update(block)
        return digest.hexdigest()

    def load_asr(self):
        self._check_cancel()
        try:
            if not self._current():
                return None
            path = self.root / "asr.json"
            self._check_files(path)
            data = read_json_file(path)
            payload = data["payload"]
            result, features = payload["result"], payload["features"]
            if (data["hash"] != _digest(payload) or not _valid_asr(result)
                    or not isinstance(features, dict) or features.get("early_language_stop")):
                return None
            self._check_cancel()
            self._check_files(path)
            return (result, features) if self._current() else None
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return None

    def save_asr(self, result, features):
        self._check_cancel()
        if not self._current() or not _valid_asr(result) or features.get("early_language_stop"):
            return
        payload = {"result": result, "features": features}
        envelope = {"payload": payload, "hash": _digest(payload)}
        path = self.root / "asr.json"
        self._check_files(path)
        self._ensure_capacity(len(json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8")))
        self._check_cancel()
        if self._current():
            self._write_manifest(path, envelope)

    def _audio_paths(self, settings):
        key = _digest(settings)
        return self.root / (key + ".wav"), self.root / (key + ".json")

    def load_audio(self, settings):
        self._check_cancel()
        try:
            if not self._current():
                return None
            version = _voice_artifact_version(settings)
            audio, manifest = self._audio_paths(settings)
            self._check_files(audio, manifest)
            data = read_json_file(manifest)
            payload = data["payload"]
            if _voice_artifact_version(payload) != version:
                return None
            duration = float(payload["duration"])
            if data["hash"] != _digest(payload) or not _valid_pauses(payload["pauses"], duration):
                return None
            if not isinstance(payload["stats"], dict) or audio.stat().st_size != payload["size"]:
                return None
            _check_audio(audio, duration, neutral_version=version)
            if self._hash(audio) != payload["sha256"]:
                return None
            self._check_cancel()
            if not self._current():
                return None
            self._check_files(audio, manifest)
            return str(audio), payload["pauses"], duration, payload["stats"]
        except (OSError, ValueError, TypeError, KeyError, OverflowError, EOFError, wave.Error):
            return None

    def save_audio(self, settings, source, pauses, duration, stats):
        self._check_cancel()
        if not self._current():
            return
        version = _voice_artifact_version(settings)
        source = Path(source)
        duration = float(duration)
        _check_audio(source, duration, neutral_version=version)
        if not _valid_pauses(pauses, duration):
            raise ValueError("invalid pause plan")
        audio, manifest = self._audio_paths(settings)
        self._check_files(audio, manifest)
        # Include the temporary WAV and exact manifest metadata in the peak budget.
        metadata = {"duration": duration, "pauses": pauses, "stats": stats,
                    "size": source.stat().st_size, "sha256": "0" * 64}
        if version is not None:
            metadata[_VOICE_ARTIFACT_VERSION_KEY] = version
        envelope_size = len(json.dumps({"payload": metadata, "hash": "0" * 64},
                                       ensure_ascii=False, indent=2).encode("utf-8"))
        self._ensure_capacity(source.stat().st_size + envelope_size)
        self._check_files(audio, manifest)
        fd, name = tempfile.mkstemp(prefix=".voice-", suffix=".tmp", dir=self.root)
        tmp = Path(name)
        digest = hashlib.sha256()
        try:
            with os.fdopen(fd, "wb") as target, source.open("rb") as origin:
                while True:
                    self._check_cancel()
                    block = origin.read(1024 * 1024)
                    if not block:
                        break
                    digest.update(block)
                    target.write(block)
                target.flush()
                os.fsync(target.fileno())
            _check_audio(tmp, duration, neutral_version=version)
            self._check_cancel()
            if not self._current():
                return
            payload = {"duration": duration, "pauses": pauses, "stats": stats,
                       "size": tmp.stat().st_size, "sha256": digest.hexdigest()}
            if version is not None:
                payload[_VOICE_ARTIFACT_VERSION_KEY] = version
            envelope = {"payload": payload, "hash": _digest(payload)}
            self._check_files(tmp, audio, manifest)
            os.replace(tmp, audio)
            self._write_manifest(manifest, envelope)
        finally:
            self._check_files(tmp)
            tmp.unlink(missing_ok=True)

    def mix_audio_proof(self, settings, voice):
        """Bind mix choices to the exact persisted neutral master and source."""
        self._check_cancel()
        if not self._current() or _voice_artifact_version(settings) != 1:
            raise ValueError("invalid neutral recovery owner")
        audio, manifest = self._audio_paths(settings)
        self._check_files(audio, manifest)
        data = read_json_file(manifest)
        payload = data["payload"]
        if (data["hash"] != _digest(payload) or _voice_artifact_version(payload) != 1
                or not _valid_pauses(payload["pauses"], float(payload["duration"]))):
            raise ValueError("invalid neutral recovery manifest")
        voice = Path(voice)
        _check_audio(voice, float(payload["duration"]), neutral_version=1)
        if voice.stat().st_size != payload["size"] or self._hash(voice) != payload["sha256"]:
            raise ValueError("voice does not match persisted neutral master")
        if audio.resolve() != voice.resolve():
            if audio.stat().st_size != payload["size"] or self._hash(audio) != payload["sha256"]:
                raise ValueError("persisted neutral master differs from rendered voice")
        proof = {"audio_key": _digest(settings), "manifest": data["hash"],
                 "voice_sha256": payload["sha256"], "source_sha256": self._hash(self.source)}
        self._check_cancel()
        if not self._current():
            raise ValueError("source changed during mix proof")
        self._check_files(audio, manifest)
        return proof

    def discard(self, settings=None):
        # Only exact owned files for the completed job; never scan/delete other jobs.
        paths = [self.root / "asr.json"]
        if settings is not None:
            paths.extend(self._audio_paths(settings))
        # Validate all targets before removing any, so an invalid sibling
        # cannot cause partial cleanup of a known checkpoint.
        self._check_files(*paths)
        for path in paths:
            self._check_files(path)
            path.unlink(missing_ok=True)
        try:
            self._check_root()
            self.root.rmdir()
        except OSError:
            pass
