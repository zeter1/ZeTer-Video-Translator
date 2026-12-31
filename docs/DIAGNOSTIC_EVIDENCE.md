# Diagnostic evidence v1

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
Structured diagnostic sessions: 300 unique IDs, 120 days. Daily fragments of the same session are grouped; cleanup only applies to owned session folders. Ordinary text-log retention remains unchanged.

## Thread ownership (2026.12.31.44)
The GUI thread publishes bounded JSON queue snapshots at observer intervals with a nonblocking queue lock. The observer retains only the JSON and its original timestamp, not a bound App callback or Tcl variables; a busy queue does not overwrite the last captured data. A frozen GUI can leave an older snapshot, which is explicitly timestamped. Observer shutdown is requested on GUI close. CI full regression uses verbose names and faulthandler; no gate is skipped.

## CI Tcl isolation (2026.12.31.45)
Run `python tools/run_regression.py` for the full suite, or add `--coverage` for merged branch coverage. Tk/Tcl test modules and imports of their test fixtures execute in separate processes. All children rediscover the same suite; the parent verifies the executed count equals the discovered count and the baseline, and fails on any nonzero exit or timeout. No platform skip conditions changed. Existing media and packaged model gates remain mandatory. This targets the observed cross-test Tcl lifetime risk; it does not prove a specific production crash is fixed.
