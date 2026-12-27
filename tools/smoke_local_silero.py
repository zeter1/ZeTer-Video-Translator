"""Developer-only opt-in real Silero inference check; never a production installer."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import wave

from videotranslator.tts.local_contract import LocalTTSRequest, SILERO_VOICES
from videotranslator.tts.silero import SileroAdapter

SOURCE = "https://models.silero.ai/models/tts/ru/v5_6_ru.pt"
TEXT = "Ёжик съел 12 яблок. Как поживаете? На берегу стоит замок."


def block_python_network(event, args):
    # Defense in depth only. Use actual network isolation for offline evidence.
    if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
        raise RuntimeError("Network/process operation blocked during smoke")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--verified-manifest", type=Path, required=True,
                        help="Independently reviewed developer trust record, not a user-provided hash")
    parser.add_argument("--license-accepted", action="store_true",
                        help="Operator confirms authorized noncommercial testing under upstream terms")
    args = parser.parse_args()
    if not args.license_accepted:
        parser.error("Review upstream license and confirm authorized use first.")
    manifest = json.loads(args.verified_manifest.read_text(encoding="utf-8"))
    digest = manifest.get("sha256")
    if (manifest.get("source") != SOURCE or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not isinstance(manifest.get("provenance"), str)
            or not manifest["provenance"].strip()
            or type(manifest.get("size_bytes")) is not int
            or manifest["size_bytes"] <= 0
            or args.model.stat().st_size != manifest["size_bytes"]):
        parser.error("Invalid or incomplete independently reviewed trust record.")
    sys.addaudithook(block_python_network)
    import torch
    torch.set_num_threads(min(4, torch.get_num_threads()))
    results = []
    with tempfile.TemporaryDirectory(prefix="local-tts-smoke-") as directory:
        adapter = SileroAdapter(args.model, digest)
        try:
            for voice in SILERO_VOICES:
                output = Path(directory) / (voice + ".wav")
                request = LocalTTSRequest(TEXT, "ru", "silero", voice, digest,
                                          "v5_6_ru", device="cpu", license_accepted=True)
                started = time.perf_counter()
                result = adapter.synthesize(request, output)
                elapsed = time.perf_counter() - started
                with wave.open(str(output), "rb") as wav:
                    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 24000):
                        raise RuntimeError("Unexpected PCM format")
                    if wav.getnframes() <= 0 or result.duration <= 0:
                        raise RuntimeError("Empty PCM")
                    data = wav.readframes(wav.getnframes())
                    if not any(data):
                        raise RuntimeError("Silent PCM")
                results.append({"voice": voice, "duration": result.duration,
                                "seconds": elapsed, "rtf": elapsed / result.duration,
                                "sha256_wav": hashlib.sha256(data).hexdigest(),
                                "device": result.device})
        finally:
            adapter.close()
    print(json.dumps({"model_sha256": digest, "torch": torch.__version__,
                      "python": sys.version.split()[0], "results": results,
                      "network_control": "Python audit hook only; native isolation must be recorded separately"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
