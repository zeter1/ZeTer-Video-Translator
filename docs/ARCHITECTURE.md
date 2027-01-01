# ARCHITECTURE — owner-first map

The architecture is optimized for **owner locality**, not maximum file count.

- `video_translator.py` — compatibility launcher.
- `videotranslator/public_api.py` — legacy export/monkeypatch surface.
- `tools/task_catalog.py` — deterministic task → PRIMARY/support/test/budget catalog.
- `docs/CODE_MAP.json` — generated machine graph with canonical ownership.

## Primary feature boundaries

Translated captions use `subtitles.py` for option validation and defaults. Missing settings keep voice-only jobs compatible. The WebView2 editor in `ui/desktop/assets/captions.js` uses coordinates relative to the picture and a reference height of 1080. The Python owner `ui/qwen.py` checks the selected job and generation again before confirmation. A repeat creates a new task from the selected output and a confirmed translation. Per-file overrides take precedence over batch settings.

`pipeline/process.py` skips synthesis and Pause Sync for original audio. `media/captions.py` prepares translated cues, applies pause offsets for dubbing, lays out ASS or validates MP4 subtitle round trips. `media/final_video.py` burns text after timeline changes and validates selected streams before saving. Burning uses a single full encode. The separate SRT digest is bound to the completion receipt. Opening an earlier task cannot replace an existing output.

[Runtime storage](RUNTIME_DATA.md) is selected in `core/storage_startup.py` before App construction. Bootstrap holds the selected queue lock and the binding in `core/paths.py` through worker shutdown. Only after shutdown may `core/storage_import.py` acquire new locks for an offline snapshot. Desktop and classic UI share `ui/storage_info.py`.

On Windows, `ui/desktop/host.py` embeds WebView2 in the Tk window. `ui/desktop/assets/` supplies the local document without a listening server. The renderer sends commands to a bounded queue. `ui/desktop/__init__.py` dispatches them on the Tk thread to the existing task, settings, model and translation owners. `ui/desktop/preview.py` serves selected media by temporary identifiers. Startup falls back to the classic UI if the runtime is unavailable. Use `--classic` to request it explicitly.

`ui/desktop/review.py` and `ui/review_window.py` share the review text helpers in `ui/review_text.py`. `ui/dialogs.py` presents confirmations, warnings and errors. `ui/surfaces.py` shares theme and window styling with the task monitor and notifications. The notification panel keeps the last 60 entries in memory, even with popups disabled.

UI: `ui/tasks.py` owns the persistent Tasks tab/FIFO dispatcher; `batch_start.py` snapshots and launches jobs; `batch_worker.py` processes one active batch. `batch_recovery.py`, `review_flow.py`, `review_window.py`, layout/controls/settings keep their focused UI roles.

`ui/notifications.py` owns persistent completion cards in one nonmodal, topmost Tk window at the primary desktop's bottom-right work area (above the taskbar). The task finalizer passes its own output folder on the GUI thread. Each card remains until its cross is clicked; opening Explorer does not dismiss it. Cards accumulate with scrolling, have no timeout or worker thread, and are destroyed with the app root.

One-video pipeline: `pipeline/process.py` is the state machine; inspect only the needed `VT*` phase. Translation, TTS, Pause Sync and mixing each have separate owners.

Speech: `speech/whisper.py` loads the cached model on CUDA when available and always transcribes in FP32, including cancellable chunks. CUDA availability must not re-enable FP16: a real GTX 1660 SUPER run produced non-finite decoder logits in FP16 and succeeded on the same audio in FP32. The `use_cuda` keyword remains for caller compatibility; model placement is owned by `get_whisper_model`. Precision is recorded in the Whisper quality event. See [VERIFICATION.md](VERIFICATION.md) for the regression and live-check boundaries.

Media: `media/process.py` owns subprocess lifecycle; `probe.py` owns probe/extract/validation; `final_video.py` owns MP4/NVENC/fallback.

Diagnostics: logger lifecycle, analysis, report rendering and summary updates are separate owners.

Recovery: `recovery/tasks.py` owns the durable multi-task FIFO queue, `recovery/batch.py` owns one task's per-file batch state, and `recovery/translation.py` owns per-segment translation checkpoints.

## Automatic Russian translation

`ui/batch_start.py` snapshots auto mode only for new jobs. Restored tasks use their original settings. The default automatic path in `pipeline/process.py` selects speech recognition, prefers local translation and can use online text services. It skips the interactive review. Explicit provider locks and the pronunciation dictionary are retained. The speech-only substitutions in `tts/pronunciation.py` must not rewrite translation checkpoints or subtitle text.

`ui/voice_preview.py` owns listening samples. Model recommendations use the existing cards in `ui/notifications.py`. `ui/models_tab.py` handles consent and defers the installation until the current batch finishes. Test the transitions between worker completion, deferred installation and the next job in `tests/test_course_improvements.py`.

`pipeline/timeline_mix.py` can stream compatible ordered PCM segments. Other formats and overlaps retain the FFmpeg path. `media/fragment_render.py` and `media/fragment_assembly.py` validate long CFR timelines with bounded probe output. Keep the cumulative pause rounding in `sync/pause.py` consistent with `recovery/fragment_plan.py`.

## Russian voices

The Models tab installs one catalog item per Piper voice and a single Silero package.
`models/catalog.py:voice_choices` maps each installation to stable speaker IDs. The legacy
`preferred_piper_voice` field and `piper` mode also carry local Silero selections so saved
queues keep their format. The speaker ID separates audio cache entries. `translation/workflow.py`
checks the selected model before assembly. `tts/silero.py` must authenticate the exact bytes
against the pinned SHA-256 before importing the executable Torch package. Never load arbitrary
checkpoints or fetch code through Torch Hub.

For Russian Edge jobs the saved choice is not consent. The worker asks through the GUI queue
for each confirmed video before synthesis. A refusal, stale request or missing callback blocks
transmission. Speech recognition removal uses `ui/speech_models.py` and only the files listed
in `speech/local_asr.py`. Shared runtime packages are outside model removal.

## Application version

`videotranslator/config.py` owns `APP_DIAGNOSTIC_VERSION`. For each delivered update set the local date and increment the last revision once using `YYYY.MM.DD.N`. Rechecks of the same update keep the same number. Record it with a local timestamp and numeric UTC offset in `CHANGELOG.md`. Verify the package `__version__`, the legacy public API and the diagnostics session and report version fields. Queue and recovery schema numbers change only for actual format changes.

The Windows release workflow puts this version in the GitHub release title. The tag remains a commit identifier. When startup checks are enabled, `ui/app_updates.py` checks the latest public stable release with an uploaded `ZeTer-Video-Translator.exe`. Legacy releases use the first level-two heading of the release notes. The About screen can check manually. Installation is manual through the project's fixed Releases page.

## Facades

`pipeline/translator.py`, `pipeline/timeline.py`, `pipeline/tts.py`, `ui/batch.py`, `ui/review.py`, `media/video.py`, `diagnostics/problem_reporting.py` are compatibility/composition facades. They are **not** primary owners for new substantial behavior.

Use `python tools/find_owner.py "task"` instead of inferring ownership from a filename.
