"""Opt-in release acceptance: real model operations in a disposable profile."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import traceback
import wave


def configure_probe_environment():
    value = os.environ.get("ZETER_MODEL_SELF_TEST_ROOT")
    if not value:
        raise RuntimeError("ZETER_MODEL_SELF_TEST_ROOT must name a new disposable directory")
    root = Path(value).resolve()
    root.mkdir(parents=True, exist_ok=False)
    for name, subdir in {
        "XDG_DATA_HOME": "data", "XDG_CONFIG_HOME": "config", "XDG_CACHE_HOME": "cache",
        "ARGOS_PACKAGES_DIR": "argos packages", "ARGOS_TRANSLATE_PACKAGE_DIR": "argos packages",
        "VIDEO_TRANSLATOR_MODELS_DIR": "модели", "VIDEO_TRANSLATOR_RUNTIME_DIR": "runtime",
        "HF_HOME": "hf", "STANZA_RESOURCES_DIR": "stanza", "TORCH_HOME": "torch",
    }.items():
        os.environ[name] = str(root / subdir)
    # Force CPU, test clean configuration, no existing user model can satisfy the gate.
    os.environ["ARGOS_DEVICE_TYPE"] = "cpu"
    os.environ["ARGOS_CHUNK_TYPE"] = "MINISBD"
    return root


def run_model_probe(root):
    from videotranslator.models.catalog import get_model
    from videotranslator.models.manager_v8 import RuntimeModelManager
    from videotranslator.translation.local.argos_engine import (
        ArgosEngine, OfflineArgosSentencizer, find_argos_translation,
        get_argos_translation_module,
    )
    from videotranslator.translation.local.marian_engine import MarianEngine
    from videotranslator.tts.piper import PiperVoice
    report = {"frozen": bool(getattr(sys, "frozen", False)), "checks": {}}
    path = root / "model-self-test.json"
    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    def check(name, run):
        report["checks"][name] = {"status": "RUNNING"}
        save()
        try:
            report["checks"][name] = {"status": "PASS", **run()}
        except Exception as exc:
            report["checks"][name] = {
                "status": "FAIL", "exception_type": type(exc).__name__,
                "message": str(exc), "traceback": traceback.format_exc(),
                "evidence": getattr(exc, "evidence", {}),
            }
        save()
    manager = RuntimeModelManager(root / "модели")
    def install(name):
        status = manager.install(name)
        if not status["installed"] or status["integrity"] != "ok":
            raise RuntimeError(f"Installation failed: {status}")
        return status
    def translate_argos():
        import argostranslate.settings
        if Path(argostranslate.settings.package_data_dir).resolve() != (root / "argos packages").resolve():
            raise RuntimeError("Argos store is not isolated")
        install("argos-en-ru")
        engine = ArgosEngine()
        if not engine.available("en", "ru"):
            raise RuntimeError("Argos installed a package but did not construct a translation route")
        route = find_argos_translation(get_argos_translation_module(), "en", "ru")
        underlying = getattr(route, "underlying", None)
        if not isinstance(getattr(underlying, "sentencizer", None), OfflineArgosSentencizer):
            raise RuntimeError("Argos is not using the offline sentence splitter")
        text = engine.translate("Hello world. This is a test.", "en", "ru")
        if not re.search("[А-Яа-яЁё]", text):
            raise RuntimeError(f"Argos returned no Russian text: {text!r}")
        if len(OfflineArgosSentencizer(None).split_sentences("Hello world. This is a test.")) != 2:
            raise RuntimeError("Argos sentence splitter did not preserve both sentences")
        return {"text": text, "sentence_splitter": "offline_bounded"}
    def translate_marian():
        status = install("marian-en-ru")
        text = MarianEngine(status["path"]).translate("Hello world. This is a test.", "en", "ru")
        if not re.search("[А-Яа-яЁё]", text):
            raise RuntimeError(f"Marian returned no Russian text: {text!r}")
        return {"text": text}
    def synthesize(slug):
        item = get_model(f"piper-{slug}-ru")
        status = install(item["id"])
        target = root / f"{slug}.wav"
        PiperVoice().synthesize("Проверка русского голоса.", Path(status["path"]) / item["filename"], target)
        with wave.open(str(target), "rb") as wav:
            frames, rate = wav.getnframes(), wav.getframerate()
        if frames <= 0 or rate <= 0:
            raise RuntimeError("Empty PCM audio")
        return {"frames": frames, "sample_rate": rate}
    check("argos-en-ru", translate_argos)
    check("marian-en-ru", translate_marian)
    for slug in ("dmitri", "denis", "irina", "ruslan"):
        check(f"piper-{slug}-ru", lambda slug=slug: synthesize(slug))
    return 0 if all(row["status"] == "PASS" for row in report["checks"].values()) else 1
