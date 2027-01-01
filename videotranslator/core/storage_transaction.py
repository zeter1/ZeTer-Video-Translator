"""Private preparation and guarded, recoverable migration publication.

Publication requires fresh application proof; this module never selects a runtime root.
The caller must hold all real application writer locks and supply owner and
schema verification. No default proof or automatic cleanup is provided.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
import stat
from pathlib import Path
import tempfile

from videotranslator.core.storage_locks import QueueMigrationLocks
from videotranslator.core.storage_review import (
    MigrationReview, _check_path, _review_one, _hash_source, _TARGETS, _overlap,
    review_legacy_storage,
)
from videotranslator.core.storage_staging import (
    StagedFile, StagedDirectory, StagingError, stage_directory, stage_file,
    stage_mixed_directory, verify_staged_directory, _checked_stat, _signature,
)


_PREFIX = ".vt-transaction-"
_MANIFEST = "manifest.json"
_UNVERIFIED = "writer_exclusion_and_application_schema_unverified"
_SPACE_ISSUES = {"insufficient_space", "space_unavailable"}


@dataclass(frozen=True)
class PreparedMigration:
    directory: Path
    review: MigrationReview


@dataclass(frozen=True)
class TransactionInspection:
    state: str
    staged_categories: int
    # Even "prepared" is only verified private data, not a live commit.
    may_activate: bool = False


def _sync_directory(path: Path):
    # Directory fsync is available on POSIX. On Windows the journal move uses
    # MOVEFILE_WRITE_THROUGH; power-loss persistence is not assumed, and every
    # restart validates the actual directory and all bytes before reuse.
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _replace_journal(source, target):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
        move.restype = wintypes.BOOL
        if not move(str(source), str(target), 0x1 | 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.replace(source, target)


def _write_journal(root: Path, manifest):
    fd, name = tempfile.mkstemp(prefix=".journal-", suffix=".tmp", dir=root)
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as writer:
            json.dump(manifest, writer, ensure_ascii=False, sort_keys=True, allow_nan=False)
            writer.flush()
            os.fsync(writer.fileno())
        _replace_journal(path, root / _MANIFEST)
        _sync_directory(root)
    finally:
        path.unlink(missing_ok=True)


def _plan_record(item, destination):
    return {
        "category": item.entry.category,
        "source": str(item.entry.source),
        "destination": item.entry.destination.relative_to(destination).as_posix(),
        "files": [asdict(f) for f in item.files],
        "directories": list(item.directories),
        "databases": list(item.databases),
    }


def _require_review(review, *, ignore_space=False):
    ignored = {_UNVERIFIED} | (_SPACE_ISSUES if ignore_space else set())
    if not review.items or set(review.issues) - ignored:
        raise StagingError("Migration review has unresolved structural conflicts")


def _entry_owners(entries, destination, queue_locks, owner_guard):
    if not callable(owner_guard):
        raise StagingError("Missing application writer proof")
    for entry in entries:
        if entry.retained:
            continue
        if entry.category == "translated_texts":
            if not isinstance(queue_locks, QueueMigrationLocks):
                raise StagingError("Queue migration requires live compatible locks")
            queue_locks.owned_lock_path(entry.source.parent)
            queue_locks.owned_lock_path(destination)
        if owner_guard(entry) is not True:
            raise StagingError("Application writer exclusion not verified")


def _owners(review, destination, queue_locks, owner_guard):
    _entry_owners((item.entry for item in review.items), destination, queue_locks, owner_guard)


def _directory_paths(item):
    return tuple(p for p in item.directories if p != ".")


def _validate_stage_inventory(item, stage):
    # Ordinary files must agree with the reviewed source hash. SQLite backup
    # bytes may differ from the raw DB/WAL group; schema validation is required.
    source = {f.relative_path: f for f in item.files if f.kind == "file"}
    expected = set(source) | set(item.databases)
    actual = {f.relative_path: f for f in stage.files}
    if set(actual) != expected or len(actual) != len(stage.files):
        raise StagingError("Stage differs from reviewed inventory")
    for relative, old in source.items():
        new = actual[relative]
        if (new.size, new.sha256) != (old.size, old.sha256):
            raise StagingError("Ordinary source changed since review")


def _validate_copy(item, stage, schema_validator):
    _validate_stage_inventory(item, stage)
    verify_staged_directory(stage.directory, stage.files, _directory_paths(item))
    if schema_validator(item, stage) is not True:
        raise StagingError("Application schema validation not verified")
    # Validators are read-only; a buggy validator must not alter staged bytes.
    verify_staged_directory(stage.directory, stage.files, _directory_paths(item))


def _sync_stage(stage, directories):
    for relative in sorted(directories, key=lambda x: len(Path(x).parts), reverse=True):
        _sync_directory(stage.directory / relative)
    _sync_directory(stage.directory)


def prepare_migration(entries, *, destination: Path, staging_parent: Path,
                      owner_guard, schema_validator, database_inventory=None,
                      queue_locks: QueueMigrationLocks | None = None,
                      reserve_bytes: int = 1024 ** 3) -> PreparedMigration:
    """Prepare a reviewed, verified private transaction under external guards.

    owner_guard and schema_validator are trusted application callbacks, not
    values read from the manifest/UI. They must prove ownership and schema for
    every category. This API has no production caller until those contracts
    exist. The original source and live destinations are never modified.
    """
    if not callable(owner_guard) or not callable(schema_validator):
        raise StagingError("Missing application migration proof")
    destination = Path(destination).absolute()
    staging_parent = Path(staging_parent).absolute()
    _check_path(destination)
    _check_path(staging_parent)
    if staging_parent != destination / "backups" or not staging_parent.is_dir():
        raise StagingError("Expected private backups parent in destination")
    entries = tuple(entries)
    inventory = {Path(k): tuple(v) for k, v in (database_inventory or {}).items()}

    # Preparation is not a read-only preview: require continuous owner proof
    # before hashing or opening any potentially live source.
    _entry_owners(entries, destination, queue_locks, owner_guard)
    review = review_legacy_storage(entries, destination=destination,
                                   database_inventory=inventory, queue_locks=queue_locks,
                                   reserve_bytes=reserve_bytes)
    _require_review(review)
    _owners(review, destination, queue_locks, owner_guard)
    root = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=staging_parent))
    _sync_directory(staging_parent)
    planned = [_plan_record(item, destination) for item in review.items]
    journal = {"version": 1, "id": root.name, "state": "preparing",
               "planned": planned, "stages": []}
    try:
        _write_journal(root, journal)
        for index, item in enumerate(review.items):
            _owners(review, destination, queue_locks, owner_guard)
            entry = item.entry
            scope = queue_locks if entry.category == "translated_texts" else None
            if entry.category in {"settings", "glossary"}:
                stage = stage_file(entry.source, root, reserve_bytes=reserve_bytes)
            elif item.databases:
                stage = stage_mixed_directory(entry.source, root, databases=item.databases,
                                              queue_locks=scope, reserve_bytes=reserve_bytes)
            else:
                stage = stage_directory(entry.source, root, queue_locks=scope,
                                        reserve_bytes=reserve_bytes)
            _owners(review, destination, queue_locks, owner_guard)
            _validate_copy(item, stage, schema_validator)
            _sync_stage(stage, _directory_paths(item))
            journal["stages"].append({
                "index": index, "directory": stage.directory.name,
                "files": [asdict(f) for f in stage.files],
                "directories": list(_directory_paths(item)),
            })
            _write_journal(root, journal)
        # Re-read source/destination state before recording preparedness.
        # Space is already allocated; do not require another full model copy.
        _owners(review, destination, queue_locks, owner_guard)
        fresh = review_legacy_storage(entries, destination=destination,
                                      database_inventory=inventory, queue_locks=queue_locks,
                                      reserve_bytes=0)
        _require_review(fresh, ignore_space=True)
        if fresh.items != review.items or fresh.retained != review.retained:
            raise StagingError("Migration inventory changed before preparation")
        _owners(review, destination, queue_locks, owner_guard)
        journal["state"] = "prepared"
        _write_journal(root, journal)
        inspection = inspect_transaction(root, staging_parent=staging_parent)
        if inspection.state != "prepared":
            raise StagingError("Prepared transaction failed readback")
        _owners(review, destination, queue_locks, owner_guard)
        return PreparedMigration(root, review)
    except BaseException as exc:
        # Keep a visible, non-activatable record. A sudden process exit may leave
        # "preparing"; neither state authorizes cleanup or publication.
        try:
            journal["state"] = "blocked"
            _write_journal(root, journal)
        except Exception as journal_error:
            exc.add_note(f"Migration journal write failed: {type(journal_error).__name__}")
        raise


def _read_manifest(root, staging_parent):
    root, parent = Path(root).absolute(), Path(staging_parent).absolute()
    _check_path(parent)
    _check_path(root)
    if root.parent != parent or not root.name.startswith(_PREFIX) or not root.is_dir():
        raise StagingError("Invalid transaction directory")
    path = root / _MANIFEST
    _check_path(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise StagingError("Missing transaction journal")
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or type(data.get("version")) is not int or
            data["version"] != 1 or data.get("id") != root.name or
            data.get("state") not in {"preparing", "blocked", "prepared", "publishing", "committed"} or
            not isinstance(data.get("planned"), list) or not isinstance(data.get("stages"), list)):
        raise StagingError("Unsupported transaction journal")
    return root, data


def _read_stages(root, data, *, verify=True):
    if not data["planned"] or len(data["planned"]) != len(data["stages"]):
        raise StagingError("Incomplete transaction")
    names = {_MANIFEST}
    stages = []
    for index, stage in enumerate(data["stages"]):
        if not isinstance(stage, dict) or stage.get("index") != index:
            raise StagingError("Invalid transaction stage order")
        name = stage.get("directory")
        if (not isinstance(name, str) or not name.startswith(".vt-migration-") or
                name != Path(name).name or any(c in name for c in "/\\:") or name in names):
            raise StagingError("Unsafe transaction stage path")
        names.add(name)
        if not isinstance(stage.get("files"), list) or not isinstance(stage.get("directories"), list):
            raise StagingError("Invalid stage inventory")
        files = []
        for f in stage["files"]:
            if (not isinstance(f, dict) or not isinstance(f.get("relative_path"), str) or
                    "\\" in f["relative_path"] or type(f.get("size")) is not int or f["size"] < 0 or
                    not isinstance(f.get("sha256"), str) or len(f["sha256"]) != 64 or
                    any(c not in "0123456789abcdef" for c in f["sha256"])):
                raise StagingError("Invalid staged file metadata")
            files.append(StagedFile(f["relative_path"], f["size"], f["sha256"]))
        dirs = stage["directories"]
        if any(not isinstance(p, str) or "\\" in p for p in dirs):
            raise StagingError("Invalid staged directories")
        result = StagedDirectory(root / name, tuple(files))
        if verify:
            verify_staged_directory(result.directory, result.files, dirs)
        stages.append(result)
    if {p.name for p in root.iterdir()} != names:
        raise StagingError("Unexpected transaction contents")
    return tuple(stages)


def inspect_transaction(root: Path, *, staging_parent: Path) -> TransactionInspection:
    """Read-only crash/restart classification; never interprets journal source paths."""
    try:
        root, data = _read_manifest(root, staging_parent)
        if data["state"] != "prepared":
            return TransactionInspection(data["state"], len(data["stages"]))
        stages = _read_stages(root, data)
        return TransactionInspection("prepared", len(stages))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, RecursionError):
        return TransactionInspection("invalid", 0)


def revalidate_prepared_migration(root: Path, entries, *, destination: Path,
                                  staging_parent: Path, owner_guard, schema_validator,
                                  database_inventory=None, queue_locks=None) -> PreparedMigration:
    """Reuse a valid private stage after restart, with entirely fresh owner proof.

    The stored absolute source strings are compared with trusted discovery;
    they are never used as instructions to open or move arbitrary paths.
    """
    if not callable(owner_guard) or not callable(schema_validator):
        raise StagingError("Missing application migration proof")
    destination = Path(destination).absolute()
    staging_parent = Path(staging_parent).absolute()
    if staging_parent != destination / "backups":
        raise StagingError("Unexpected transaction parent")
    root, data = _read_manifest(root, staging_parent)
    if data["state"] != "prepared":
        raise StagingError("Transaction not prepared")
    entries = tuple(entries)
    _entry_owners(entries, destination, queue_locks, owner_guard)
    stages = _read_stages(root, data)
    review = review_legacy_storage(entries, destination=destination,
                                   database_inventory=database_inventory, queue_locks=queue_locks,
                                   reserve_bytes=0)
    _require_review(review, ignore_space=True)
    if [_plan_record(item, destination) for item in review.items] != data["planned"]:
        raise StagingError("Source or migration plan changed since preparation")
    _owners(review, destination, queue_locks, owner_guard)
    for item, stage in zip(review.items, stages, strict=True):
        _validate_copy(item, stage, schema_validator)
        _owners(review, destination, queue_locks, owner_guard)
    return PreparedMigration(root, review)


# Publication never releases a writer guard, removes originals, or authorizes
# application activation. Move only disjoint, completely verified units.
# A partial publication must be recovered before any application reads it.
def _move_no_replace(source, target):
    """Same-volume atomic rename, with no overwrite even for empty directories."""
    import ctypes
    if os.name == "nt":
        from ctypes import wintypes
        move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
        move.restype = wintypes.BOOL
        if not move(str(source), str(target), 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        # POSIX rename() alone may replace an empty destination directory.
        # Fail closed on systems without a no-replace rename primitive.
        libc = ctypes.CDLL(None, use_errno=True)
        move = getattr(libc, "renameat2", None)
        if move is None:
            raise StagingError("Atomic no-replace rename unavailable")
        move.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                         ctypes.c_char_p, ctypes.c_uint)
        move.restype = ctypes.c_int
        if move(-100, os.fsencode(source), -100, os.fsencode(target), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(target))
    _sync_directory(source.parent)
    _sync_directory(target.parent)


@dataclass(frozen=True)
class _PublishUnit:
    source: Path
    target: Path
    directory: bool
    files: tuple[StagedFile, ...]
    dirs: tuple[str, ...]


def _relative(value):
    p = Path(value)
    if (p.anchor or not p.parts or ".." in p.parts or
            any(":" in c or "\\" in c or c.rstrip(" .") != c for c in p.parts)
            or p.as_posix() != value):
        raise StagingError("Invalid publication relative path")
    return p


def _publication_layout(review, stages, records, destination, queue_locks):
    units, containers = [], {}
    for item, stage, record in zip(review.items, stages, records, strict=True):
        entry = item.entry
        _validate_stage_inventory(item, stage)
        if set(record["directories"]) != set(_directory_paths(item)):
            raise StagingError("Publication directory inventory differs from reviewed source")
        if not _exists(stage.directory) or not stat.S_ISDIR(_checked_stat(stage.directory).st_mode):
            raise StagingError("Missing private publication container")
        files = {_relative(f.relative_path): f for f in stage.files}
        if len(files) != len(stage.files):
            raise StagingError("Duplicate publication file")
        dirs = {_relative(p) for p in record["directories"]}
        if len(dirs) != len(record["directories"]) or dirs.intersection(files):
            raise StagingError("Invalid publication directory inventory")
        if any(set(p.parents) - dirs - {Path()} for p in dirs | files.keys()):
            raise StagingError("Incomplete publication directory inventory")
        source_root, target_root = stage.directory, entry.destination
        if entry.category in {"settings", "glossary"}:
            rel = Path(entry.source.name)
            if set(files) != {rel} or dirs:
                raise StagingError("Unexpected standalone file layout")
            units.append(_PublishUnit(source_root / rel, target_root, False,
                                      (files[rel],), ()))
            containers[source_root] = {rel.name}
            continue

        # The target queue contains a held lock. Never move its enclosing
        # directory; move only the checkpoint directory's individual children.
        anchors = {Path()}
        if entry.category == "translated_texts":
            lock = queue_locks.owned_lock_path(destination)
            cp = lock.parent.relative_to(target_root)
            anchors.add(cp)
            if cp not in dirs or cp / lock.name in dirs | files.keys():
                raise StagingError("Unexpected staged queue lock layout")
        for anchor in anchors:
            src, dst = source_root / anchor, target_root / anchor
            if not _exists(src) or not stat.S_ISDIR(_checked_stat(src).st_mode):
                raise StagingError("Missing private publication anchor")
            containers[src] = set()
            containers[dst] = set()
            for child in dirs | files.keys():
                if child.parent != anchor:
                    continue
                containers[src].add(child.name)
                containers[dst].add(child.name)
                if child in anchors:
                    continue
                is_dir = child in dirs
                members = tuple(StagedFile(p.relative_to(child).as_posix(), f.size, f.sha256)
                                for p, f in files.items() if p != child and p.is_relative_to(child))
                subdirs = tuple(p.relative_to(child).as_posix() for p in dirs
                                if p != child and p.is_relative_to(child))
                units.append(_PublishUnit(source_root / child, target_root / child, is_dir,
                                          members if is_dir else (files[child],), subdirs))
            if anchor != Path():
                containers[dst].add(lock.name)
    units.sort(key=lambda u: str(u.target))
    if not units:
        raise StagingError("Empty publication plan")
    targets = [os.path.normcase(str(u.target)) for u in units]
    if len(set(targets)) != len(targets):
        raise StagingError("Duplicate publication target")
    return tuple(units), containers


def _object_identity(path):
    _check_path(path)
    info = _checked_stat(path)
    if not info.st_ino:
        raise StagingError("Publication object identity unavailable")
    return [info.st_dev, info.st_ino]


def _exists(path):
    _check_path(path)
    try:
        _checked_stat(path)
        return True
    except FileNotFoundError:
        return False


def _verify_unit(unit, path, identity):
    if _object_identity(path) != identity:
        raise StagingError("Publication object identity changed")
    if unit.directory:
        verify_staged_directory(path, unit.files, unit.dirs)
    else:
        info = _checked_stat(path)
        _, digest = _hash_source(path, _signature(info))
        expected, = unit.files
        if (info.st_size, digest) != (expected.size, expected.sha256):
            raise StagingError("Publication file integrity mismatch")


def _positions(units, containers, identities):
    if (not isinstance(identities, list) or len(identities) != len(units) or
            any(not isinstance(i, list) or len(i) != 2 or
                any(type(v) is not int or v < 0 for v in i) or not i[1]
                for i in identities)):
        raise StagingError("Invalid publication identities")
    for path, allowed in containers.items():
        if _exists(path):
            if not stat.S_ISDIR(_checked_stat(path).st_mode):
                raise StagingError("Invalid publication container")
            if {p.name for p in path.iterdir()} - allowed:
                raise StagingError("Unexpected publication contents")
    result = []
    for unit, identity in zip(units, identities, strict=True):
        source, target = _exists(unit.source), _exists(unit.target)
        if source == target:
            raise StagingError("Publication unit missing or target occupied")
        path = unit.target if target else unit.source
        _verify_unit(unit, path, identity)
        result.append(target)
    return tuple(result)


def _make_parent(path):
    _check_path(path)
    if not _exists(path):
        _make_parent(path.parent)
        path.mkdir()
        _sync_directory(path.parent)
    if not stat.S_ISDIR(_checked_stat(path).st_mode):
        raise StagingError("Publication parent is not a directory")


def _fresh_source_review(entries, data, destination, database_inventory, queue_locks):
    """Check trusted discovery after partial publication, ignoring only occupancy.
    
    No destination is taken from a journal. Normal preparation still refuses
    occupied targets. Recovery additionally checks every moved object identity.
    """
    entries = tuple(entries)
    active = tuple(e for e in entries if not e.retained)
    retained = tuple(e for e in entries if e.retained)
    inventory = {Path(k): tuple(v) for k, v in (database_inventory or {}).items()}
    if inventory.keys() - {e.source for e in active}:
        raise StagingError("Unknown database inventory")
    items = []
    for index, entry in enumerate(active):
        expected = _TARGETS.get(entry.category)
        if (expected is None or entry.destination != destination / expected or
                entry.source_state != "present" or _overlap(entry.source, destination)):
            raise StagingError("Unsafe recovery plan")
        _check_path(entry.source)
        _check_path(entry.destination)
        for other in active[:index]:
            if _overlap(entry.source, other.source) or _overlap(entry.destination, other.destination):
                raise StagingError("Conflicting recovery plan")
        for other in retained:
            if _overlap(entry.source, other.source) or _overlap(entry.destination, other.source):
                raise StagingError("Retained storage overlaps recovery")
        items.append(_review_one(entry, inventory.get(entry.source, ()), queue_locks))
    if [_plan_record(item, destination) for item in items] != data["planned"]:
        raise StagingError("Source or migration plan changed since preparation")
    return MigrationReview(tuple(items), retained, (), 0, None)


def publish_prepared_migration(root, entries, *, destination, staging_parent,
                               owner_guard, schema_validator, database_inventory=None,
                               queue_locks=None):
    """Publish a verified prepared transaction; durable intent precedes all moves.

    A failed or interrupted move leaves publishing state, never a successful
    commit. Recovery must run before loading any live state. No production
    callers are authorized until the application supplies real writer proof.
    """
    destination, staging_parent = Path(destination).absolute(), Path(staging_parent).absolute()
    entries = tuple(entries)
    database_inventory = {Path(k): tuple(v) for k, v in (database_inventory or {}).items()}
    prepared = revalidate_prepared_migration(root, entries, destination=destination,
        staging_parent=staging_parent, owner_guard=owner_guard, schema_validator=schema_validator,
        database_inventory=database_inventory, queue_locks=queue_locks)
    root, data = _read_manifest(prepared.directory, staging_parent)
    if data["state"] != "prepared":
        raise StagingError("Transaction not prepared")
    stages = _read_stages(root, data)
    review = prepared.review
    units, containers = _publication_layout(review, stages, data["stages"], destination, queue_locks)
    identities = [_object_identity(u.source) for u in units]
    if any(_positions(units, containers, identities)):
        raise StagingError("Unexpected already published unit")
    _owners(review, destination, queue_locks, owner_guard)
    data["publication_identities"] = identities
    data["state"] = "publishing"
    _write_journal(root, data)
    for unit, identity in zip(units, identities, strict=True):
        _owners(review, destination, queue_locks, owner_guard)
        _verify_unit(unit, unit.source, identity)
        _make_parent(unit.target.parent)
        _check_path(unit.target)
        _move_no_replace(unit.source, unit.target)
    _owners(review, destination, queue_locks, owner_guard)
    # Do not commit bytes from a stale source, even if the staged bytes are
    # internally consistent. Fresh review ignores only target occupancy.
    fresh = _fresh_source_review(entries, data, destination, database_inventory, queue_locks)
    _owners(fresh, destination, queue_locks, owner_guard)
    if not all(_positions(units, containers, identities)):
        raise StagingError("Publication incomplete")
    _owners(fresh, destination, queue_locks, owner_guard)
    data["state"] = "committed"
    _write_journal(root, data)
    _, recorded = _read_manifest(root, staging_parent)
    if recorded != data:
        raise StagingError("Committed journal readback mismatch")
    _owners(fresh, destination, queue_locks, owner_guard)
    # This is a byte-publication marker only, not startup authorization.
    return TransactionInspection("committed", len(stages))


def verify_committed_publication(root, entries, *, destination, staging_parent,
                                 owner_guard, database_inventory=None, queue_locks=None):
    """Strict pre-activation byte readback, not a production activation gate.

    Only trusted current discovery and continuous owner proof may be used.
    Original source is retained and must still match the recorded plan. A
    changed source or target, missing unit, or journal residue blocks reuse.
    This does not certify application schemas or allow startup on its own.
    """
    destination, staging_parent = Path(destination).absolute(), Path(staging_parent).absolute()
    if staging_parent != destination / "backups":
        raise StagingError("Unexpected transaction parent")
    entries = tuple(entries)
    root, data = _read_manifest(root, staging_parent)
    if data["state"] != "committed":
        raise StagingError("No committed publication")
    _entry_owners(entries, destination, queue_locks, owner_guard)
    review = _fresh_source_review(entries, data, destination, database_inventory, queue_locks)
    _owners(review, destination, queue_locks, owner_guard)
    stages = _read_stages(root, data, verify=False)
    units, containers = _publication_layout(review, stages, data["stages"], destination, queue_locks)
    if not all(_positions(units, containers, data.get("publication_identities"))):
        raise StagingError("Committed publication incomplete")
    _, recorded = _read_manifest(root, staging_parent)
    if recorded != data:
        raise StagingError("Committed journal changed during verification")
    _owners(review, destination, queue_locks, owner_guard)
    return TransactionInspection("committed", len(stages))


def rollback_interrupted_publication(root, entries, *, destination, staging_parent,
                                    owner_guard, schema_validator, database_inventory=None,
                                    queue_locks=None):
    """Restore a partially published transaction to its original private stage.

    Reacquire actual writer exclusion first. Never remove a foreign target,
    overwrite a stage, or roll back a committed transaction. If a unit or source
    changed, leave all remaining data intact and require explicit resolution.
    """
    if not callable(owner_guard) or not callable(schema_validator):
        raise StagingError("Missing application migration proof")
    destination, staging_parent = Path(destination).absolute(), Path(staging_parent).absolute()
    if staging_parent != destination / "backups":
        raise StagingError("Unexpected transaction parent")
    root, data = _read_manifest(root, staging_parent)
    if data["state"] != "publishing":
        raise StagingError("No interrupted publication")
    entries = tuple(entries)
    database_inventory = {Path(k): tuple(v) for k, v in (database_inventory or {}).items()}
    _entry_owners(entries, destination, queue_locks, owner_guard)
    review = _fresh_source_review(entries, data, destination, database_inventory, queue_locks)
    _owners(review, destination, queue_locks, owner_guard)
    stages = _read_stages(root, data, verify=False)
    units, containers = _publication_layout(review, stages, data["stages"], destination, queue_locks)
    identities = data.get("publication_identities")
    positions = _positions(units, containers, identities)
    for unit, identity, live in reversed(tuple(zip(units, identities, positions, strict=True))):
        _owners(review, destination, queue_locks, owner_guard)
        if live:
            _verify_unit(unit, unit.target, identity)
            _check_path(unit.source)
            _move_no_replace(unit.target, unit.source)
    if any(_positions(units, containers, identities)):
        raise StagingError("Rollback incomplete")
    for item, stage in zip(review.items, stages, strict=True):
        _validate_copy(item, stage, schema_validator)
        _owners(review, destination, queue_locks, owner_guard)
    fresh = _fresh_source_review(entries, data, destination, database_inventory, queue_locks)
    _owners(fresh, destination, queue_locks, owner_guard)
    data.pop("publication_identities")
    data["state"] = "prepared"
    _write_journal(root, data)
    if inspect_transaction(root, staging_parent=staging_parent).state != "prepared":
        raise StagingError("Rolled back journal failed readback")
    _owners(fresh, destination, queue_locks, owner_guard)
    return TransactionInspection("prepared", len(stages))
