# Session diagnostics (schema 6)

The source and packaged launcher share `core/paths.py` and the [runtime location policy](RUNTIME_DATA.md).
The logger writes under `Логи проблем/YYYY-MM-DD/session_<ID>/`. The current date is local. Timestamps
include their UTC offset. Sequence is per session and monotonic time only applies within the process.
Schema 5 sessions remain readable. Added fields, detailed streams and selectors may be absent there.

1. Select the requested session before using any default. At the root, `latest_session.json` tracks
   the latest activity. `latest_error_session.json` identifies an error or failed file.
   `latest_success_session.json` requires a completed processing attempt with validation and saved-copy
   evidence. Both can point into one session. Match the event number and run ID. These indexes are
   snapshots of a specific event. A later exit does not change the event. Opening an idle window leaves
   both selectors intact. `latest_interrupted_session.json` is published on detection at the next launch.
   The previous dated summary can still read running. A startup observation cannot determine why it stopped.
   Verify target presence, ID and timestamps, including after retention or a power loss.
2. Read `build_info.json`, `summary.json`, any `diagnostic_health.json` and `report.md` for the
   selected ID across all dates. Check `diagnostics_quality` and `codex_analysis.diagnostic_gaps`.
   A missing Git SHA, a failed write or a truncated record reduces the available evidence.
3. Use `files_summary.json` for the latest status of each source and the last 2,000 attempts.
   A normalized source path defines video identity within one session. Each new processing attempt
   has its own `run_id`. File numbers can restart in a subsequent batch. Summary counters include
   all attempts, the readable table shows 25, and `batch` describes only the last batch. Waiting
   for external translation, cancellation and absence of an input have distinct states.
4. Join `incidents.jsonl` by `run_id`, `signature`, segment and `first_sequence`. Each transition
   has its own sequence and up to six preceding significant steps. Read the corresponding
   `problems.jsonl` and `events.jsonl` rows for primary evidence. The first error and up to seven
   further errors remain eligible for the ten cards independently of the 20 recent groups.
   `fingerprint` compares recurring patterns across attempts, while `signature` scopes sampling.
   A recovery for one phrase cannot prove recovery of another. A fallback can change the voice.
   Validate the saved output and task state separately from intermediate recovery.
5. Check `quality.jsonl` for original start/end seconds, ASR confidence, unchanged or repeated
   translations, missing speech, voice changes, pauses and stream timing. ASR segment numbering can
   differ after merging. Each ASR or translation summary includes up to 150 hints and an omitted
   count. Repeated speech or a proper name can be correct. Verify the indicated part of the media.
6. For stalls, compare successive `observer.jsonl` samples. The detached progress snapshot includes
   the operation, step, last observed advance, frame, output size and growth when available.
   A heartbeat alone does not reset elapsed time without progress. The 30-second indication is
   an observation. A modal dialog or long computation may be responsible. Check stacks and resources.
7. For fixes use `first_error`, source frames, traceback and the last successful operation. Check
   the matching build and distinguish hypotheses with a controlled failing example and a good one.
   Repeat the same scenario after the fix. For improvement work compare measured stage times and
   repeated fingerprints. Duration alone does not identify a bottleneck or a regression.

### Storage and export

The logger serializes updates. Primary streams allow 64 MiB of timeline and 16 MiB of problems per
session. The primary record limit is 512 KiB. Each derived stream has 16 MiB per session.
The startup inventory sets an 8 GiB soft watermark for additional quality and incident details.
Counters and the primary failure summary remain available when optional detail is limited. The
logger tracks up to 128 open incident groups per attempt and 500 recurring fingerprints per session.
Read omitted counts, health markers and export coverage. Names of application-owned artifacts are in
`manifest.json`. Expiry uses the last closed manifest with an offset-aware timestamp older than
120 full days. Each pass handles up to 300 expired sessions. Incomplete groups, links and directories
with unrelated files are preserved. Cleanup does not process historical flat files.

ZIP export masks recognized media paths in JSON, keys, command arguments, text and crash stacks.
The alias table is local to the export. Session IDs, run IDs and application frame coordinates
allow correlation. No raw media is exported. Arbitrary free text can still contain personal details.
Inspect the ZIP before sharing it. Nothing is uploaded automatically.

Run `python -B -X utf8 -m unittest discover -s tests -p test_session_journal.py` for synthetic
sessions, then the [project checks](VERIFICATION.md). Exercise a cancellation followed by a repeat,
two files, a changed voice and an interrupted launch in the actual distributed program before
claiming GUI, model, driver or packaged behavior.

## Diagnostic evidence v1

The existing daily layout and JSONL formats remain compatible. New artifacts:
- build_info.json: embedded build identity when available; source checkout HEAD is not proof of clean source.
- system.json: resource snapshot. Unsupported counters are null with a missing list.
- observer.jsonl: independent observer, 15-second interval, GUI heartbeat threshold 30 seconds; no model imports, no Tk calls from the observer, no ProblemLogger lock. A modal or other long GUI callback can also delay heartbeat, so this is not proof of a deadlock. Stack filenames outside the application are reduced to basenames.
- Existing events/problems add session ID, monotonic timestamp, and warning/error call site. Exceptions also retain app traceback frame coordinates.
- Journal > Диагностика ZIP exports the current or previous session across days, excluding arbitrary files and raw media. The manifest contains checksums, skipped files and incomplete lines. Best-effort redaction is not proof of anonymity. Inspect before sending. Up to 64 MiB sanitized evidence, 8 MiB per artifact; oversized JSONL exports the most recent bounded slice; independent observer file capped at 8 MiB/day.

Next increments: native fatal crash collection; non-NVIDIA GPU and FFmpeg sampling; deeper task and segment correlation through external AI import/export, durable task snapshots and bounded reproduction steps; test real Windows GUI, forced termination, and packaged EXE. No automatic upload or repair.

Tests: tests/test_diagnostic_evidence.py; Python checks workflow also runs the full regression suite. No claim of live model/network/GPU verification.

NVIDIA sampling is optional through nvidia-smi with a three-second timeout; no new dependency or CUDA import. External AI operations and import counters are logged without copying translation text into new events.

## v2
- Fatal Python stack log is enabled during GUI initialization if no other faulthandler owner exists; abrupt OS termination can leave only the previous sample. No memory dumps, global OS changes or upload.
- Optional WMI adapter inventory includes AMD/Intel driver data, not live VRAM. Queue snapshot uses nonblocking lock and bounded task/file summaries; never verifies media on the observer thread.
- Reproduction timeline is bounded to 60 significant events; correlated preceding failures share an explicit task or an input path, and are not proven causes. ZIP coverage distinguishes missing artifacts from lost/truncated data.
- Packaged self-test checks embedded build identity, observer, queue evidence and ZIP integrity. Native abort test uses a child Python process; no forced shutdown of the user's machine. Actual hard-kill recovery and AMD/Intel live counters remain unverified.

A read-only PID existence check inspects the previous observer marker. An absent process without a clean summary is interruption evidence, not proof of a kill/crash. A present/reused PID is ambiguous. Child-process tests exercise hard termination and native abort without touching the workstation.

## Retention v3 (2026.12.31.43)
The earlier count-based policy was superseded by the closed-session rule above. Ordinary text-log retention remains unchanged.

## Thread ownership (2026.12.31.44)
The GUI thread publishes bounded JSON queue snapshots at observer intervals with a nonblocking queue lock. The observer retains only the JSON and its original timestamp, not a bound App callback or Tcl variables; a busy queue does not overwrite the last captured data. A frozen GUI can leave an older snapshot, which is explicitly timestamped. Observer shutdown is requested on GUI close. CI full regression uses verbose names and faulthandler; no gate is skipped.

## CI Tcl isolation (2026.12.31.45)
Run `python tools/run_regression.py` for the full suite, or add `--coverage` for merged branch coverage. Tk/Tcl test modules and imports of their test fixtures execute in separate processes. All children rediscover the same suite; the parent verifies the executed count equals the discovered count and the baseline, and fails on any nonzero exit or timeout. No platform skip conditions changed. Existing media and packaged model gates remain mandatory. This targets the observed cross-test Tcl lifetime risk; it does not prove a specific production crash is fixed.

## Final assembly (2026.12.31.46)

The app automatically starts ProblemLogger before loading the UI. A failed file forces a fresh report.md and summary.json while the app stays open. No user action is required to record these files. Each new worker run stores the diagnostic session ID in its batch. Select Задачи → Подробности → Диагностика ZIP to package the session of a failed or interrupted task. The UI supplies only the task ID. The backend checks the persisted session ID and asks before saving the whole session locally. No upload is performed. Older tasks can still use Журнал → Диагностика ZIP for the current or previous session. Check build_info.json, session ID, day fragments and diagnostic_health.json first. A health marker records a write failure even if a later write succeeded. Storage failure can also prevent the marker itself. A missing marker cannot prove completeness. Local report.md is a readable summary. The export contains the sanitized summary.json.

`diagnostics/assembly.py` updates the last eight processing runs in `assemblies` before event sampling. `last_failed_assembly` survives later files. Join by session ID, start_sequence, last_sequence and file index. Follow last_incident.sequence in problems.jsonl. An attempt can fail and a fallback can succeed. Check the terminal file status separately. The last six encoder attempts retain the last observed progress, time of the last advance, exit code if reported, validation and timeout. A run still marked running needs observer and lifecycle evidence.

Compare source_streams, expected durations including pauses, measured start and end times, and the per-stream tolerance. A positive audio_minus_video_end_sec means audio ends later. This alone does not establish a defect. The FFmpeg encode_speed_x is recording throughput. max_speech_speed measures speech processing when the relevant phrases ran in this session. Completion of encoding is followed by validation, optional track or SRT, publication, saved-copy verification and reports. Check destination_free_bytes, candidate_bytes, candidate_retained and OS error codes on save failure. A retained file needs verification before reuse.

The compact run summary excludes dialogue, file paths and commands. Existing raw journal files may still contain personal details. Inspect an export before sharing. The regression checks are in tests/test_assembly_diagnostics.py and tests/test_final_save_failure.py.
