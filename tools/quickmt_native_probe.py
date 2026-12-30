"""Native QuickMT CPU probe. Explicit CI-only download to a temporary directory.

This is not the application installer and does not modify user data. The
upstream commit and three LFS content hashes were independently recorded from
the model repository. Git blob IDs for remaining JSON files are checked against
the tree of the pinned upstream commit.
"""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time
from urllib.request import urlopen

from videotranslator.translation.local.quickmt_engine import (
    QuickMTEngine, MODEL_REPO, MODEL_REVISION, MODEL_FILES,
)

LFS_SHA256 = {
    "model.bin": "50494f42dc8bfde6d5ac722c9a39421d12a0e25c30b993c6377d626759674935",
    "src.spm.model": "a02eda49b9085bb516903b522f5123f22a730b2be29337202ff8280b786a680e",
    "tgt.spm.model": "b428315194a0eebf6e69c4424ea2e78a1c03e20982eccd4e6eb446ca128124ec",
}
BASE = "https://huggingface.co"


def fetch_verified(root):
    with urlopen(f"{BASE}/api/models/{MODEL_REPO}/tree/{MODEL_REVISION}", timeout=60) as response:
        entries = json.load(response)
    files = {item["path"]: item for item in entries if item["type"] == "file"}
    hashes = {}
    for name in MODEL_FILES:
        entry = files[name]
        size = entry["size"]
        if not isinstance(size, int) or not 0 < size < 500_000_000:
            raise RuntimeError(f"Unexpected size for {name}: {size}")
        sha = hashlib.sha256()
        git = hashlib.sha1(f"blob {size}\0".encode("ascii"))
        count = 0
        with urlopen(f"{BASE}/{MODEL_REPO}/resolve/{MODEL_REVISION}/{name}", timeout=60) as response:
            with (root / name).open("xb") as target:
                while block := response.read(1024 * 1024):
                    count += len(block)
                    if count > size:
                        raise RuntimeError(f"Oversize file: {name}")
                    sha.update(block)
                    git.update(block)
                    target.write(block)
        if count != size:
            raise RuntimeError(f"Truncated file: {name}")
        observed = sha.hexdigest()
        if name in LFS_SHA256:
            if observed != LFS_SHA256[name]:
                raise RuntimeError(f"LFS SHA-256 mismatch: {name}")
        elif entry.get("lfs") or git.hexdigest() != entry["oid"]:
            raise RuntimeError(f"Unexpected Git blob: {name}")
        hashes[name] = observed
    return hashes


def main():
    import ctranslate2
    import sentencepiece
    with tempfile.TemporaryDirectory(prefix="zeter-quickmt-") as directory:
        root = Path(directory) / "Модель с пробелами"
        root.mkdir()
        hashes = fetch_verified(root)
        engine = QuickMTEngine(root, device="cpu")
        assert engine.available("en", "ru")
        texts = ["Hello, how are you?", "", "The temperature is 42 degrees.",
                 "Save the configuration file.\nRestart the application."]
        start = time.perf_counter()
        try:
            translations = engine.translate_many(texts, "en", "ru")
            assert len(translations) == len(texts)
            assert translations[1] == ""
            assert "42" in translations[2], translations[2]
            for i in (0, 2, 3):
                assert re.search("[А-Яа-яЁё]", translations[i]), translations[i]
            assert len(translations[3].splitlines()) == 2, translations[3]
        finally:
            engine.unload()
        print(json.dumps({
            "status": "PASS", "model": MODEL_REPO, "revision": MODEL_REVISION,
            "device": "cpu", "runtime": ctranslate2.__version__,
            "sentencepiece": sentencepiece.__version__, "sha256": hashes,
            "elapsed_seconds": round(time.perf_counter() - start, 3),
            "inputs": texts, "outputs": translations,
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
