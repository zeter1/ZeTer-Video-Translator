# Local TTS development (T1–T6)

Base: e0b8f261decf5fb2b48f21db155cb83ff9195b25. PR #5. Do not merge before acceptance.

## Integration map

- Existing generation: videotranslator/pipeline/tts_generate.py; public composition: pipeline/tts.py.
- Existing cache: videotranslator/tts/cache.py, make_key extra dict; integrate the request fingerprint into the provider-specific identity and checkpoint stages, not global cache invalidation.
- Piper stays unchanged. Existing automatic routing must remain intact; explicitly selected local engines must fail closed instead of silently falling back to the cloud.
- CI uses Python 3.12; Whisper already needs PyTorch. Test Silero against that runtime before pinning any new dependency. XTTS and F5 may need separate pinned worker environments if their dependencies conflict; do not globally upgrade Torch/Whisper to install them.
- No new engines are wired to production/UI yet. Preserve protected owner READMEs (AGENTS.md). Follow docs/VERIFICATION.md and existing isolated synthetic fixtures.

## Model / license evidence (2026-12-27)

| Model | Official source | Conditions | Availability |
|---|---|---|---|
| Silero v5_6_ru | https://github.com/snakers4/silero-models/blob/master/models.yml ; https://models.silero.ai/models/tts/ru/v5_6_ru.pt | Noncommercial upstream license; https://github.com/snakers4/silero-models/blob/master/LICENSE ; distinct CIS Base MIT variants are NOT the same model | Official upstream README and models.yml confirm ID, five speakers, 8/24/48 kHz, URL. Upstream README requires Torch >=2.0 for v5. Trusted package SHA-256, byte size and real inference pending; not offered in production catalog. |
| XTTS-v2 | https://huggingface.co/coqui/XTTS-v2 | CPML 1.0.0 restricts model and outputs to noncommercial use; https://huggingface.co/coqui/XTTS-v2/blob/main/LICENSE.txt | Exact model revision, files, hashes, library/runtime compatibility and smoke pending. |
| F5-TTS Russian | https://huggingface.co/hotstone228/F5-TTS-Russian | CC BY-NC-SA 4.0, including applicable attribution and share-alike requirements | Exact checkpoint, vocab, architecture, vocoder, hashes and smoke pending. |

No model weights are distributed, no license consent presumed. Optional install must explicitly present the applicable terms. For all engines the production model catalog must independently verify a trusted manifest; request-supplied digests are NOT trust anchors. Never load an unverified pickle package. No remote code download during synthesis.

## Current gates

- T1 IN_PROGRESS: contract and five IDs implemented. Base Windows CI success (run 52121612949); RED run 52125514087 cancelled (RED not proved); GREEN run 52125773844 passed; Windows CI #106 (52126200055, adb62674eb92f4b1d470246c82a5a736932e1792) passed: 543 total, 499 passed, 44 skipped; Python 3.12, torch 2.16.0 installed. No independent local RED/real-model execution proved. Exact model revisions/hashes and runtime proof pending.
- T2 IN_PROGRESS: initial standalone Silero adapter verifies a trusted digest of the private package copy before importing PyTorch/serialized code, uses CPU for auto, rejects missing CUDA, checks PCM and atomic output. Four initial boundary tests passed in #106 (fake audio/model only). New regression tests cover normalization and CPU package loading; new commit requires its own CI. No real model smoke; no trusted digest has been pinned. No automatic downloads or production wiring. Cancellation is cooperative around native inference; worker-level hard cancellation remains pending. Call close() after task.
- T3/T4/T5/T6 TODO. All gates in original six-stage plan remain mandatory. No stable release or main changes.

Next: establish trusted Silero package digest/size via official download in authorized isolated CI, pin the model and actual tested torch/runtime, add opt-in real CPU smoke with all five voices and offline repeat, then integrate XTTS/F5 adapters. Do not publish model artifacts. Check current PR CI first.

## Confirmed integration owners and runtime decisions

- Catalog: `videotranslator/models/catalog.py` explicitly includes only wired models. Do not list Silero as installable before the trusted manifest and installer are ready.
- Both classic `videotranslator/ui/models_tab.py` and desktop `videotranslator/ui/desktop/assets/models.js` use the existing model-management flow; core owner is `videotranslator/models/manager_v8.py`. Compatibility facades are manager.py and installer.py. Desktop currently assumes every voice requires Piper: scope that hint to Piper at T5. Preview owner: `videotranslator/ui/voice_preview.py` (render_sample); route new previews through the shared adapter, never Edge fallback.
- The fingerprint now uses schema 2 and the same NFC/trimmed text as Silero synthesis; clone adapters must use normalized_text and normalized_reference_text too. Package loading explicitly maps storage to CPU before optional device transfer. No global Torch upgrade.
- F5 upstream file list includes model_last.safetensors (~1.35 GB), vocab.txt, setting.json and a much larger .pt. Prefer safetensors, verify architecture, vocoder and exact immutable revision before use. Source https://huggingface.co/hotstone228/F5-TTS-Russian/tree/main. XTTS CPML model and outputs noncommercial; F5 CC BY-NC-SA 4.0; Silero upstream LICENSE distinct from LICENSE_CIS. Do not automatically accept terms.
- Developer-only opt-in smoke: `python -m tools.smoke_local_silero --model PATH --verified-manifest PATH --license-accepted` with an independently reviewed JSON trust record (source, sha256, size_bytes, provenance) for the official package. Never generate the trust record from an arbitrary imported file or pass a UI-provided hash. The script does not download anything, blocks Python-level socket operations, emits metrics only, and deletes its own temporary WAVs. It is not a native network sandbox or proof of packaged Windows inference. Run on isolated Windows CPU with network disabled after authorized acquisition. Record exact trusted size/digest and provenance in a reviewed production catalog before wiring installation. No weights in repository/artifacts.

## Evidence update: isolated contract tests and upstream candidate revisions

- Independent local Linux Python 3.13.5 subset reproduction: original test blob 1d4e5367f28343fb27eebc324635da55fa71c3ae matches RED commit dcc66d777bf6428b0e13852ad77926522bd12646 (contract path returns 404 at that SHA); `python -m unittest discover -s tests -v` exits 1 with ModuleNotFoundError. Current test blob 87300c71363290f539edd8b634b705132cb8d7bc and contract blob 280095549c1d27ab50ade802834d9f2f7fce8e0f match commit 3a93a8e5a5d3c1fc639ed45803a3c531a91bd376; same command: 7/7 PASS. Only copied contract subset, not a full checkout or Windows/real-model run.
- Silero v5_6_ru main license is CC BY-NC-SA 4.0 (https://github.com/snakers4/silero-models/blob/master/LICENSE). The official package URL is version-named but not cryptographically immutable. Developer acquisition workflow will stream the official URL over HTTPS, restrict redirects, bound byte count and log size and SHA-256, with no executable package import or model publication. This is observed digest provenance, NOT a vendor-signed manifest. Review output, pin digest and size in the code catalog before trusting the package. Do not automatically agree to gated license terms on behalf of the owner.
- XTTS v2.0.2 candidate revision `6b5c4844e7dcd49d8c160fcd3c9a6e87de213fbe` (https://huggingface.co/coqui/XTTS-v2/tree/v2.0.2). Upstream file page lists SHA256 for model.pth: `6817f33ceb69480a4a665a91b61461f0aca6dd1397c0ba46ebffbe13c6f5fe80`, approximately 1.86 GB. Verify it and the exact companion files against immutable revision (config.json, vocab.json, speakers_xtts.pth and any actually required inference files) before installation. CPML.
- F5 Russian candidate revision `4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914` (https://huggingface.co/hotstone228/F5-TTS-Russian/commit/4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914); upstream model_last.safetensors file page lists SHA256 `f6cf6e0e8f7a5c0d1303710729fc44dbdea58e31c69a90d8aaa0f00c37e034c4`, approximately 1.35 GB. Verify against immutable revision. setting.json declares F5TTS_Base and char tokenizer; exact vocab, architecture, vocoder, runtime and companion-file digests are pending. CC BY-NC-SA 4.0. Candidate evidence only, not installation-ready manifests.
- The separate workflow `.github/workflows/local-tts-model-evidence.yml` runs only on a push changing that exact workflow path on feature/local-tts-engines. It is not the normal PR regression workflow, never publishes releases, logs metadata only, and never executes model bytes. If it cannot fetch or validate the source, retain BLOCKED and do not substitute a guessed digest. Real smoke remains distinct and requires pinned trust record and isolated network control.
