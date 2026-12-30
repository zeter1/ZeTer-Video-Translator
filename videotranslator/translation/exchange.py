"""Versioned offline Qwen plans. No paths or dispatch decisions from imported data."""
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import zipfile

from .external_contract import (
    Batch, ContractError, MAX_RESULT_BYTES, MAX_TASK_BYTES, _envelope, _index,
    _render_task, _require, _text, decode_result, normalize_result, validate_result,
)
from .external_store import _id


@dataclass(frozen=True)
class Profile:
    input_chars: int = 24000
    input_bytes: int = 64000
    output_chars: int = 12000
    output_bytes: int = 32000
    rows: int = 100
    reserve: int = 20
    service: str = "qwen"

    def __post_init__(self):
        _require(self.service in ("qwen","chatgpt"), "Неизвестный сервис")
        for value, cap in zip(asdict(self).values(), (MAX_TASK_BYTES, MAX_TASK_BYTES,
                             MAX_RESULT_BYTES, MAX_RESULT_BYTES, 1000, 90)):
            _require(type(value) is int and 0 <= value <= cap, "Некорректный лимит Qwen")
        _require(all(self.limit(k) > 0 for k in asdict(self) if k not in ("reserve", "service")),
                 "Слишком малый бюджет с учётом резерва")

    def limit(self, name):
        return getattr(self, name) * (100-self.reserve) // 100


POLICY = dict(name="qwen_web", version=1, estimator="utf8-upper-proxy-v1", expansion=2.5,
              source="CP76 2026-12-30", model="Qwen4-Max", tier="Free", mode="thinking",
              input_tokens=None, output_tokens=None, status="provisional", kind="soft")


def defaults(service):
    if service == "chatgpt":
        return Profile(40000, 120000, 18000, 54000, 140, 25, service)
    return Profile(service=service)


def policy(profile):
    if profile.service == "chatgpt":
        return dict(POLICY, name="chatgpt_codex", model="ChatGPT/CODEX", tier="unknown",
                    mode="manual", source="Local conservative estimate")
    return POLICY


def batches(s):
    if s.plan is None:
        return _index(s.manifest)[1]
    return {p["id"]: Batch(p["id"], tuple(p["active"]), tuple(p["context"]))
            for p in s.plan["parts"]}


def measure(m, b, segments, order, glossary, drafts, profile):
    md = _render_task(m, b, segments, order, None, glossary, drafts, profile.service).encode()
    shape = dict(_envelope(m, b.id), segments=[dict(id=k, translation="") for k in b.segment_ids])
    wrapper = "```json\n" + json.dumps(shape, indent=2, ensure_ascii=False) + "\n```"
    chars, size = len(wrapper), len(wrapper.encode())
    for k in b.segment_ids:
        source = segments[k].source
        escaped = json.dumps(source, ensure_ascii=False)[1:-1]
        n = math.ceil(max(len(escaped), len(drafts.get(k, ""))) * POLICY["expansion"])
        chars += n
        size += max(3*n, math.ceil(len(escaped.encode()) * POLICY["expansion"]))
    metrics = dict(input_chars=len(md.decode()), input_bytes=len(md),
                   output_chars=chars, output_bytes=size)
    _require(all(v <= profile.limit(k) for k, v in metrics.items())
             and len(b.segment_ids) <= profile.limit("rows"), "part too large")
    return md, dict(metrics, estimated_tokens=[len(md), size], sha256=hashlib.sha256(md).hexdigest())


def make_plan(s, profile, mode, glossary="", selected=None):
    m = s.manifest
    seg, _ = _index(m)
    order = {k: i for i, k in enumerate(seg)}
    keys = list(seg)
    _require(mode in ("full", "missing", "review", "adapt"), "invalid mode")
    _require(not glossary or (_text(glossary) and len(glossary) <= 1500), "invalid glossary")
    ids = list(s.missing_ids) if mode == "missing" else keys
    if selected is not None:
        _require(set(selected) <= set(ids), "invalid selection")
        ids = [k for k in ids if k in selected]
    _require(ids, "Нет строк для экспорта")
    drafts = dict(s.translations) if mode in ("review", "adapt") else {}
    if mode in ("review", "adapt"):
        _require(all(k in drafts for k in ids), "Не хватает перевода")
    parts = []
    pos = 0
    while pos < len(ids):
        bid = _id("b")

        def candidate(end, context=(), terms=glossary):
            b = Batch(bid, tuple(ids[pos:end]), tuple(context))
            try:
                _, metrics = measure(m, b, seg, order, terms, drafts, profile)
            except ContractError:
                return None
            return dict(metrics, id=bid, active=list(b.segment_ids), context=list(context),
                        terms=bool(terms), number=len(parts)+1)

        # Monotone search without context. Fill remaining space with neighbours.
        lo, hi = pos, min(pos + profile.limit("rows"), len(ids))
        while lo < hi:
            mid = (lo + hi + 1)//2
            if candidate(mid, terms=""):
                lo = mid
            else:
                hi = mid-1
        _require(lo > pos, f"{ids[pos]} не помещается. Исправьте текст или увеличьте лимит.")
        if lo < len(ids):
            for cut in range(lo, max(pos, lo - (lo-pos)//5 - 1), -1):
                prev, nxt = seg[ids[cut-1]], seg[ids[cut]]
                if nxt.start_ms-prev.end_ms >= 1500 or prev.source.rstrip().endswith((".", "!", "?", "。")):
                    lo = cut
                    break
        left, right = order[ids[pos]], order[ids[lo-1]]
        nearby = [keys[i] for i in (left-1, right+1, left-2, right+2) if 0 <= i < len(keys)]
        part = candidate(lo) or candidate(lo, terms="")
        for count in range(len(nearby), 0, -1):
            richer = candidate(lo, nearby[:count], glossary if part["terms"] else "")
            if richer:
                part = richer
                break
        parts.append(part)
        pos = lo
    _require([k for p in parts for k in p["active"]] == ids, "invalid coverage")
    return dict(id=_id("p"), policy=policy(profile), profile=asdict(profile), mode=mode, glossary=glossary,
                revision=m.transcript_revision, job=m.job_id, parts=parts, drafts=drafts)


def prepare(store, video, generation, profile=None, *, mode="full", glossary="", selected=None):
    with store._transaction(write=True) as conn:
        s = store._current(conn, video, generation)
        old = s.plan
        profile = profile or (Profile(**old["profile"]) if old else Profile())
        if old and old["mode"] == mode and Profile(**old["profile"]) == profile and old["glossary"] == glossary:
            active = [k for p in old["parts"] for k in p["active"]]
            expected = selected if selected is not None else (
                s.missing_ids if mode == "missing" else [x.id for x in s.manifest.segments])
            if set(active) == set(expected) and (not old["drafts"] or old["drafts"] == dict(s.translations)):
                return s
        plan = make_plan(s, profile, mode, glossary, selected)
        updated = replace(s, generation=s.generation+1, plan=plan,
                          confirmed=False if mode == "adapt" else s.confirmed)
        store._append(conn, updated)
        return updated


def render(s):
    plan = s.plan
    m = s.manifest
    _require(plan and plan["policy"] == policy(Profile(**plan["profile"])) and plan["revision"] == m.transcript_revision
             and plan["job"] == m.job_id, "stale export plan")
    seg, _ = _index(m)
    order = {k: i for i, k in enumerate(seg)}
    index = batches(s)
    for p in plan["parts"]:
        md, metrics = measure(m, index[p["id"]], seg, order,
                              plan["glossary"] if p["terms"] else "", plan["drafts"],
                              Profile(**plan["profile"]))
        _require(all(p[k] == v for k, v in metrics.items()), "export plan drift")
        yield md


def publish(s, destination, cancel=lambda: False):
    dest = Path(destination)
    n = len(s.plan["parts"])
    ext = ".zip" if n > 1 else ".md"
    _require(dest.suffix.lower() == ext, f"Нужен файл {ext}")
    names = [f"part_{i:03}_of_{n:03}.md" for i in range(1, n+1)]
    fd, tmp = tempfile.mkstemp(dir=dest.parent, suffix=".partial")
    try:
        with os.fdopen(fd, "w+b") as f:
            if n == 1:
                f.write(next(render(s)))
                f.seek(0)
                _require(f.read() == next(render(s)), "MD readback failed")
            else:
                with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
                    for name, md in zip(names, render(s), strict=True):
                        if cancel():
                            raise InterruptedError()
                        z.writestr(name, md)
                with zipfile.ZipFile(f) as z:
                    _require(z.namelist() == names, "ZIP index error")
                    for name, md in zip(names, render(s), strict=True):
                        _require(z.read(name) == md, "ZIP verification failed")
            f.flush()
            os.fsync(f.fileno())
            size = os.fstat(f.fileno()).st_size
        if cancel():
            raise InterruptedError()
        if os.name == "nt":
            os.rename(tmp, dest)  # refuses existing target on Windows
        else:
            os.link(tmp, dest)
        return size
    finally:
        Path(tmp).unlink(missing_ok=True)


class Preview:
    def __init__(self):
        self.errors = []
        self.details = []
        self.conflicts = {}
        self.jobs = {}
        self.changes = defaultdict(dict)
        self.repeated = self.partial = 0

    def apply(self, resolutions=None, cancel=lambda: False):
        resolutions = resolutions or {}
        for key, value in resolutions.items():
            _require(value in self.conflicts[key], "unreviewed conflict")
        committed = []
        for jid, (store, video, s, _) in self.jobs.items():
            if cancel():
                raise InterruptedError()
            changes = self.changes[jid].copy()
            changes.update({k: v for (j, k), v in resolutions.items() if j == jid})
            if changes:
                committed.append(store.edit_translations(changes, video, s.generation, manual=False))
        return committed


def preview(jobs, files, cancel=lambda: False):
    """jobs is a trusted local ID -> (store, source) map. Only one snapshot per job."""
    pv = Preview()
    seen = defaultdict(dict)
    total = 0
    for i, item in enumerate(files):
        if cancel():
            raise InterruptedError()
        _require(i < 10000, "Слишком много файлов")
        name = "Буфер"
        try:
            if isinstance(item, Path):
                name = item.name
                _require(item.suffix.lower() == ".json" and item.is_file(), "Нужен JSON")
                with item.open("rb") as f:
                    item = f.read(MAX_RESULT_BYTES+1)
            total += len(item)
            _require(total <= 64*1024*1024, "Импортируйте меньшими группами")
            data = decode_result(normalize_result(item))
            jid = data["job_id"]
            _require(jid in jobs, "Чужое задание")
            if jid not in pv.jobs:
                store, video = jobs[jid]
                s = store.read()
                store._check_source(s.manifest, video)
                pv.jobs[jid] = store, video, s, batches(s)
                seen[jid].update({k: [v] for k, v in s.translations})
            _, _, s, index = pv.jobs[jid]
            result = validate_result(data, s.manifest, index)
            pv.partial += int(not result.complete)
            part = next((p["number"] for p in (s.plan or {}).get("parts", []) if p["id"] == result.batch_id), 1)
            pv.details.append(f"{name} → {jobs[jid][1].name} · часть {part} · пропущено {len(result.missing_ids)}")
            for key, value in result.translations:
                options = seen[jid].setdefault(key, [])
                if value in options:
                    pv.repeated += 1
                elif options:
                    options.append(value)
                    pv.conflicts[jid, key] = tuple(options)
                    pv.changes[jid].pop(key, None)
                else:
                    options.append(value)
                    pv.changes[jid][key] = value
        except (ValueError, OSError) as exc:
            pv.errors.append(f"{name} · {exc}")
        if total > 64*1024*1024:
            break
    return pv
