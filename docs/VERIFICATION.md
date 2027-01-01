# VERIFICATION

## Приёмка переносимого хранилища и сборки

Запускайте проверки только на изолированном профиле и синтетических данных. Команда `python tools/verify_task.py "runtime storage paths settings fallback checkpoint"` проверяет выбор пути, импорт, повторный запуск и проверку исходников. Для полного набора выполните `python tools/verify_project.py` с `VT_RUN_MEDIA_TESTS=1` и FFmpeg с libx264. Проверяйте отдельно количество пропущенных сценариев и доступность аппаратного ускорения.

Проверка голосов использует временный путь с кириллицей. Манифест включает [UTF-8 для процесса Windows](https://learn.microsoft.com/en-us/windows/apps/design/globalizing/use-utf8-code-page) начиная с Windows 10 версии 1903. Для Windows соберите `python tools/build_exe.py --onefile`. До публикации обязательны автономная проверка `--self-test`, установка и синтез голосов в новом профиле через `--model-self-test` и `tools/verify_packaged_storage.ps1`. Параметры запуска и отчёты определены в [workflow](../.github/workflows/python-check.yml). Последний сценарий проверяет SHA-256 перед копированием и после запуска, версию, открытие классического окна и WebView2, восстановление отменённой задачи, сохранение параметров и штатное закрытие. Отдельно проверяйте обновление предыдущего стабильного EXE, перенос всей папки, выбор резервного пути, конкурирующий запуск и содержимое диагностического ZIP.

Сборки из PR служат для испытаний. Перед публикацией проверяются точный SHA основной ветки, версия, заметки и контрольная сумма переданного артефакта. Файлы черновика скачиваются обратно и сравниваются побайтно. При ошибке проверку нужно расследовать до публикации. Предыдущий стабильный выпуск и существующие теги не перезаписываются.

## Local task

```bash
python tools/verify_task.py "symptom or task"
```

Runs compile/import and only exact regression selectors mapped by the chosen task-card. If the card has no exact test, the tool says so instead of implying coverage.

## Full gate

```bash
python tools/verify_project.py
```

Checks compile, legacy API/program directory, recovery startup guard, CODE_MAP v3 canonical ownership, deterministic task routing, hard source budgets, targeted-test routing, context benchmark and the complete discovered regression suite (minimum baseline: 43 tests).

## Safe execution and synthetic media

Imports do not launch the GUI. Do not call `bootstrap.main()` or instantiate `App` for offline verification: those use real settings and diagnostics. `VideoTranslator` creates a TTS cache in its constructor; offline tests patch `videotranslator.tts.cache.get_tts_cache_dir` to a temporary directory before constructing it. Pipeline tests also mock Whisper, extraction, network requests and checkpoint paths. Changing cwd/TEMP alone does not isolate program-relative state.

`verify_project.py` regenerates navigation documents under `docs/` and Python bytecode. Run it only in an authorized source workspace. On Windows use UTF-8 for the tools and their children:

```powershell
$env:PYTHONUTF8 = '1'
python tools/verify_project.py
```

Cancellation, partial fallback and restart checks live in `tests/test_pipeline_regressions.py`. Real FFmpeg checks are opt-in and generate only temporary synthetic media:

```powershell
$env:PYTHONUTF8 = '1'
$env:VT_RUN_MEDIA_TESTS = '1'
python tools/verify_project.py
```

The synthetic checks require FFmpeg/ffprobe on PATH and libx264. They cover short original audio with stream-copy and forced software reencode, plus translation-only output. The oracle checks selected stream durations and decodes a late translated signal, including sample count and signal energy. Without the opt-in flag these media tests are explicitly skipped.

`tests/test_mix_integrity.py` exercises NumPy fallback with controlled decoders: failed required phrases/intermediate batches, empty inputs, invalid offsets and cancellation must fail without returning an incomplete mix. Valid inputs are checked for samples at the planned positions. NumPy is required; MoviePy decoding is mocked and readers must close.

`tests/test_pause_media.py` uses real FFmpeg and a synthetic red-to-blue video transition to verify freeze insertion at zero, inside the first frame, in the middle and at the end. It checks selected stream duration, decoded frame colours and background silence/tone around the pause. Frame quantization is allowed within the fixture's frame tolerance; this does not prove arbitrary frame rates or every near-coincident pause plan.

`tests/test_runtime_reliability_pass6.py` covers the protected-install runtime fallback,
portable writable-path compatibility, corrupt settings/glossary preservation, atomic auxiliary
report replacement and the GUI close guard while a local-model operation is active. These are
offline/simulated boundaries: they do not prove real Windows `Program Files` ACL behavior,
Task Manager termination during pip/model installation or live model/network downloads.

## Runtime-only evidence

`tests/test_whisper_precision.py` reproduces a model boundary that rejects FP16 and verifies successful CUDA-requested transcription, complete merging of two chunks with segment/word offsets, cancellation before the next chunk, and propagation of unrelated decoder errors. The fake model does not prove live GPU operation. A short real-audio check on a GTX 1660 SUPER reproduced the FP16 NaN error and recognized the same sample in FP32. This does not prove completion of a full translation, all GPU models, or memory requirements of larger Whisper models. FP32 retains CUDA but can use more GPU memory than FP16.

`test_encoder_inventory.py` checks one shared probe, transient failure followed by success, unparseable output, cancellation and misleading description text. Opt-in execution queries installed FFmpeg and verifies reuse for present/absent names without encoding or touching runtime state. These checks do not establish GPU availability or hardware encode speed.

`test_video_stream_selection.py` asserts cover-excluding selection in copy, reencode and Pause Sync graphs. Its opt-in real FFmpeg fixture contains a red attached cover and blue video; decoded output is blue in ordinary and paused assembly. The MP4 muxer may reorder cover streams, so the real fixture alone does not reproduce cover-first ordering: command checks and the documented FFmpeg `V` selector establish that boundary. Existing Pause Sync content tests verify unaffected timing.

`test_atomic_video_publish.py` covers same-volume publication without a data copy, injected cross-device copy interruption, invalid copied media, concurrent destination creation, and validated-copy publication. All fixtures are temporary. Cross-volume I/O errors are simulated; actual disconnect/power loss and filesystem durability are not proved. Existing real FFmpeg final-assembly tests exercise successful publication and selected content after publication.

`test_final_save_failure.py` verifies that destination errors stop all encoder fallback paths and that the real pipeline exception/finally path retains the candidate through later cleanup. With `VT_RUN_MEDIA_TESTS=1`, it creates an actual MP4, checks an existing destination remains unchanged, probes the retained candidate and decodes its audio. Locked-destination errors are injected; real Windows locks, cross-volume copy interruption and sudden process termination are not simulated by these checks.

`test_long_translation.py` uses a fake request client without application construction or network. It checks long singleton requests, exact source character preservation, Unicode/boundaries, later-part retry without repeating the first part, cancellation and rejection of incomplete results. It does not prove live provider availability or translation quality across split boundaries.

`test_mix_workload.py` checks shortened intermediate WAV batches and the unknown-format fallback. With `VT_RUN_MEDIA_TESTS=1`, real FFmpeg tests compare the old and new final PCM byte for byte for direct and multi-round merging. `repair_evidence/benchmark_mix_speed.py` uses only temporary synthetic tones and reports stage timing, intermediate bytes and sample equality; it does not measure Whisper or network TTS speed.

`test_recovery_settings.py` runs App.start with GUI/log/save/thread boundaries mocked: changed language/voice creates new pending output references, identical settings retains recovery, old files remain unchanged. `test_overlapping_speech.py` uses known speech durations to check nonoverlapping placement, freeze boundaries, regular gaps and nested segment merging. These do not prove live GUI/Whisper behavior.

`test_audio_start_offset.py` verifies real synthetic delayed audio and zero-offset extraction, decoded background silence/signal in ordinary and Pause Sync output, and controlled cancellation propagation during track selection. Only temporary fixtures are used. Cancellation tests mock the subprocess boundary; they do not measure real ffprobe shutdown latency.

Additional offline guards: `test_tts_duration_integrity.py` checks rejected base durations and preservation of the source phrase after an unmeasurable tempo result; `test_output_duration.py` covers invalid selected-stream timing and rounding tolerance. No decoder/network/model is started by these tests.

Opt-in `test_audio_selection.py` creates two tones in separate tracks, verifies default/first selection and measures the chosen frequency after extraction, ordinary mux and Pause Sync (including silence inside the pause). `test_final_audio_integration.py` also verifies that candidates with truncated video or audio are not published. All fixtures remain temporary.

Unit/static checks do not prove live Whisper/GPU, Edge TTS/gTTS/VPN, NVENC or long real FFmpeg jobs on Windows. Those require actual runtime evidence.

## Hybrid AI v9 Pass 9 — terminology / subtitles / ducking / Pause Sync

`tests/test_quality_pass9.py` covers bounded glossary prompts, exact Whisper keyword-compatibility fallback, source-gated glossary cleanup, Pause Sync-aware SRT output and adaptive-ducking graph construction. With `VT_RUN_MEDIA_TESTS=1` it also renders a real FFmpeg WAV and verifies that the 440 Hz original is attenuated only while the translated sidechain voice is active.

`tests/test_pause_media.py` now passes source FPS into Pause Sync so the regression fixture exercises the production frame-quantized `tpad` path. On the same FFmpeg 7.1.5 environment, the unmodified Pass 8 fixture produced ~3.92–3.96 s video for a 5 s expected timeline; Pass 9 produces the expected padded timeline and preserves post-pause content.

`tests/test_final_audio_integration.py` additionally proves that a source whose selected video stream is severely truncated relative to the media timeline is rejected instead of being published as a successful translation.

## 2026-12-21 — Финальная приёмка восстановления R8

R8 COMPLETE / RELEASE_READY_SCOPED / 8 из 8 (100% согласованного объёма). F1: 388/388 тестов, 0 failures/errors/skipped, 7/7 проектных проверок, exit 0; VT_RUN_MEDIA_TESTS=1 и VT_RUN_NVENC_TESTS=1.

D: очередь, аварийное восстановление, защита чужого MP4, durable intent/receipt, отсутствие повторной работы. Исправлен старый код языка без label (batch_start.py), добавлен test_queue_language_resume.py. E: реальный Tk GUI, Whisper Base CUDA / Argos EN→RU / Piper Dmitri, 18 файлов подтверждены после Fast Startup. Восстановлены ASR, 2/2 перевода из кэша и озвучка, 0 новых запросов, 0 дубликатов, MP4 1920×1080 25 FPS. Исправлена преждевременная инициализация локального маршрута при полностью валидном кэше (pipeline/process.py), усилен test_stage_resume.py.

Полный перезапуск ядра Windows исключён владельцем (WAIVED_BY_OWNER_NOT_TESTED); подтверждён Fast Startup и новый PID. Реальный перевод проверен на синтетическом Full HD 5,883 с, не на многочасовом видео. Edge TTS вернул HTTP 403, локальный Piper завершил озвучку. Нативный GUI и тяжёлая фрагментация проверены в отдельных синтетических контурах; отключение питания и принудительное завершение активного FFmpeg не доказаны. Новый EXE не собирался и публикация не выполнялась.

Доказательства и откат: repair_evidence/restart_fragments_20261218_160128_749/r8_f_final_20261221/R8_FINAL_ACCEPTANCE.md, r8_final_release_manifest.json.



## 2026-12-26 — загрузка Whisper на чистом Windows EXE

`tests/test_whisper_download.py` проверяет синтетические ответы без сети: отсутствующий stderr, SHA-256, повторное использование кэша, отмену чтения и ожидания нативной инициализации, диагностический отчёт. `--self-test` в оконной сборке проверяет tqdm, синтетическую загрузку, кэш и отмену. Тайм-аут подготовки 1200 с, сетевой тайм-аут 15 с, до трёх попыток. Отмена возвращает управление вызывающему потоку; нативная операция может завершиться позже, повторная инициализация не стартует до освобождения блокировки. Реальная сеть, GPU и физическое отсутствие речи требуют отдельной проверки. Логи содержат последний этап, байты, скорость, попытку, причину и код ошибки, HTTP/errno, результат SHA-256 и состояние потока. Неполные файлы не публикуются, исходные видео не изменяются.

## 2026-12-26 — Piper: неизменяемый каталог голосов

Данные ONNX сверены с LFS SHA-256 Hugging Face, JSON — с Git blob ID и собственным SHA-256 на ревизии 6992629d6fdfcf57cbf19cae34e747a532a390f6. `tests/test_piper_catalog_integrity.py` проверяет закреплённый каталог, отклонение корректного JSON с неверным хешем, Unicode-пути и диагностические сведения ошибки. Прежние синтетические тесты модели используют явно подменённый хеш конфигурации для фиктивных JSON. Живая проверка установки и синтеза выполняется в отдельной временной папке; пользовательское хранилище не изменяется.

LIVE 2026-12-26: Piper 1.8.0, Windows, isolated Unicode/space path: Dmitri/Denis/Irina/Ruslan downloaded, ONNX+JSON verified, synthesized 39424/44800/45312/40704 PCM frames respectively at 22050 Hz. Exit 0. No user model store touched. Project gate: 430 tests, 28 skipped, 0 failures, 7 checks PASS.

## 2026-12-26 — native local AI dependencies and frozen release gate

Old release build-30e9c92 SHA-256 fe325b5fa82de9d14ac7996a9d8354c0804db723a458c91ddcdc9531d2ea6ff4: archive analysis shows Argos Python submodules present. SentencePiece's PE imports msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll and vcomp140-f96f3a14d88d8846f31f3ab38a490304.dll; the first DLL is listed in the SentencePiece wheel RECORD but is stored only under numpy.libs. The second is in sentencepiece.libs. This is a confirmed packaging/layout defect and a plausible cause of machine/import-order-specific DLL failures, not proof of the customer's precise exception. The original handler masked that exception by attempting pip in a frozen app.

Build explicitly collects Argos native/runtime dependencies, preserves wheel sibling DLL paths, checks exact wheel DLL hashes in the onefile archive, and retains handles to known bundled DLL directories before imports. Missing Argos dependency in a frozen EXE is reported with its original cause and module, never handled via pip. tests/test_frozen_argos.py checks that failure boundary.

Release gate: actual onefile executable must write successful --self-test evidence (including nested Argos modules) and --model-self-test evidence in an empty, isolated store, including Argos and Marian translation and four Piper WAVs from Cyrillic/space paths. Failed checks block publication. Diagnostic JSON is uploaded even on failure. After successful gates the workflow publishes stable Latest.

Live source probe with Unicode model roots: verified that actual Argos sentencepiece.model and Marian source.spm/target.spm exist and are nonempty, yet native SentencePiece 0.2.1 fails to load the Unicode path. The Windows-only adapter loads the exact serialized bytes for non-ASCII filenames; ASCII paths retain the original behavior. A missing file still fails. First local network probe also hit certificate verification failures due to the local TLS chain; a test-only CA bundle built from existing Windows trust roots enabled downloads without disabling TLS.

LIVE source retest (Windows, Python 3.13, downloaded data in isolated Unicode/space paths): Argos returned "Привет, мир. Это испытание."; Marian returned "Привет, мир, это тест."; exit 0. Four Piper voices previously verified and produced 39424/43776/45312/41216 PCM frames at 22050 Hz in the same isolated store. Source verification is not a packaged EXE pass. Local TLS probe used only the already trusted Windows CA roots, without disabling verification or changing Windows settings.

## 2026-12-27 — Neutral mixer candidate (PR #4)

CI #100 verified merge `4833f0ae3b5a9dd6fb85e0fcd18ab4bff1050afd` (feature `d15c09b4979e6a1bf00e5b4400337b5f939cafe0`): offline 490 PASS / 41 SKIP, native 530 PASS / 1 GPU SKIP, zero failures, FFmpeg 9.1. Tests use synthetic audio/video, not live translation or manual listening.

The candidate PR runs full regression with real FFmpeg, owner routing/project verification, JS syntax and the existing packaged EXE and local model probes. Regenerated code-navigation files are uploaded as evidence; generated diffs must be reviewed before integration. The package artifact includes the executable, checksum and exact merge/head/base provenance. Publishing is restricted to main; a PR cannot publish a release. Candidate status remains pending until all automatic gates pass.

Owner QA on Windows: keep a copy of the previous stable EXE; verify SHA-256; use a separate writable test directory and test video copies. Enable mix preview, keep original, test Music (60/120, duck off), Interview (20/110), custom original 0/100, voice 50/100/150, play/pause/seek and original/voice/mix monitors; change settings rapidly, accept, export and compare sound. Use guitar with and without speech, interview, lecture, ordinary film; check Pause Sync, restart/resume, cancel and manual text correction. Verify auto/batch does not wait for preview. Confirm audio/video duration and audible voice/background, no repeated ASR/MT/TTS for mix-only changes. Test native Tk and desktop; report logs, version, SHA and any failed case. Ducking attenuates the entire original signal, not only foreign speech. Long real video, native playback, live Whisper/GPU and listening remain NOT RUN until actually tested.

## 2026-12-27 — Mixer release authorization

CI #101 on merge `2425aab5b31308ee7d2950a5a4dcb2e205f0bf4e`: offline 490 PASS / 44 SKIP; native 533 PASS / 1 GPU SKIP, zero failures; 7/7 project gates and JS syntax PASS. Packaged EXE self-test (embedded FFmpeg/FFprobe, Whisper decode, Pause Sync) and local model probes PASS. Navigation evidence artifact 17979729321 reviewed: schema 3, 877 symbols, canonical mixer symbols present, benchmark PASS. Generated map remains an Actions artifact, not committed. Owner reported manual testing and expressly authorized stable release; no scenario-by-scenario manual test protocol supplied. PR merged as `21ad7b72a055da926e0c9b43d61359d14e4a99a4`; comparison with candidate head showed no source differences. Stable packaging reruns native/project checks before release publication. Final build/release status must be established from its own CI run.

## 2026-12-31 — TinyASR / selected Edge voice reliability

Synthetic regression scope: language confidence and original timestamps, worker telemetry/cancellation, selected voice retries and durable cache. Multi-window language selection is a confidence heuristic, not a standalone VAD. Live two-hour ASR, real Windows EXE and Microsoft service recovery are not established by these checks.

## 2026-12-31 — ASR seams / voice quality

Whisper overlap uses word-time core ownership and matching timestamp/text de-duplication, with exact-core fallback when word timing is unavailable. Quiet-boundary selection is a PCM energy heuristic, not speech detection. The local tempo cap uses Pause Sync for any remaining deficit. Rubber Band requests preserved formants; atempo remains the fallback. Quality measurements are bounded samples, not speaker verification or a listening test. Existing caches and external translation payloads are not invalidated. Real musical speech and subjective listening are not proven by synthetic tests.

## Translated captions and assembly evidence

Run `python -m unittest discover -s tests -p test_caption_output.py` with `VT_RUN_MEDIA_TESTS=1` and FFmpeg/ffprobe available in the isolated environment. The media checks use generated color frames and tones, a delayed second track, Pause Sync, a Matroska file with unequal streams, a rejected save and three opacity levels. They inspect decoded pixels, signal frequency and subtitle cue times. Run the same discovery command with `test_assembly_diagnostics.py` to check the on-disk summary, sampled JSONL, ZIP export and simulated write failures. Run `node tests/test_desktop_home_layout.js` for the desktop templates.

For a manual WebView2 check, open a video, select original sound and burnt-in subtitles, enter a numeric size, move the text and drag a corner. Vary background transparency. Reopen a completed file from Tasks, switch to another mode and verify the first copy remains intact. For a reported failure obtain the ZIP of the matching session and the version from the affected computer.
