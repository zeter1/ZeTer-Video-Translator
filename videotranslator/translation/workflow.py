"""Queue boundary for manual, local-first translation jobs."""
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from videotranslator.recovery.translation import translation_segment_key, load_translation_checkpoint
from .external_contract import _require, _text
from .external_store import ExternalStore, build_manifest, fingerprint


class Outcome(Enum):
    WAITING = "WAITING_EXTERNAL_TRANSLATION"

    def __bool__(self):
        return False


WAITING = Outcome.WAITING


def metadata(store):
    with store._transaction() as db:
        row = db.execute("SELECT id,metadata FROM job").fetchone()
        return row[0], json.loads(row[1])


def registry(root):
    jobs = {}
    for path in (Path(root)/"external-v1").glob("*.sqlite"):
        if path.is_symlink() or not path.stat().st_size:
            continue
        store = ExternalStore(path)
        try:
            jid, info = metadata(store)
        except sqlite3.OperationalError as exc:
            if str(exc) != "no such table: job":
                raise
            continue  # interrupted first create, no committed state
        jobs[jid] = store, Path(info["video"])
    return jobs


def _legacy(path, video, target, lang, rows):
    """Only import exact matches as unconfirmed suggestions. Never rewrite legacy."""
    if not path.exists():
        return {}, {}, ""
    try:
        _require(path.stat().st_size <= 16*1024*1024, "legacy limit")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        _require(data["schema_version"] == 1 and data["target_language"] == target
                 and data["source_language"] == lang
                 and os.path.normcase(data["input"]["path"]) == os.path.normcase(str(video)),
                 "legacy identity")
        flags = {}
        values = load_translation_checkpoint(path, annotations=flags)
        keys = set()
        for row in data["segments"]:
            key = translation_segment_key(row["start"], row["end"], row["source"])
            _require(row["key"] == key and key not in keys, "legacy key")
            keys.add(key)
        accepted, notes = {}, {}
        for x in rows:
            key = translation_segment_key(x.start_ms/1000, x.end_ms/1000, x.source)
            if _text(values.get(key)):
                accepted[x.id] = values[key]
                notes[x.id] = flags[key]
        return accepted, notes, "Старый перевод без SHA. Сверьте строки и источник перед подтверждением."
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError, OverflowError):
        return {}, {}, "Старая копия не прошла проверку и сохранена без изменений."


class Job:
    def __init__(self, root, video, target, stream, cancel):
        self.video = Path(video).absolute()
        self.target = target
        self.stream = stream
        key = json.dumps([os.path.normcase(str(self.video)), target, stream])
        directory = Path(root)/"external-v1"
        directory.mkdir(parents=True, exist_ok=True)
        self.store = ExternalStore(directory/(hashlib.sha256(key.encode()).hexdigest()+".sqlite"), cancel)
        self.sha = fingerprint(self.video, cancel)
        self.snapshot = None
        if self.store.path.exists() and self.store.path.stat().st_size:
            with self.store._transaction() as db:
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='job'").fetchone()
            if exists:
                self.snapshot = self.store.read()
                _require(self.snapshot.manifest.source_fingerprint == self.sha,
                         "Видео изменилось. Сохраните его под новым именем.")
                self.info = metadata(self.store)[1]

    def cached(self):
        if not self.snapshot:
            return None
        m = self.snapshot.manifest
        segments = [dict(start=x.start_ms/1000, end=x.end_ms/1000, text=x.source) for x in m.segments]
        return dict(language=m.source_language, text=" ".join(x.source for x in m.segments),
                    segments=segments), {}

    def capture(self, lang, segments, duration, old):
        if not self.snapshot:
            rows = [(round(x["start"]*1000), round(x["end"]*1000), x["text"].strip())
                    for x in segments if x.get("text", "").strip()]
            _require(len(rows) <= 10000, f"Распознано {len(rows)} строк. Лимит 10000. ASR сохранён отдельно.")
            m = build_manifest(self.video, lang, self.target, rows, expected_fingerprint=self.sha,
                               max_rows=1, context_rows=0, max_chars=20000, cancel=self.store.cancel)
            values, flags, notice = _legacy(old, self.video, self.target, lang, m.segments)
            self.info = dict(video=str(self.video), duration=duration, stream=self.stream,
                             flags=flags, notice=notice)
            self.snapshot = self.store.create(m, self.video, metadata=self.info, initial=values)
        return self.snapshot

    def guard(self):
        rows = self.store.confirmed_rows(self.video, self.snapshot.generation)
        if self.info["flags"]:
            with self.store._transaction() as db:
                original = self.store._load(db, 0)
            values = dict(original.translations)
            for x, row in zip(original.manifest.segments, rows):
                flags = self.info["flags"].get(x.id)
                if flags and row["source"] == x.source and row["translated"] == values.get(x.id):
                    row.update(flags)
        return rows

    def adaptation(self, pauses):
        """One optional review for unusually long freezes. Explicit reconfirmation accepts the pause."""
        from .exchange import prepare
        plan = self.snapshot.plan or {}
        if plan.get("mode") == "adapt":
            return False
        segments = self.snapshot.manifest.segments
        selected = {segments[i-1].id for p in pauses or [] if p.get("duration", 0) >= 1.5
                    for i in p.get("segments", []) if type(i) is int and 1 <= i <= len(segments)}
        if not selected:
            return False
        prepare(self.store, self.video, self.snapshot.generation, mode="adapt",
                glossary=plan.get("glossary", ""), selected=selected)
        return True

    def require_voice(self, translator):
        from videotranslator.models.catalog import voice_model
        _require(self.target == "ru", "Для этого языка пока нет проверенного локального голоса")
        if translator.audio_settings.get("voice_mode") == "edge":
            from videotranslator.config import get_voice_options
            voice = translator.selected_voice
            _require(voice in get_voice_options("Русский").values(), "Этот голос Edge недоступен")
            # Scope a repeat permission to this exact confirmed revision, source,
            # selected voice and synthesis settings. Preferences alone never grant it.
            snapshot = getattr(self, "snapshot", None)
            if snapshot is not None and snapshot.confirmed:
                payload = [snapshot.manifest.job_id, snapshot.generation,
                           snapshot.manifest.source_fingerprint, voice, snapshot.translations,
                           self.info.get("flags", {}), translator.audio_settings]
                translator._edge_consent_scope = hashlib.sha256(
                    json.dumps(payload, sort_keys=True, ensure_ascii=False,
                               separators=(",", ":")).encode("utf-8")).hexdigest()
            confirm = getattr(translator, "confirm_edge", None)
            _require(callable(confirm) and confirm(self.video.name, voice) is True,
                     "Отправка текста в Microsoft не разрешена. Озвучка остановлена.")
            return
        voice = translator.audio_settings["preferred_piper_voice"]
        item = voice_model(voice)
        _require(item is not None, "Выберите русский голос из раздела «Модели»")
        translator._locked_piper = voice
        identity = translator._resolve_piper_cache_identity(report_substitution=False)
        _require(identity["resolved_voice_id"] == voice, "Выбранный голос не найден. Установите его в разделе «Модели».")
        path = Path(identity["model_path"])
        if item["engine"] == "silero":
            digest = fingerprint(path, self.store.cancel)[7:]
            _require(digest == item["sha256"], "Неизвестная версия Silero")
            translator.audio_settings["external_voice_sha"] = digest
            return
        pair = tuple(fingerprint(p, self.store.cancel)[7:] for p in (path, str(path)+".json"))
        # Earlier official rhasspy/piper-voices revision 3b9e4ab00c008a19c894f97bddf7f67b9b3ba6c3
        previous = {
            "piper-denis-ru": ("15fab56e11a097858ee115545d0f697fc2a316c41a291a5362349fb870411b0a",
                               "831c860dac0b5073eaa81610a0a638ec23d90a6cf8e5f871b4485c2cec3767c8"),
            "piper-dmitri-ru": ("f073356ebc4bd0f80c5af58df2953a5988bd5bdab1eb38635ce960b071fbefcb",
                                "667ef3117bc642c2892dff7690d8bdc8ca4228aeaa783b2dc1416df632855e0d"),
        }
        _require(pair in (previous.get(voice), (item["sha256"], item["config_sha256"])),
                 "Неизвестная версия голоса Piper")
        translator.audio_settings["external_voice_sha"] = pair[0]
