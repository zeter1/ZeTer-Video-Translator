"""Spawned local TTS worker foundation; not a sandbox or frozen-EXE integration."""
from __future__ import annotations

import math
import multiprocessing as mp
import os
import subprocess
from pathlib import Path
import tempfile
import time
import wave

from videotranslator.tts.local_contract import LocalTTSError

_CODES = frozenset({'CANCELLED', 'OUT_OF_MEMORY', 'MODEL_INTEGRITY', 'MODEL_MISSING',
                    'RUNTIME_MISSING', 'MODEL_LOAD_FAILED', 'DEVICE_UNAVAILABLE',
                    'INVALID_AUDIO', 'OUTPUT_FAILED', 'SYNTHESIS_FAILED', 'LICENSE_REQUIRED',
                    'UNSUPPORTED', 'EMPTY_TEXT', 'MODEL_IDENTITY', 'FORMAT',
                    'REFERENCE_REQUIRED', 'REFERENCE_TEXT_REQUIRED'})


def _entry(job, args, staged, sender):
    try:
        job(staged, *args)
        status = 'OK'
    except MemoryError:
        status = 'OUT_OF_MEMORY'
    except LocalTTSError as exc:
        status = exc.code if exc.code in _CODES else 'WORKER_FAILED'
    except Exception:
        status = 'WORKER_FAILED'
    try:
        sender.send_bytes(status.encode('ascii'))
    finally:
        sender.close()


def _stop(process):
    if process.is_alive():
        process.terminate()
        process.join(1)
    if process.is_alive():
        process.kill()
        process.join(2)
    if process.is_alive():
        raise LocalTTSError('WORKER_STOP_FAILED', 'Не удалось остановить процесс озвучивания')
    process.join()


def _validate_wav(path, expected_rate, guard):
    guard()
    try:
        with wave.open(str(path), 'rb') as stream:
            if (stream.getnchannels(), stream.getsampwidth()) != (1, 2):
                raise ValueError('format')
            remaining = stream.getnframes()
            if remaining <= 0 or stream.getframerate() != expected_rate:
                raise ValueError('empty or invalid rate')
            audible = False
            while remaining:
                count = min(remaining, 32768)
                guard()
                data = stream.readframes(count)
                guard()
                if len(data) != count * 2:
                    raise ValueError('truncated')
                audible = audible or any(data)
                remaining -= count
            if not audible:
                raise ValueError('silence')
    except (OSError, EOFError, wave.Error, ValueError):
        raise LocalTTSError('INVALID_AUDIO', 'Некорректный звук от процесса озвучивания') from None


def run_staged_worker(job, args, output, *, timeout, cancelled=lambda: False, expected_rate=24000):
    """Run an internal, trusted top-level callable. Never accept jobs from user input.

    Parent owns the destination and publishes only after worker exit and WAV validation.
    Cancellation/timeout stop the direct child, not a native network sandbox/process tree.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('timeout must be positive and finite')
    if expected_rate not in (8000, 24000, 48000):
        raise ValueError('unsupported expected sample rate')
    deadline = time.monotonic() + timeout

    def guard():
        if cancelled():
            raise LocalTTSError('CANCELLED', 'Озвучивание отменено')
        if time.monotonic() >= deadline:
            raise LocalTTSError('WORKER_TIMEOUT', 'Превышено время озвучивания')

    guard()
    output = Path(output)
    ctx = mp.get_context('spawn')
    with tempfile.TemporaryDirectory(prefix='.local-tts-', dir=output.parent) as root:
        staged = Path(root) / 'speech.wav'
        receiver, sender = ctx.Pipe(duplex=False)
        process = ctx.Process(target=_entry, args=(job, args, staged, sender))
        try:
            guard()
            try:
                process.start()
            except RuntimeError:
                raise LocalTTSError('WORKER_FAILED', 'Не удалось запустить процесс озвучивания') from None
            sender.close()
            while process.is_alive():
                guard()
                process.join(0.05)
            guard()
            try:
                status = receiver.recv_bytes(64).decode('ascii') if receiver.poll() else ''
            except (OSError, EOFError, UnicodeError):
                status = ''
            if process.exitcode != 0 or status != 'OK':
                code = status if status in _CODES else 'WORKER_FAILED'
                raise LocalTTSError(code, 'Процесс озвучивания завершился с ошибкой')
            _validate_wav(staged, expected_rate, guard)
            guard()
            os.replace(staged, output)
        except OSError:
            raise LocalTTSError('WORKER_FAILED', 'Не удалось запустить процесс или сохранить звук') from None
        finally:
            sender.close()
            receiver.close()
            if process.pid is not None:
                _stop(process)
            process.close()
    return output


def _silero_job(output, request, model_path):
    from videotranslator.models.local_manifest import get_local_manifest
    from videotranslator.tts.silero import SileroAdapter

    record = get_local_manifest('silero', request.model_version).files[0]
    adapter = SileroAdapter(model_path, record.sha256)
    try:
        adapter.synthesize(request, output)
    finally:
        adapter.close()


def synthesize_silero_worker(request, model_path, output, *, timeout, cancelled=lambda: False):
    """Opt-in source-only entry point; no UI wiring or model acquisition yet."""
    request.validate()
    if request.engine != 'silero':
        raise LocalTTSError('UNSUPPORTED', 'Нужен запрос Silero')
    return run_staged_worker(_silero_job, (request, Path(model_path)), output,
                             timeout=timeout, cancelled=cancelled, expected_rate=request.sample_rate)

def private_runtime_env(runtime, home, inherited):
    """Private runtime environment; getpass must not fall through to Unix pwd."""
    env = {k: inherited[k] for k in ('SystemRoot', 'WINDIR', 'COMSPEC') if k in inherited}
    paths = [str(runtime)]
    if 'SystemRoot' in inherited:
        paths.append(str(Path(inherited['SystemRoot']) / 'System32'))
    env.update(PATH=os.pathsep.join(paths), USERNAME='zeter-local-tts',
               HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
               TEMP=str(home), TMP=str(home), HF_HOME=str(home / 'hf'),
               TORCHINDUCTOR_CACHE_DIR=str(home / 'torchinductor'), HF_HUB_OFFLINE='1',
               TRANSFORMERS_OFFLINE='1', HF_DATASETS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
    return env


_EXTERNAL_CODES = {code: index for index, code in enumerate(sorted(_CODES), 10)}
_EXTERNAL_ERRORS = {value: key for key, value in _EXTERNAL_CODES.items()}
_EXTERNAL_REQUEST_LIMIT = 128 * 1024


def run_external_staged_worker(command, payload, output, *, timeout, cancelled=lambda: False,
                               expected_rate=24000, contain_tree=False):
    """Internal subprocess transport for a separately verified runtime, not a trust check.

    The command must come from trusted application code, never request JSON or UI.
    No command-line speech, inherited credentials, unbounded log pipes, or shell.
    Qwen opts into atomic native Windows job containment; network denial is separate.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('timeout must be positive and finite')
    if expected_rate not in (8000, 24000, 48000):
        raise ValueError('unsupported expected sample rate')
    if not isinstance(payload, bytes) or not 0 < len(payload) <= _EXTERNAL_REQUEST_LIMIT:
        raise LocalTTSError('UNSUPPORTED', 'Некорректный размер запроса озвучивания')
    command = [str(part) for part in command]
    if not command or not Path(command[0]).is_absolute():
        raise ValueError('absolute trusted runtime command required')
    deadline = time.monotonic() + timeout

    def guard():
        if cancelled():
            raise LocalTTSError('CANCELLED', 'Озвучивание отменено')
        if time.monotonic() >= deadline:
            raise LocalTTSError('WORKER_TIMEOUT', 'Превышено время озвучивания')

    guard()
    output = Path(output).absolute()
    with tempfile.TemporaryDirectory(prefix='.local-tts-external-', dir=output.parent) as tmp:
        root = Path(tmp)
        home = root / 'home'
        home.mkdir()
        staged = root / 'speech.wav'
        process = None
        try:
            # File-backed stdin avoids pipe deadlocks; the private request is deleted on exit.
            with tempfile.TemporaryFile(dir=root) as request_stream:
                request_stream.write(payload)
                request_stream.seek(0)
                guard()
                env = private_runtime_env(Path(command[0]).parent, home, os.environ)
                if contain_tree:
                    from videotranslator.tts.windows_job import start_job_process
                    process = start_job_process(command, cwd=root, stdin=request_stream, env=env)
                else:
                    process = subprocess.Popen(command, cwd=root, stdin=request_stream,
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                               env=env, shell=False)
                while process.poll() is None:
                    guard()
                    time.sleep(0.05)
                guard()
                if process.returncode != 0:
                    code = _EXTERNAL_ERRORS.get(process.returncode, 'WORKER_FAILED')
                    raise LocalTTSError(code, 'Внешний процесс озвучивания завершился с ошибкой')
                if contain_tree:
                    _finish_external_tree(process)
            _validate_wav(staged, expected_rate, guard)
            guard()
            os.replace(staged, output)
        except OSError:
            raise LocalTTSError('WORKER_FAILED', 'Не удалось запустить процесс или сохранить звук') from None
        finally:
            if process is not None and contain_tree:
                _finish_external_tree(process)
            elif process is not None and process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    raise LocalTTSError('WORKER_STOP_FAILED', 'Не удалось остановить процесс озвучивания') from None
    return output


def _finish_external_tree(process):
    try:
        process.finish()
    except OSError:
        raise LocalTTSError('WORKER_STOP_FAILED', 'Не удалось подтвердить остановку дерева озвучивания') from None
