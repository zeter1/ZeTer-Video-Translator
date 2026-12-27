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
| Silero v5_6_ru | https://github.com/snakers4/silero-models/blob/master/models.yml ; https://models.silero.ai/models/tts/ru/v5_6_ru.pt | Noncommercial upstream license; https://github.com/snakers4/silero-models/blob/master/LICENSE ; distinct CIS Base MIT variants are NOT the same model | Official ID and URL confirmed. Trusted package SHA-256, size and real inference pending. |
| XTTS-v2 | https://huggingface.co/coqui/XTTS-v2 | CPML 1.0.0 restricts model and outputs to noncommercial use; https://huggingface.co/coqui/XTTS-v2/blob/main/LICENSE.txt | Exact model revision, files, hashes, library/runtime compatibility and smoke pending. |
| F5-TTS Russian | https://huggingface.co/hotstone228/F5-TTS-Russian | CC BY-NC-SA 4.0, including applicable attribution and share-alike requirements | Exact checkpoint, vocab, architecture, vocoder, hashes and smoke pending. |

No model weights are distributed, no license consent presumed. Optional install must explicitly present the applicable terms. For all engines the production model catalog must independently verify a trusted manifest; request-supplied digests are NOT trust anchors. Never load an unverified pickle package. No remote code download during synthesis.

## Current gates

- T1 IN_PROGRESS: contract and five IDs implemented. Base Windows CI success (run 52121612949); isolated RED then GREEN on the copied new contract tests (5/5, Python 3.13 Linux); full Windows branch CI pending. Exact model revisions/hashes and runtime proof pending.
- T2 IN_PROGRESS: initial standalone Silero adapter verifies a trusted digest of the private package copy before importing PyTorch/serialized code, uses CPU for auto, rejects missing CUDA, checks PCM and atomic output. Four boundary tests exercise fake audio/model only (4/4 locally). No real model smoke; no trusted digest has been pinned. No automatic downloads or production wiring. Cancellation is cooperative around native inference; worker-level hard cancellation remains pending. Call close() after task.
- T3/T4/T5/T6 TODO. All gates in original six-stage plan remain mandatory. No stable release or main changes.

Next: establish trusted Silero package digest/size via official download in authorized isolated CI, pin the model and actual tested torch/runtime, add opt-in real CPU smoke with all five voices and offline repeat, then integrate XTTS/F5 adapters. Do not publish model artifacts. Check current PR CI first.
