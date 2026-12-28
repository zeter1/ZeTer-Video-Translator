"""Private hosted Windows Qwen smoke. No user store, release, or native isolation claim."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import wave
import zipfile

ROOT = Path(os.environ["RUNNER_TEMP"]) / "zvt-qwen-smoke"
EVIDENCE = ROOT / "evidence"
CHECKOUT = "af43922c5366034e92024c852fbfd983ae758bd1"
ARTIFACTS = {
    17996075638: "915ffbbb32489605c2144850fc700301588a415a8a7ce92a0ba46e6a151f582d",
    17996095670: "814df53ed7e27dc0784a94221f1a8536f4a906def52de07d37e18fadde123ca7",
}
TEXT = "Сегодня хороший день. Мы проверяем качество русской речи."
VOICES = ("vivian", "serena", "ryan", "aiden", "ono_anna")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(*args):
    subprocess.run([str(x) for x in args], check=True)


def restore():
    ROOT.mkdir()
    EVIDENCE.mkdir()
    token = os.environ["GH_TOKEN"]
    for ident, expected in ARTIFACTS.items():
        archive = ROOT / f"{ident}.zip"
        run("curl.exe", "--fail", "--silent", "--show-error", "--location",
            "--proto", "=https", "--proto-redir", "=https", "--max-time", "120",
            "--max-filesize", "1048576", "-H", f"Authorization: Bearer {token}",
            "-H", "Accept: application/vnd.github+json", "-o", archive,
            f"https://api.github.com/repos/zeter1/ZeTer-Video-Translator/actions/artifacts/{ident}/zip")
        if digest(archive) != expected:
            raise RuntimeError("Prior evidence archive hash mismatch")
        with zipfile.ZipFile(archive) as z:
            allowed = ({"qwen_custom.json", "qwen_base.json", "chatterbox-inventory.json"}
                       if ident == 17996075638 else
                       {"build-tools-lock.txt", "requirements-lock.txt", "checkout.txt",
                        "source-build.txt", "wheel-metadata.json"})
            if set(z.namelist()) != allowed or len(z.namelist()) != len(allowed):
                raise RuntimeError("Unexpected evidence files")
            for name in allowed:
                (ROOT / name).write_bytes(z.read(name))
    if (ROOT / "checkout.txt").read_text().strip() != CHECKOUT:
        raise RuntimeError("Lock checkout mismatch")


def wheel_notice_entries(wheel):
    return [item.filename for item in wheel.infolist() if not item.is_dir() and
            (any(k in Path(item.filename).name.lower() for k in
                 ("license", "licence", "notice", "copying", "copyright")) or
             ".dist-info/licenses/" in item.filename.lower())]


def prepare():
    if sys.version_info[:3] != (3, 13, 17) or sys.maxsize < 2**32:
        raise RuntimeError("Expected CPython 3.13.17 x64")
    run(sys.executable, "-m", "venv", ROOT / "venv")
    py = ROOT / "venv" / "Scripts" / "python.exe"
    pip = (py, "-m", "pip", "--isolated")
    run(*pip, "install", "--disable-pip-version-check", "--only-binary=:all:",
        "--require-hashes", "--index-url", "https://pypi.org/simple",
        "-r", ROOT / "build-tools-lock.txt")
    wheels = ROOT / "wheels"
    wheels.mkdir()
    lines = (ROOT / "requirements-lock.txt").read_text().splitlines()
    if len(lines) != 89 or any(not re.fullmatch(r"[a-z0-9_-]+==[^\s]+ --hash=sha256:[0-9a-f]{64}", s) for s in lines):
        raise RuntimeError("Unexpected prior lock")
    for group, index in (("cpu", "https://download.pytorch.org/whl/cpu"),
                         ("pypi", "https://pypi.org/simple")):
        selected = [s for s in lines if not s.startswith("sox==") and
                    (s.startswith(("torch==", "torchaudio==")) == (group == "cpu"))]
        lock = ROOT / f"{group}.txt"
        lock.write_text("\n".join(selected) + "\n", encoding="ascii")
        run(*pip, "download", "--disable-pip-version-check", "--no-cache-dir",
            "--no-deps", "--only-binary=:all:", "--require-hashes",
            "--index-url", index, "--dest", wheels, "-r", lock)
    source = ROOT / "sox-1.5.0.tar.gz"
    run("curl.exe", "--fail", "--silent", "--show-error", "--proto", "=https",
        "--max-time", "120", "--max-filesize", "1048576", "-o", source,
        "https://files.pythonhosted.org/packages/3d/a2/d8e0d8fd7abf509ead4a2cb0fb24e5758b5330166bf9223d5cb9f98a7e8d/sox-1.5.0.tar.gz")
    if digest(source) != "12c7be5bb1f548d891fe11e82c08cf5f1a1d74e225298f60082e5aeb2469ada0":
        raise RuntimeError("SoX source mismatch")
    # Prior wheel was built without a fixed timestamp; only this exact source is rebuilt.
    os.environ["SOURCE_DATE_EPOCH"] = "1767225600"
    run(*pip, "wheel", "--disable-pip-version-check", "--no-index",
        "--no-deps", "--no-build-isolation", "--wheel-dir", wheels, source)
    metadata = json.loads((ROOT / "wheel-metadata.json").read_text())
    actual = {p.name: p for p in wheels.glob("*.whl")}
    expected = {r["filename"]: r for r in metadata["wheels"]}
    if len(expected) != 89 or actual.keys() != expected.keys():
        raise RuntimeError("Wheelhouse inventory differs")
    sox_hash = None
    notices = []
    for name, row in expected.items():
        p = actual[name]
        h = digest(p)
        if row["name"] == "sox":
            sox_hash = h
        elif h != row["sha256"] or p.stat().st_size != row["size_bytes"]:
            raise RuntimeError(f"Wheel mismatch: {name}")
        with zipfile.ZipFile(p) as z:
            entries = wheel_notice_entries(z)
        notices.append({"wheel": name, "sha256": h, "license_metadata": row["license_expression"] or row["license"],
                        "license_classifiers": row["license_classifiers"], "notice_entries": entries})
    if not sox_hash:
        raise RuntimeError("Missing rebuilt SoX")
    (EVIDENCE / "wheel-notice-inventory.json").write_text(json.dumps(notices, indent=2), encoding="utf-8")
    final_lock = ROOT / "smoke-lock.txt"
    final_lock.write_text("\n".join(f"sox==1.5.0 --hash=sha256:{sox_hash}" if s.startswith("sox==") else s
                                    for s in lines) + "\n", encoding="ascii")
    (EVIDENCE / "smoke-lock.txt").write_bytes(final_lock.read_bytes())
    run(*pip, "install", "--disable-pip-version-check", "--no-index", "--no-deps",
        "--only-binary=:all:", "--require-hashes", "--find-links", wheels, "-r", final_lock)
    run(*pip, "check")


def model(engine):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from videotranslator.models.local_manifest import ModelFile, verify_model_file
    pin = json.loads((ROOT / f"{engine}.json").read_text())
    revisions = {"qwen_custom": "85e237c12c027371202489a0ec509ded67b5e4b5",
                 "qwen_base": "5d83992436eae1d760afd27aff78a71d676296fc"}
    if pin["engine"] != engine or pin["revision"] != revisions[engine] or pin["checkout"] != CHECKOUT or pin["license"] != "Apache-2.0":
        raise RuntimeError("Model identity mismatch")
    root = ROOT / engine
    root.mkdir()
    for r in pin["files"]:
        if r["name"] == "README.md":
            continue
        record = ModelFile(r["name"], r["url"], r["size_bytes"], r["sha256"])
        if record.url != f"https://huggingface.co/{pin['repo']}/resolve/{pin['revision']}/{record.name}":
            raise RuntimeError("Model URL mismatch")
        target = root / record.name
        target.parent.mkdir(parents=True, exist_ok=True)
        run("curl.exe", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
            "--proto-redir", "=https", "--max-time", "900", "--max-filesize", str(record.size_bytes),
            "-o", target, record.url)
        if not verify_model_file(target, record):
            raise RuntimeError(f"Model bytes mismatch: {record.name}")
        print("Verified", engine, record.name, record.size_bytes, flush=True)
    (EVIDENCE / f"{engine}-verified.json").write_text(json.dumps({
        "engine": engine, "revision": pin["revision"], "metadata_sha256": digest(ROOT / f"{engine}.json"),
        "all_required_files_verified": True}), encoding="utf-8")


def smoke(engine):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from videotranslator.models.local_manifest import ModelFile, verify_model_file
    from videotranslator.tts.local_contract import LocalTTSRequest
    from videotranslator.tts.qwen_runtime import _load_qwen_candidate
    from videotranslator.tts.clone_runtime import _pcm, _reference_duration
    from videotranslator.tts.local_worker import _validate_wav
    import numpy as np
    import psutil
    import torch

    if torch.version.cuda is not None:
        raise RuntimeError("Unexpected non-CPU Torch")
    torch.set_num_threads(min(4, os.cpu_count() or 1))
    root = ROOT / engine
    pin = json.loads((ROOT / f"{engine}.json").read_text())
    records = [ModelFile(r["name"], r["url"], r["size_bytes"], r["sha256"])
               for r in pin["files"] if r["name"] != "README.md"]
    if {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} != {r.name for r in records}:
        raise RuntimeError("Unexpected staged model file")
    for record in records:
        if not verify_model_file(root / record.name, record):
            raise RuntimeError("Staged model changed")
    reference = None
    extra = {}
    if engine == "qwen_base":
        reference = EVIDENCE / "qwen_custom-vivian.wav"
        _reference_duration(reference)
        # Entirely generated fixture, not a human voice sample or owner consent.
        extra = dict(reference_authorized=True, reference_sha256=digest(reference), reference_text=TEXT)
    for voice in (VOICES if engine == "qwen_custom" else ("reference",)):
        text = TEXT if engine == "qwen_custom" else "Это короткая проверка локального озвучивания."
        # Test-only request, no persisted user license receipt or user rights assertion.
        request = LocalTTSRequest(text=text, language="ru", engine=engine, voice=voice,
                                  model_sha256=digest(ROOT / f"{engine}.json"), model_version=pin["revision"],
                                  license_accepted=True, device="cpu", **extra)
        start = time.perf_counter()
        infer = _load_qwen_candidate(root, request, reference)
        load_seconds = time.perf_counter() - start
        start = time.perf_counter()
        raw = np.asarray(infer(text))
        seconds = time.perf_counter() - start
        pcm = _pcm(raw)
        out = EVIDENCE / f"{engine}-{voice}.wav"
        staged = out.with_suffix(".part")
        with wave.open(str(staged), "wb") as w:
            w.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            w.writeframes(pcm)
        _validate_wav(staged, 24000, lambda: None)
        staged.replace(out)
        duration = len(pcm) / 48000
        metrics = dict(engine=engine, voice=voice, text=text, model_revision=pin["revision"],
                       duration_s=duration, load_s=load_seconds, synthesis_s=seconds,
                       rtf=seconds/duration, peak_rss_bytes=psutil.Process().memory_info().peak_wset,
                       raw_peak=float(np.max(np.abs(raw))), clipping_fraction=float(np.mean(np.abs(raw) >= 1)),
                       wav_sha256=digest(out), native_network_denial=False, quality_listening="pending")
        (EVIDENCE / f"{engine}-{voice}.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(metrics, ensure_ascii=False), flush=True)
        del infer
        import gc
        gc.collect()


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "restore":
        restore()
    elif action == "prepare":
        prepare()
    elif action == "model" and sys.argv[2] in ("qwen_custom", "qwen_base"):
        model(sys.argv[2])
    elif action == "smoke" and sys.argv[2] in ("qwen_custom", "qwen_base"):
        smoke(sys.argv[2])
    else:
        raise SystemExit("Unknown action")
