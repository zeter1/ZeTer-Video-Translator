# Q1 pilot evidence — 2026-12-28

Not final acceptance. Both ZIPs downloaded and SHA-256 checked against artifact metadata. All 26 case IDs, source and references align (12 dev, 14 holdout, one empty). Corpus SHA-256 5120543275174256e39c483d366d625bf300b4e52ffd497c213fa0b039291648. Commit 29c4c8202d0784cd5440223ee9da820050628c80. Both have 26 GENERATED, zero inference errors.

Run: https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52323345207

| Backend | Artifact ID | Total seconds | Dev seconds | Holdout seconds | Source chars/sec | Model bytes |
|---|---:|---:|---:|---:|---:|---:|
| QuickMT | 18061447584 | 11.608190 | 4.061343 | 7.546847 | 124.31 | 404357813 |
| Hy-MT3 1.8B Q4_K_M | 18060849277 | 50.077354 | 15.490137 | 34.587217 | 28.82 | 1348432160 |

Timing is sum of per-case wall times excluding warmup and downloads, separate 4-vCPU Windows runners; not owner's PC or same physical host. No final resource score; RAM/GPU/OS network isolation not proven.
ZIP SHA-256 QuickMT 008931d705f20eaf5623ff48d811a927ef91faf3c47422d2d0f1e22a0670d3e6; Hy d096d9d252680f54b6ef9c44f4181413dfe0eefb7338fce7843a2eae4175e43a.
Hy model hash bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942. Runtime b13368, llama-b13368-bin-win-cpu-x64.zip SHA-256 6ddc1b22f4d41c191097cb1474e6ccc64d76f006c2b178cb04c61e64cddc103f (verified by runner against published digest). Server warnings: missing API key/CORS, special_eos_id not in special_eog_ids. Resolve before production.

Preliminary non-independent assistant review, not final ratings:
- QuickMT d03 "42 оздоровительных пункта", d06 "выключите барабаны" (reduce volume != turn off), d07 "Застройщик открыл новый филиал в Гите", h01 tense changes, h03 remains mostly English ("Hold Shift to sprint, but release it before directing."), h09 "Приложение потерпело крушение". d10 introduces transliteration. QUALITY_HOLD; no production registration.
- Hy d07 "Разработчик открыл новый ветку в Git", h05 "ни одна из сумм" instead of invoices, h09 "зависло" instead of crashed. Better preliminary linguistic results, still NOT_EVALUATED for final acceptance.
- Both translate embedded instructions instead of obeying them on d09/h10. This is not a general injection defense.
- Preserve frozen corpus, do not tune on holdout. Compare Marian and Argos before selection; independent bilingual review, new longer corpus, measured resources, OS isolation remain required.

Regression run https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52323358538: verify success; checkout adbdf27f86f137d40903ef1b544c197fe3d12be3 (synthetic merge of feature and base e0b8f261decf5fb2b48f21db155cb83ff9195b25), 542 tests, 44 skipped, 498 executed PASS, no failures, 24.415s. Mixer media, packaging and publishing skipped.


## Existing-engine baseline, observed 2026-12-28
Run https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52324481432, exact checkout 2825cc3619465433bf2db282736a0aa6f2358ccc.
ZIPs downloaded, SHA-256 verified against metadata, JSON inspected. Corpus hash matches frozen pilot.
Marian artifact 18062431707, ZIP SHA-256 40c16afc329ba52c5b560321a450fe55ff55728107b2329b8a3558d209a92b25: 26 generated (12 dev/14 holdout), no inference errors, 101.44 chars/s, model 311453888 bytes, whole-process peak working set 799870976 bytes (includes imports/download; excludes children), warmup 6.5105 s. Python audit guard recorded no socket events; not OS isolation. Preliminary defects include invoice due mistranslated as invoice issued, Git branch as филиал, Unicode corruption, untranslated sprint, application crashed as заявление разбилось. No independent review or final quality score.
Argos artifact 18063510103, ZIP SHA-256 e145c0d9ffe0f69da7254602024a28e9cb05e31ac1c1794fa25fc5f2c2b47717: HTTP 403 at official model URL before installation/inference, zero rows. Official index lists same URL; no trusted alternative established. BLOCKED_DOWNLOAD, not engine quality failure. Do not bypass access restrictions or change existing adapter.
Regression https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52324490208: 545 tests, 44 skipped, 501 executed PASS, no failures, synthetic merge 3210d11a45e4764cc35b96a299f4be39e9b6679d, base e0b8f261decf5fb2b48f21db155cb83ff9195b25. Packaging/media/release skipped.

## Next experiment: context-dev (Q1B partial)
Separate 19 original synthetic source segments across 6 scenes, dev only, no final holdout. Same Hy Q4_K_M model, same runtime/seed, paired plain/context outputs; contextual variant gets source-only same-scene neighbors. Uses background information format documented by https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF. Actual template/tokenizer budget check, raw outcomes and alternating order; fail closed if budget exceeded. Not a complete context engine or evidence of injection immunity. Glossary/automatic topic/semantic review/large corpus are subsequent stages; existing production context quality modes (see tests/test_context_quality_modes.py) include Google repair in smart/max and must not be relabeled strict-local. Runtime archive digest frozen from prior verified artifact; no external network isolation proven.
Push comparative workflow now exercises context-dev rather than automatically repeating old frozen pilot; manual workflow_dispatch preserves original comparative modes. New code/CI pending verification, no model registration.


## Context-dev result and topic-only ablation (2026-12-28)
Exact head f4c5a473e4600078f959d365c71a4154afeb830d, run https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52327564942; contracts 7/7, real CPU inference success. Artifact 18064630277, downloaded ZIP SHA-256 28fa41b1356327c0c4a5f5aa5f837ab0e037a2b27cfac83a4da95bfd9e9dbe53 matches metadata. Corpus SHA 0c01754851dd6970c86a4027483d3c01398288f75e22892fb6f3e1f57022b802; 19 paired rows, all 38 GENERATED, no inference errors. Provisional assistant review: current correctly becomes ток in electric-02; squash improves from раздавить to сжать but still imprecise. travel-01, electric-01 and literal-02 instead translate neighboring text; support-01 adds unsolicited commentary; literal-04 loses a line and changes folder to file. Neighbor-context configuration REJECT for production. No independent linguistic acceptance. Sum of nonempty per-segment wall times plain 15.978492 s / context 25.541598 s; 47.50 / 29.72 source chars/s, same runner, warmup excluded. Regression run https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52327573389 synthetic merge 7c5d300 (logged), 548 tests / 44 skipped / 504 executed PASS; media and packaging skipped.
Next dev-only ablation: same frozen 19 rows, same model/runtime/decoding and alternating order; replace neighbor sentences with controlled generic English topic labels (no translated references and no neighbor sentences). Literal scene uses no hint, a negative control. This tests manually supplied topic only, not automatic topic inference or proven safety. The old context-dev command remains unchanged by default. Push switches to hy-theme-dev; no production files, models or defaults changed. Topic-only result not yet evaluated.
