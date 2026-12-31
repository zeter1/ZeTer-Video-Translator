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
