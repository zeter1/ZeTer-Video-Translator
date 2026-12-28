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
