"""Durable batch publication receipt, scoped to the current worker context."""
from contextvars import ContextVar
import hashlib
import os
import stat
from pathlib import Path

from videotranslator.core.cancel import CancelledError
from videotranslator.recovery.stages import _identity

publication_hook = ContextVar("batch_publication_hook", default=None)
checkpoint_cleanup_hook = ContextVar("batch_checkpoint_cleanup_hook", default=None)


def file_proof(path, cancel_event=None):
    """Hash a stable regular file; cancellation never becomes a cache hit."""
    path = Path(path)
    before = _identity(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode)
                or [opened.st_size, opened.st_mtime_ns, opened.st_dev, opened.st_ino] != before[1:]):
            raise OSError("file changed before hashing")
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    if _identity(path) != before:
        raise OSError("file changed during hashing")
    return {"size": before[1], "sha256": digest.hexdigest()}


def prepare_publication(candidate, destination, kind="encoded", *, subtitle_proof=None):
    callback = publication_hook.get()
    if callback is not None:
        if subtitle_proof is not None:
            return callback(candidate, destination, kind, subtitle_proof=subtitle_proof)
        return callback(candidate, destination, kind)
    return None


def make_receipt(task_id, index, input_info, settings, source_identity,
                 candidate, destination, kind, cancel_event=None):
    source = input_info["path"]
    if (_identity(Path(source)) != source_identity
            or source_identity[1:3] != [input_info.get("size"), input_info.get("modified_ns")]):
        raise OSError("source changed before publication")
    source_proof = file_proof(source, cancel_event)
    if _identity(Path(source)) != source_identity:
        raise OSError("source changed during publication proof")
    output_proof = source_proof if kind == "passthrough" else file_proof(candidate, cancel_event)
    if output_proof["size"] <= 0 or _identity(Path(source)) != source_identity:
        raise OSError("empty output or changed source")
    return dict(version=1, task_id=task_id, file_index=index, input=dict(input_info),
                source_identity=source_identity, source_proof=source_proof,
                settings=settings, output_path=os.path.abspath(destination),
                output_proof=output_proof, kind=kind)


def matches_receipt(entry, task_id, index, settings, cancel_event=None):
    receipt = entry.get("completion_receipt")
    try:
        if not isinstance(receipt, dict) or receipt.get("version") != 1:
            return False
        if (receipt.get("task_id") != task_id or receipt.get("file_index") != index
                or receipt.get("settings") != settings or receipt.get("input") != entry.get("input")
                or receipt.get("kind") not in ("encoded", "passthrough")
                or not entry.get("output_path")
                or receipt.get("output_path") != os.path.abspath(entry["output_path"])):
            return False
        source = Path(receipt["input"]["path"])
        if source.exists():
            if (_identity(source) != receipt["source_identity"]
                    or file_proof(source, cancel_event) != receipt["source_proof"]):
                return False
        # An absent source cannot invalidate the proven output of a completed
        # move or encode. A present, modified source does invalidate it.
        if "srt_proof" in receipt:
            if file_proof(Path(receipt["output_path"]).with_suffix(".srt"), cancel_event) != receipt["srt_proof"]:
                return False
        return file_proof(receipt["output_path"], cancel_event) == receipt["output_proof"]
    except (OSError, KeyError, TypeError, ValueError):
        return False


def register_checkpoint_cleanup(root, paths, *, direct=False):
    """Snapshot exact store-owned files, never a recursive or glob deletion.

    The queue owner alone may execute the closure after durable success.
    No persisted arbitrary deletion paths; a fresh process conservatively
    retains checkpoints if it cannot prove the original cleanup ownership.
    """
    callbacks = checkpoint_cleanup_hook.get()
    root = Path(root)

    def has_persisted_queue():
        checkpoint_dir = root.parent.parent
        return any(os.path.lexists(checkpoint_dir / name) for name in
                   ("translation_tasks.json", "latest_batch_recovery.json"))

    if callbacks is None and (not direct or has_persisted_queue()):
        return
    from videotranslator.recovery.fragments import _safe_entry
    paths = tuple(Path(p) for p in paths)
    if any(p.parent != root for p in paths):
        raise ValueError("cleanup path outside owned store")

    def guard_root():
        for parent in reversed([root, *root.parents]):
            _safe_entry(parent, directory=True)

    try:
        guard_root()
        directory = root.stat()
        root_identity = (directory.st_dev, directory.st_ino)
        snapshots = []
        for p in paths:
            _safe_entry(p)
            if p.exists():
                snapshots.append((p, _identity(p)))
    except OSError:
        return

    def cleanup():
        guard_root()
        directory = root.stat()
        if (directory.st_dev, directory.st_ino) != root_identity:
            raise OSError("checkpoint directory was replaced")
        # Validate all identities before the first unlink.
        for path, identity in snapshots:
            _safe_entry(path)
            if _identity(path) != identity:
                raise OSError("checkpoint changed after snapshot")
        for path, identity in snapshots:
            guard_root()
            _safe_entry(path)
            if _identity(path) != identity:
                raise OSError("checkpoint changed during cleanup")
            path.unlink()
        try:
            root.rmdir()
        except OSError:
            pass

    if snapshots:
        if callbacks is not None:
            callbacks.append(cleanup)
        elif not has_persisted_queue():
            # Legacy direct process has no queue commit boundary. Its validated
            # successful publication is the commit, but any persisted queue
            # in this runtime means ownership is uncertain: retain instead.
            cleanup()
