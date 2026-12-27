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
| Silero v5_6_ru | https://github.com/snakers4/silero-models/blob/master/models.yml ; https://models.silero.ai/models/tts/ru/v5_6_ru.pt | Noncommercial upstream license; https://github.com/snakers4/silero-models/blob/master/LICENSE ; distinct CIS Base MIT variants are NOT the same model | Official upstream README and models.yml confirm ID, five speakers, 8/24/48 kHz, URL. Upstream README requires Torch >=2.0 for v5. Observed package SHA-256 and exact byte size now pinned; real inference pending; not offered in production UI catalog. |
| XTTS-v2 | https://huggingface.co/coqui/XTTS-v2 | CPML 1.0.0 restricts model and outputs to noncommercial use; https://huggingface.co/coqui/XTTS-v2/blob/main/LICENSE.txt | Exact model revision, files, hashes, library/runtime compatibility and smoke pending. |
| F5-TTS Russian | https://huggingface.co/hotstone228/F5-TTS-Russian | CC BY-NC-SA 4.0, including applicable attribution and share-alike requirements | Exact checkpoint, vocab, architecture, vocoder, hashes and smoke pending. |

No model weights are distributed, no license consent presumed. Optional install must explicitly present the applicable terms. For all engines the production model catalog must independently verify a trusted manifest; request-supplied digests are NOT trust anchors. Never load an unverified pickle package. No remote code download during synthesis.

## Current gates

- T1 IN_PROGRESS: contract and five IDs implemented. Base Windows CI success (run 52121612949); RED run 52125514087 cancelled (RED not proved); GREEN run 52125773844 passed; Windows CI #106 (52126200055, adb62674eb92f4b1d470246c82a5a736932e1792) passed: 543 total, 499 passed, 44 skipped; Python 3.12, torch 2.16.0 installed. Independent RED/GREEN contract subset proved below; real-model execution, exact XTTS/F5 manifests and runtime proof pending.
- T2 IN_PROGRESS: initial standalone Silero adapter verifies a trusted digest of the private package copy before importing PyTorch/serialized code, uses CPU for auto, rejects missing CUDA, checks PCM and atomic output. Four initial boundary tests passed in #106 (fake audio/model only). New regression tests cover normalization and CPU package loading; new commit requires its own CI. No real model smoke; observed Silero digest pinned (see update below). No automatic downloads or production wiring. Cancellation is cooperative around native inference; worker-level hard cancellation remains pending. Call close() after task.
- T3/T4/T5/T6 TODO. All gates in original six-stage plan remain mandatory. No stable release or main changes.

Next: run authorized opt-in real CPU smoke with pinned model, all five voices and offline repeat; pin tested runtime, finish XTTS/F5 manifests and integrate adapters. Do not publish model artifacts. Check current PR CI first.

## Confirmed integration owners and runtime decisions

- Catalog: `videotranslator/models/catalog.py` explicitly includes only wired models. Do not list Silero as installable before the trusted manifest and installer are ready.
- Both classic `videotranslator/ui/models_tab.py` and desktop `videotranslator/ui/desktop/assets/models.js` use the existing model-management flow; core owner is `videotranslator/models/manager_v8.py`. Compatibility facades are manager.py and installer.py. Desktop currently assumes every voice requires Piper: scope that hint to Piper at T5. Preview owner: `videotranslator/ui/voice_preview.py` (render_sample); route new previews through the shared adapter, never Edge fallback.
- The fingerprint now uses schema 2 and the same NFC/trimmed text as Silero synthesis; clone adapters must use normalized_text and normalized_reference_text too. Package loading explicitly maps storage to CPU before optional device transfer. No global Torch upgrade.
- F5 upstream file list includes model_last.safetensors (~1.35 GB), vocab.txt, setting.json and a much larger .pt. Prefer safetensors, verify architecture, vocoder and exact immutable revision before use. Source https://huggingface.co/hotstone228/F5-TTS-Russian/tree/main. XTTS CPML model and outputs noncommercial; F5 CC BY-NC-SA 4.0; Silero upstream LICENSE distinct from LICENSE_CIS. Do not automatically accept terms.
- Developer-only opt-in smoke: `python -m tools.smoke_local_silero --model PATH --verified-manifest PATH --license-accepted` with the code-pinned trust record; optional JSON evidence must agree with it (source, sha256, size_bytes). Never generate the trust record from an arbitrary imported file or pass a UI-provided hash. The script does not download anything, blocks Python-level socket operations, emits metrics only, and deletes its own temporary WAVs. It is not a native network sandbox or proof of packaged Windows inference. Run on isolated Windows CPU with network disabled after authorized acquisition. Record exact trusted size/digest and provenance in a reviewed production catalog before wiring installation. No weights in repository/artifacts.

## Evidence update: isolated contract tests and upstream candidate revisions

- Independent local Linux Python 3.13.5 subset reproduction: original test blob 1d4e5367f28343fb27eebc324635da55fa71c3ae matches RED commit dcc66d777bf6428b0e13852ad77926522bd12646 (contract path returns 404 at that SHA); `python -m unittest discover -s tests -v` exits 1 with ModuleNotFoundError. Current test blob 87300c71363290f539edd8b634b705132cb8d7bc and contract blob 280095549c1d27ab50ade802834d9f2f7fce8e0f match commit 3a93a8e5a5d3c1fc639ed45803a3c531a91bd376; same command: 7/7 PASS. Only copied contract subset, not a full checkout or Windows/real-model run.
- Silero v5_6_ru main license is CC BY-NC-SA 4.0 (https://github.com/snakers4/silero-models/blob/master/LICENSE). The official package URL is version-named but not cryptographically immutable. Developer acquisition workflow will stream the official URL over HTTPS, restrict redirects, bound byte count and log size and SHA-256, with no executable package import or model publication. This is observed digest provenance, NOT a vendor-signed manifest. Review output, pin digest and size in the code catalog before trusting the package. Do not automatically agree to gated license terms on behalf of the owner.
- XTTS v2.0.2 candidate revision `6b5c4844e7dcd49d8c160fcd3c9a6e87de213fbe` (https://huggingface.co/coqui/XTTS-v2/tree/v2.0.2). Upstream file page lists SHA256 for model.pth: `6817f33ceb69480a4a665a91b61461f0aca6dd1397c0ba46ebffbe13c6f5fe80`, approximately 1.86 GB. Verify it and the exact companion files against immutable revision (config.json, vocab.json, speakers_xtts.pth and any actually required inference files) before installation. CPML.
- F5 Russian candidate revision `4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914` (https://huggingface.co/hotstone228/F5-TTS-Russian/commit/4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914); upstream model_last.safetensors file page lists SHA256 `f6cf6e0e8f7a5c0d1303710729fc44dbdea58e31c69a90d8aaa0f00c37e034c4`, approximately 1.35 GB. Verify against immutable revision. setting.json declares F5TTS_Base and char tokenizer; exact vocab, architecture, vocoder, runtime and companion-file digests are pending. CC BY-NC-SA 4.0. Candidate evidence only, not installation-ready manifests.
- The separate workflow `.github/workflows/local-tts-model-evidence.yml` runs only on a push changing that exact workflow path on feature/local-tts-engines. It is not the normal PR regression workflow, never publishes releases, logs metadata only, and never executes model bytes. If it cannot fetch or validate the source, retain BLOCKED and do not substitute a guessed digest. Real smoke remains distinct and requires pinned trust record and isolated network control.

## Evidence update: pinned Silero package (CI #108 / acquisition #1)

- Windows regression run 52127812389 on head 2017118c4349d8e925b00bfc8c078999c9f4646d: verify SUCCESS, 547 tests, 503 passed, 44 skipped; package-windows and publish-release skipped. No Windows EXE candidate.
- Acquisition run 52127808360, job 161187346645 on the same head: SUCCESS. Official HTTPS source and final URL https://models.silero.ai/models/tts/ru/v5_6_ru.pt; ZIP magic checked; size 147664410 bytes; SHA-256 04cc9b1d08ce38bcaa9d02c488d80d3e6806d17f7eaa7c95982f36a3cbf50b2e. Observed digest, not a vendor signature. No inference and no artifacts of weights.
- New internal `videotranslator/models/local_manifest.py`: immutable record, exact lookup and bounded staged-file verification. Unknown engines/versions fail closed; this is not yet a production installer or visible catalog entry. Smoke now uses the pinned catalog and verifies exact size/hash, never an arbitrary external manifest as trust anchor. Adapter still rehashes the exact private copy before deserialization. Installer and runtime wiring remain pending.
- Isolated Linux Python 3.13 subset: manifest test import failed before implementation (RED); 4/4 after implementation and compileall passed. Local tested source blob 612261222eb5ae71bad37452af77e61b7d0734a3, test blob 29b1a84cc6f075f391c39cae707d13d6ce29d267. Synthetic bytes only; not a full checkout, no Windows or real inference. New commit requires its own CI.
- Real smoke remains NOT RUN: explicit authorization for noncommercial testing and isolated Windows CPU with actual network control still required. Do not treat successful acquisition as license acceptance or inference. T1/T2 remain IN_PROGRESS, T3–T6 TODO; 0/6 closed.

## Evidence update: CI #109/#112 and immutable companions

- #109 run 52128668474, head 8b8aeb7cb8f007ae1f372197c89e57c26f000000: 551 total, 507 passed, 44 skipped (prior checkpoint evidence). #110/#111 cancelled, not RED/GREEN proof.
- #112 run 52129530019, verify job 161192873335: checkout merge 1923bde1fb2c8a6924b16e4bdfb23fa569d9853a from head 2342f09d6894c7d9bff90ea5f679e14478c21130 and base e0b8f261decf5fb2b48f21db155cb83ff9195b25. SUCCESS: 554 total, 510 passed, 44 skipped. Three new segmentation/atomic-output tests passed. Package, publish and real-media steps skipped. No real Silero inference.
- Acquisition #2 run 52129524128/job 161192818902: raw HTTPS companion evidence, no weights or inference; observed digests, not vendor-signed. Immutable revisions as below. XTTS config contains Infinity; do not hash reserialized JSON.

| Model revision | File | Exact bytes | SHA-256 |
|---|---|---:|---|
| XTTS 6b5c4844e7dcd49d8c160fcd3c9a6e87de213fbe | model.pth (LFS) | 1863601630 | 6817f33ceb69480a4a665a91b61461f0aca6dd1397c0ba46ebffbe13c6f5fe80 |
| XTTS same | speakers_xtts.pth (LFS) | 7754818 | 14aec53dbf98ca82d05783785eab4dd2490fe808e391c6c9cda313373afc8801 |
| XTTS same | config.json | 4355 | 7187e9fb84193c2780769227ba07eeb1b74b474a52cd5f9d537964a566a8dc90 |
| XTTS same | vocab.json | 335171 | df6f3454c184d2d01c5461ac82087da2eacff6aaafc9fdf65b8264550d5cb779 |
| F5 4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914 | model_last.safetensors (LFS) | 1348435761 | f6cf6e0e8f7a5c0d1303710729fc44dbdea58e31c69a90d8aaa0f00c37e034c4 |
| F5 same | setting.json | 565 | d27021bbb9d29d061e93559f32556e14243532c714703780ef5e661b4dd05d99 |
| F5 same | vocab.txt | 13800 | 2a05f992e00af9b0bd3800a8d23e78d520dbd705284ed2eedb5f4bd29398fa3c |

Sources: https://huggingface.co/coqui/XTTS-v2/tree/6b5c4844e7dcd49d8c160fcd3c9a6e87de213fbe and https://huggingface.co/hotstone228/F5-TTS-Russian/tree/4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914 . Candidate records only.

- Vocos candidate: https://huggingface.co/charactr/vocos-mel-24khz/tree/0feb3fdd929bcd6649e0e7c5a688cf7dd012ef21 (MIT model card; pinned weight digest 97ec976ad1fd67a33ab2682d29c0ac7df85234fae875aefcc5fb215681a91b2a from previous evidence). Raw config inspected: 24 kHz, 100 mel bins, FFT 1024, hop 256, center padding; backbone dim 512, intermediate 1536, 8 layers; ISTFT head. Exact raw config digest/byte length and LFS pointer size still pending; raw weight pointer not accessible via web. Do not treat displayed rounded size or extracted config text as exact bytes.
- Runtime plan: use the existing Windows Python 3.12/Torch environment for Silero only after actual smoke. Separate isolated Windows x64 Python 3.12 candidate worker environments for coqui-tts and f5-tts; resolve and hash-lock wheels including torch/torchaudio and any vocoder dependency, test CPU before CUDA; no global pip or dependency upgrade. Coqui documentation (https://coqui-tts.readthedocs.io/en/latest/models/xtts.html) documents local XttsConfig, Xtts.load_checkpoint(checkpoint_dir or explicit checkpoint/vocab paths, use_deepspeed=False), get_conditioning_latents and inference; validate exact chosen release before pinning. F5 candidate f5-tts 1.2.1 requires exact API confirmation; mutable upstream code uses local Vocos and can trigger ASR for empty reference text; require nonempty reference transcript, local vocoder path, no hidden downloads. Runtime locks and executable acceptance NOT RUN. Code license review and complete model/vocoder trust records still required. No installation-ready catalog entry.
- Silero segmentation max 400 codepoints is conservative, not a measured model limit. New follow-up tests cover Unicode long token preservation and typed OOM at package deserialization; still no native hard cancel, real synthesis or worker isolation. T1/T2 IN_PROGRESS, T3–T6 TODO. No gates closed.
