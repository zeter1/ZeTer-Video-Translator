"""Reproducible Windows PyInstaller build for ZeTer Video Translator.

Default is ONEDIR because native/ML dependencies are easier to diagnose and
more reliable there. Pass --onefile only after the ONEDIR artifact works on the
target Windows machine.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import tempfile
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "ZeTer-Video-Translator"

# These packages are imported lazily/dynamically in the application, so a
# frozen build must explicitly collect them. Local model DATA is intentionally
# not bundled; users install/download it from the Models tab into their profile.
COLLECT_ALL = (
    "whisper",
    "tiktoken",
    "edge_tts",
    "gtts",
    "moviepy",
    "ctranslate2",
    "piper",
    "sentencepiece",
    "safetensors",
    "huggingface_hub",
)

# Runtime model maintenance compares the installed piper-tts distribution
# version with the compatibility pin. --collect-all does not guarantee that
# importlib.metadata can see distribution metadata in a frozen application.
COPY_METADATA = ("piper-tts", "ctranslate2", "sentencepiece")
MT_ONLY = ("deep_translator", "argostranslate", "stanza", "minisbd", "sacremoses", "transformers")


def add_wheel_libraries(cmd):
    # Preserve delvewheel sibling directories explicitly. The runtime also
    # registers known bundled DLL directories if PyInstaller deduplicates them.
    from importlib.util import find_spec
    for package in ("sentencepiece", "numpy", "llvmlite", "ctranslate2"):
        spec = find_spec(package)
        if spec and spec.origin:
            libs = Path(spec.origin).parent.parent / (package + ".libs")
            if libs.is_dir():
                cmd.extend(["--add-data", f"{libs}{os.pathsep}{libs.name}"])


def verify_wheel_libraries(executable):
    """Check original wheel DLLs against exact bytes in the built onefile EXE."""
    import hashlib
    import importlib.metadata
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(executable))
    allowed = {"sentencepiece.libs", "numpy.libs", "llvmlite.libs", "ctranslate2", "ctranslate2.libs", ""}
    entries = {}
    for key in archive.toc:
        parts = key.replace(chr(92), "/").rsplit("/", 1)
        directory, filename = (parts if len(parts) == 2 else ("", parts[0]))
        if directory.casefold() in allowed and filename.lower().endswith(".dll"):
            entries.setdefault(filename.casefold(), []).append(key)
    checked = 0
    for dist_name in ("sentencepiece", "ctranslate2"):
        dist = importlib.metadata.distribution(dist_name)
        for file in dist.files or []:
            relative = str(file).replace(chr(92), "/")
            if not relative.lower().endswith(".dll"):
                continue
            original = Path(dist.locate_file(file))
            expected = hashlib.sha256(original.read_bytes()).digest()
            candidates = entries.get(original.name.casefold(), [])
            if not any(hashlib.sha256(archive.extract(key)).digest() == expected for key in candidates):
                raise RuntimeError(f"Missing or mismatched native wheel DLL: {dist_name}/{relative}")
            checked += 1
    print(f"PASS: {checked} original wheel DLLs checked in packaged EXE")


def run(argv: list[str]) -> None:
    print("+", subprocess.list2cmdline(argv))
    completed = subprocess.run(argv, cwd=ROOT)
    if completed.returncode:
        raise SystemExit(completed.returncode)


def windows_manifest():
    """Preserve PyInstaller's execution level, common controls and long paths."""
    from PyInstaller.utils.win32.winmanifest import create_application_manifest
    from xml.dom import minidom
    with minidom.parseString(create_application_manifest()) as dom:
        settings, = dom.getElementsByTagName("windowsSettings")
        page = dom.createElement("activeCodePage")
        page.setAttribute("xmlns", "http://schemas.microsoft.com/SMI/2019/WindowsSettings")
        page.appendChild(dom.createTextNode("UTF-8"))
        settings.appendChild(page)
        return dom.toxml(encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--onefile", action="store_true", help="build one-file artifact after ONEDIR has been validated")
    parser.add_argument("--console", action="store_true", help="show console window for diagnostic builds")
    args = parser.parse_args()

    mode = "--onefile" if args.onefile else "--onedir"
    window = "--console" if args.console else "--windowed"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--noupx",  # Native wheels are verified byte for byte after extraction.
        mode,
        window,
        "--name",
        APP_NAME,
    ]
    tiny_worker = ROOT / "videotranslator" / "speech" / "tinyasr.cjs"
    cmd.extend(["--add-data", f"{tiny_worker}{os.pathsep}videotranslator/speech"])
    assets = ROOT / "videotranslator" / "ui" / "desktop" / "assets"
    cmd.extend(["--add-data", f"{assets}{os.pathsep}videotranslator/ui/desktop/assets"])
    if sys.platform == "win32":
        from importlib.util import find_spec
        sdk = find_spec("webview")
        if not sdk or not sdk.origin:
            raise SystemExit("Install the Windows dependencies in requirements.txt before building.")
        lib = Path(sdk.origin).parent / "lib"
        for name in ("Microsoft.Web.WebView2.Core.dll", "runtimes"):
            source = lib / name
            destination = "webview/lib/runtimes" if source.is_dir() else "webview/lib"
            cmd.extend(["--add-data", f"{source}{os.pathsep}{destination}"])
        cmd.extend(["--hidden-import", "clr", "--collect-all", "pythonnet", "--collect-all", "clr_loader"])
    for package in MT_ONLY:
        cmd.extend(["--exclude-module", package])
    for package in COLLECT_ALL:
        cmd.extend(["--collect-all", package])
    if sys.platform == "win32":
        add_wheel_libraries(cmd)
    for distribution in COPY_METADATA:
        cmd.extend(["--copy-metadata", distribution])

    # A distributable build must carry its own FFmpeg pair. Prefer binaries
    # next to source, otherwise use the pair visible in PATH on the build PC.
    # build_exe.bat runs ensure_ffmpeg_windows.py first on Windows.
    resolved_binaries = []
    for binary_name in ("ffmpeg.exe", "ffprobe.exe"):
        local = ROOT / binary_name
        resolved = local if local.is_file() else None
        if resolved is None:
            configured = os.environ.get(binary_name.removesuffix(".exe").upper() + "_BINARY")
            if configured:
                candidate = Path(configured).resolve()
                resolved = candidate if candidate.is_file() else None
        if resolved is None:
            candidate = shutil.which(binary_name) or shutil.which(binary_name.removesuffix(".exe"))
            resolved = Path(candidate).resolve() if candidate else None
        if resolved is None or not resolved.is_file():
            raise SystemExit(
                f"FFmpeg dependency missing: {binary_name}. "
                "Run tools/ensure_ffmpeg_windows.py --install on Windows first."
            )
        resolved_binaries.append(resolved)
    for binary in resolved_binaries:
        cmd.extend(["--add-binary", f"{binary}{';' if sys.platform == 'win32' else ':'}."])

    cmd.append(str(ROOT / "video_translator.py"))
    with tempfile.TemporaryDirectory(prefix="zeter-build-info-") as directory:
        info = {"git_sha": None, "dirty": None, "built_at": datetime.now(timezone.utc).isoformat()}
        try:
            info["git_sha"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=10).strip()
            info["dirty"] = bool(subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, text=True, timeout=10).strip())
        except (OSError, subprocess.SubprocessError):
            pass
        if sys.platform == "win32":
            # eSpeak receives UTF-8 from Piper and opens narrow paths in the
            # onefile extraction directory, which can include a Cyrillic user name.
            manifest = Path(directory) / "zeter.manifest"
            manifest.write_bytes(windows_manifest())
            cmd.extend(["--manifest", str(manifest)])
        metadata = Path(directory) / "zeter_build_info.json"
        metadata.write_text(json.dumps(info), encoding="utf-8")
        cmd.extend(["--add-data", f"{metadata}{os.pathsep}."])
        run(cmd)
    if sys.platform == "win32" and args.onefile:
        verify_wheel_libraries(ROOT / "dist" / (APP_NAME + ".exe"))

    dist_root = ROOT / "dist"
    output_dir = dist_root if args.onefile else dist_root / APP_NAME
    output_dir.mkdir(parents=True, exist_ok=True)
    for name in ("README_RU.txt", "CHANGELOG_RU.txt", "requirements-optional-ai.txt"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, output_dir / name)

    print(f"\nPASS: artifact -> {output_dir}")
    if args.onefile:
        print("NOTE: onefile is NOT a substitute for representative Windows runtime verification.")
    else:
        print("Next: launch dist\\ZeTer-Video-Translator\\ZeTer-Video-Translator.exe on Windows from Explorer.")


if __name__ == "__main__":
    main()
