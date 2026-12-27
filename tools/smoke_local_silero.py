"""Developer-only opt-in real Silero inference check; never a production installer."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import wave

from videotranslator.models.local_manifest import get_local_manifest, verify_model_file
from videotranslator.tts.local_contract import LocalTTSRequest, SILERO_VOICES
from videotranslator.tts.silero import SileroAdapter

TEXT = "Ёжик съел 12 яблок. Как поживаете? На берегу стоит замок."


def block_python_network(event, args):
    # Defense in depth only. Use actual network isolation for offline evidence.
    if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
        raise RuntimeError("Network/process operation blocked during smoke")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--verified-manifest", type=Path,
                        help="Optional evidence JSON; must agree with the pinned code catalog")
    parser.add_argument("--license-accepted", action="store_true",
                        help="Operator confirms authorized noncommercial testing under upstream terms")
    args = parser.parse_args()
    if not args.license_accepted:
        parser.error("Review upstream license and confirm authorized use first.")
    record = get_local_manifest("silero", "v5_6_ru").files[0]
    digest = record.sha256
    if args.verified_manifest is not None:
        manifest = json.loads(args.verified_manifest.read_text(encoding="utf-8"))
        if (manifest.get("source") != record.url or manifest.get("sha256") != digest
                or manifest.get("size_bytes") != record.size_bytes):
            parser.error("Evidence JSON disagrees with pinned trust record.")
    if not verify_model_file(args.model, record):
        parser.error("Model does not match the pinned size and SHA-256.")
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
                                "sha256_pcm": hashlib.sha256(data).hexdigest(),
                                "device": result.device})
        finally:
            adapter.close()
    print(json.dumps({"model_sha256": digest, "torch": torch.__version__,
                      "python": sys.version.split()[0], "results": results,
                      "network_control": "Python audit hook only; native isolation must be recorded separately"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
