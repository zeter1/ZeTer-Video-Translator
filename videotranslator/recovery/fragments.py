"""Validated fragment checkpoints; one consumer under the application instance lock.

No encoder or cleanup policy is defined here. Callers must validate the media
and provide a complete immutable render contract and contiguous output intervals.
The shared StageRecovery directory layout preserves the existing admission budget.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile

from videotranslator.recovery.stages import StageRecovery, _digest, _identity, _check_recovery_entry

SCHEMA = 1


def _safe_entry(path, directory=False):
    """Use the same ownership boundary as ASR and voice checkpoints."""
    _check_recovery_entry(path, directory=directory)

def atomic_write_json(path, data):
    # Exclusive random temp rather than a predictable manifest temporary name.
    fd, name = tempfile.mkstemp(prefix=".fragment-receipt-", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
            json.dump(data, out, ensure_ascii=False, allow_nan=False, indent=2)
            out.flush()
            os.fsync(out.fileno())
        _safe_entry(path)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class FragmentStore:
    def __init__(self, root, source, master, contract, intervals, cancel_event=None, *,
                 legacy_contract=None):
        self.intervals = tuple(tuple(item) for item in intervals)
        previous = 0
        if not self.intervals:
            raise ValueError("empty fragment plan")
        for interval in self.intervals:
            if (len(interval) != 2 or any(type(x) is not int for x in interval)
                    or interval[0] != previous or interval[1] <= previous):
                raise ValueError("fragment intervals must be contiguous integer frame ranges")
            previous = interval[1]
        if not isinstance(contract, dict) or not contract:
            raise ValueError("missing render contract")
        root = Path(os.path.abspath(root))
        self.master = Path(master)
        self.master_identity = _identity(self.master)
        # Reuse the stage hashing/cancellation implementation. The temporary
        # identity object does not allocate files or create a recovery directory.
        identity_stage = StageRecovery(root, source, ["fragment-master-hash"], cancel_event)
        master_sha = identity_stage._hash(self.master)
        if _identity(self.master) != self.master_identity:
            raise OSError("Fragment recovery: master changed during hashing")
        self.contract_hash = _digest([SCHEMA, contract, self.intervals, master_sha])
        self.stage = StageRecovery(root, source, ["fragment-v1", self.contract_hash], cancel_event)
        self.stage._check_root()
        # Prefer an existing portable key. A legacy directory is considered
        # only when that key is absent; never merge, rename or rewrite old
        # receipts. Its exact old identity and master hash must still match.
        if legacy_contract is not None and not self.stage.root.exists():
            if not isinstance(legacy_contract, dict) or not legacy_contract:
                raise ValueError("invalid legacy render contract")
            old_hash = _digest([SCHEMA, legacy_contract, self.intervals, master_sha])
            old_stage = StageRecovery(root, source, ["fragment-v1", old_hash], cancel_event)
            old_stage._check_root()
            if old_stage.identity != identity_stage.identity:
                raise OSError("Fragment recovery: source changed during initialization")
            if old_stage.root.exists():
                self.stage, self.contract_hash = old_stage, old_hash
        if self.stage.identity != identity_stage.identity:
            raise OSError("Fragment recovery: source changed during initialization")
        self.root = self.stage.root
        self._pending = set()
        self._safe_root()

    def _safe_root(self):
        for parent in reversed([self.root, *self.root.parents]):
            _safe_entry(parent, directory=True)

    def _check(self):
        self.stage._check_cancel()
        if not self.stage._current() or _identity(self.master) != self.master_identity:
            raise OSError("Fragment recovery: source or master changed")
        self._safe_root()

    def _paths(self, index):
        if type(index) is not int or not 0 <= index < len(self.intervals):
            raise ValueError("invalid fragment index")
        path = self.root / f"fragment-{index:08d}.mp4"
        return path, path.with_suffix(".json")

    def load(self, index):
        path, receipt = self._paths(index)
        try:
            self._check()
            _safe_entry(path)
            _safe_entry(receipt)
            with receipt.open("r", encoding="utf-8") as file:
                envelope = json.load(file)
            data = envelope["payload"]
            if (envelope["hash"] != _digest(data) or data["schema"] != SCHEMA
                    or data["contract"] != self.contract_hash
                    or data["index"] != index or data["interval"] != list(self.intervals[index])
                    or not isinstance(data["stream"], dict) or not data["stream"]
                    or type(data["size"]) is not int or data["size"] <= 0
                    or path.stat().st_size != data["size"]
                    or self.stage._hash(path) != data["sha256"]):
                return None
            self._check()
            return path
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return None

    @contextmanager
    def temporary(self, estimated_bytes):
        if type(estimated_bytes) is not int or estimated_bytes <= 0:
            raise ValueError("invalid estimated fragment size")
        self._check()
        self.stage._ensure_capacity(estimated_bytes)
        self._safe_root()
        fd, name = tempfile.mkstemp(prefix=".fragment-", suffix=".tmp.mp4", dir=self.root)
        os.close(fd)
        path = Path(name)
        self._pending.add(path)
        try:
            yield path
        finally:
            self._pending.discard(path)
            # Never follow a substituted directory or remove an unrelated link.
            self._safe_root()
            _safe_entry(path)
            path.unlink(missing_ok=True)

    def commit(self, index, temporary, validate):
        path, receipt = self._paths(index)
        temporary = Path(temporary)
        if temporary not in self._pending:
            raise ValueError("not a temporary file issued by this store")
        self._check()
        existing = self.load(index)
        if existing is not None:
            return existing
        _safe_entry(temporary)
        _safe_entry(path)
        _safe_entry(receipt)
        stream = validate(temporary, self.intervals[index])
        if not isinstance(stream, dict) or not stream:
            raise ValueError("missing validated stream contract")
        size = temporary.stat().st_size
        if size <= 0:
            raise ValueError("empty fragment")
        with temporary.open("rb+") as file:
            os.fsync(file.fileno())
        data = {"schema": SCHEMA, "contract": self.contract_hash, "index": index,
                "interval": list(self.intervals[index]), "stream": stream,
                "size": size, "sha256": self.stage._hash(temporary)}
        envelope = {"payload": data, "hash": _digest(data)}
        # The temporary file already counts toward the shared budget; admit
        # the additional manifest bytes and check actual free space again.
        self._check()
        self.stage._ensure_capacity(len(json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8")))
        self._check()
        _safe_entry(path)
        _safe_entry(receipt)
        _safe_entry(temporary)
        receipt.unlink(missing_ok=True)
        os.replace(temporary, path)
        self._check()
        atomic_write_json(receipt, envelope)
        return path
