"""Experimental baseline comparison using the existing production adapters.

Runs on an isolated Windows CI worker. Never uses the application model store.
Argos versioned archive hash is observed, not an independently trusted digest.
Python audit-hook network guard is not an OS-level firewall.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import time
from urllib.request import urlopen
import zipfile

from tools.local_mt_quality.evaluate import CORPUS, evaluate, save, validate_corpus

LIMIT = 500_000_000


def download(url, target, expected_size=None):
    if expected_size is not None and not 0 < expected_size <= LIMIT:
        raise ValueError("Invalid expected size")
    sha = hashlib.sha256()
    git = hashlib.sha1(f"blob {expected_size}\0".encode("ascii")) if expected_size else None
    size = 0
    with urlopen(url, timeout=60) as response, target.open("xb") as file:
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > (expected_size or LIMIT):
                raise RuntimeError("Download exceeds size limit")
            sha.update(chunk)
            if git:
                git.update(chunk)
            file.write(chunk)
    if not size or (expected_size is not None and size != expected_size):
        raise RuntimeError("Empty or truncated download")
    return {"size": size, "sha256": sha.hexdigest(), "git_blob": git.hexdigest() if git else None}


def verify_hf_entry(entry, actual):
    if entry["size"] != actual["size"]:
        raise RuntimeError("Size mismatch")
    if entry.get("lfs"):
        expected = entry["lfs"].get("oid")
        if not expected or actual["sha256"] != expected:
            raise RuntimeError("Pinned LFS SHA-256 mismatch")
    elif actual["git_blob"] != entry["oid"]:
        raise RuntimeError("Pinned Git blob mismatch")


def safe_archive(path, root):
    with zipfile.ZipFile(path) as archive:
        if sum(i.file_size for i in archive.infolist()) > 1_000_000_000:
            raise RuntimeError("Archive exceeds extraction limit")
        for entry in archive.infolist():
            if not (root / entry.filename).resolve().is_relative_to(root.resolve()):
                raise RuntimeError("Unsafe archive member")
            if (entry.external_attr >> 16) & 0o170000 == 0o120000:
                raise RuntimeError("Archive symlink forbidden")


def isolated_environment(root):
    for name in ("XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
                 "HF_HOME", "ARGOS_PACKAGES_DIR", "TORCH_HOME"):
        os.environ[name] = str(root / name.lower())
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1", ARGOS_DEVICE_TYPE="cpu",
                      CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="4",
                      MKL_NUM_THREADS="4")


def deny_network(report):
    report["python_network_attempts"] = []
    def hook(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            report["python_network_attempts"].append(event)
            raise RuntimeError(f"Network forbidden during inference: {event}")
    sys.addaudithook(hook)


def prepare_marian(root, item, report):
    from videotranslator.models.catalog import MARIAN_MODEL_FILES
    repo, rev = item["model_repo"], item["model_revision"]
    report.update(model=repo, revision=rev, integrity="PINNED_UPSTREAM_TREE")
    with urlopen(f"https://huggingface.co/api/models/{repo}/tree/{rev}", timeout=60) as response:
        entries = {e["path"]: e for e in json.load(response) if e["type"] == "file"}
    folder = root / "Модель с пробелами"
    folder.mkdir()
    report["sha256"] = {}
    report["model_bytes"] = 0
    for name in MARIAN_MODEL_FILES:
        entry = entries[name]
        result = download(f"https://huggingface.co/{repo}/resolve/{rev}/{name}",
                          folder / name, entry["size"])
        verify_hf_entry(entry, result)
        report["sha256"][name] = result["sha256"]
        report["model_bytes"] += result["size"]
    deny_network(report)
    import torch
    torch.set_num_threads(4)
    from videotranslator.translation.local.marian_engine import MarianEngine
    engine = MarianEngine(folder)
    return lambda text: engine.translate(text, "en", "ru") if text else ""


def prepare_argos(root, item, report):
    report.update(model=item["url"], revision=item["filename"],
                  integrity="VERSIONED_URL_OBSERVED_HASH_ONLY")
    path = root / item["filename"]
    result = download(item["url"], path)
    report["sha256"] = {path.name: result["sha256"]}
    report["model_bytes"] = result["size"]
    packages = Path(os.environ["ARGOS_PACKAGES_DIR"])
    packages.mkdir()
    safe_archive(path, packages)
    deny_network(report)
    from argostranslate import package, settings
    if Path(settings.package_data_dir).resolve() != packages.resolve():
        raise RuntimeError("Argos model store is not isolated")
    package.install_from_path(path)
    installed = package.get_installed_packages()
    if len(installed) != 1 or (installed[0].from_code, installed[0].to_code) != ("en", "ru"):
        raise RuntimeError("Unexpected installed Argos route")
    if not Path(installed[0].package_path).resolve().is_relative_to(packages.resolve()):
        raise RuntimeError("Argos package outside isolated store")
    from videotranslator.translation.local.argos_engine import ArgosEngine
    engine = ArgosEngine()
    return lambda text: engine.translate(text, "en", "ru")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=["marian", "argos"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raw = CORPUS.read_bytes()
    cases = validate_corpus(json.loads(raw))
    out = args.output.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    report = dict(status="STARTED", quality_acceptance="NOT_EVALUATED",
                  backend=args.backend, device="cpu", platform=platform.platform(),
                  python=platform.python_version(), cpu_count=os.cpu_count(),
                  corpus_sha256=hashlib.sha256(raw).hexdigest(),
                  commit=os.environ.get("GITHUB_SHA"), split="all", rows=[],
                  runtime_versions={d.metadata["Name"]: d.version for d in importlib.metadata.distributions()
                                    if d.metadata["Name"]})
    try:
        import psutil
        from videotranslator.models.catalog import MODELS
        item = next(i for i in MODELS if i["id"] == args.backend + "-en-ru")
        with tempfile.TemporaryDirectory(prefix="zeter-mt-baseline-") as directory:
            root = Path(directory)
            isolated_environment(root)
            prepare = prepare_marian if args.backend == "marian" else prepare_argos
            started = time.perf_counter()
            translate = prepare(root, item, report)
            report["prepare_seconds_including_download"] = time.perf_counter() - started
            started = time.perf_counter()
            report["warmup_output"] = translate("Good morning.")
            report["warmup_seconds"] = time.perf_counter() - started
            evaluate(cases, translate, report, out)
            elapsed = sum(r["seconds"] for r in report["rows"])
            report["source_chars_per_second"] = sum(len(r["source"]) for r in report["rows"]) / elapsed
            mem = psutil.Process().memory_info()
            report["process_peak_working_set_bytes"] = getattr(mem, "peak_wset", None)
            report["peak_scope"] = "whole process including download and imports; excludes other processes"
            if report["python_network_attempts"]:
                report["status"] = "NETWORK_ATTEMPT"
    except Exception as exc:
        report.update(status="BLOCKED_OR_ERROR", error=f"{type(exc).__name__}: {exc}")
    finally:
        save(report, out)
    print(f"{args.backend}: {report['status']}; {len(report['rows'])} rows; quality not evaluated")
    return 0 if report["status"] == "OUTPUTS_READY_FOR_REVIEW" else 1


if __name__ == "__main__":
    raise SystemExit(main())
