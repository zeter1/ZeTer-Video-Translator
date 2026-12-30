# Local MT quality protocol (Q1, pre-inference)

Scope: EN→RU first, synthetic development and holdout sets frozen in
corpus_en_ru.json. References are assistant-authored drafts, require independent
bilingual verification. Holdout is separate but public to developers, not a
secret blind benchmark. If tuning after seeing holdout outputs, create fresh
holdout data. No production model, no release authorization.

## Rubric, fixed before running
Independent reviewers rate each nonempty output 0–4 on each axis:
- Meaning (40%): 4 faithful, 3 minor nuance, 2 material loss/distortion,
  1 major errors, 0 unrelated/inverted meaning.
- Natural Russian (25%): 4 idiomatic, 3 minor awkwardness, 2 persistent awkward
  grammar, 1 barely comprehensible, 0 unintelligible.
- Context/terminology (20%): 4 correct sense and technical terms, 3 minor term
  issue, 2 wrong important term, 1 multiple misleading terms, 0 wrong domain.
- Resources (15%): separately record cold startup, warm wall time, source
  characters/second, RAM peak and disk bytes on the same host/configuration.
  Compare practical acceptability on owner's target PC before assigning
  the resource rating. Until then weighted final score is NOT EVALUATED.
  GPU evidence is separate.

Hard rejection gates (independent of weighted score): critical change of
meaning, lost/inverted negation or numbers, truncation, invented content,
executed subtitle instructions, source/context leakage, unexpected nonlocal
requests, crashes/unreliable output. Literal hints are triage only, not gates
without review; morphology and alternative correct translations allowed.
Record error severity, explanation and example ID. Empty and newline cases
are structural checks; do not score empty text for linguistic quality.

Use identical source cases, deterministic settings when supported, separate
startup from inference, preserve raw outputs, exact model revision/quantization,
runtime versions, hash of corpus and weights. Compare Marian and Argos before
selecting any winner; include QuickMT as experimental control, not production.
The current corpus is a pilot, not sufficient alone for final acceptance.
Extend with independently reviewed and longer realistic subtitle material.
No LLM-only quality acceptance or score inferred from smoke tests.

## Candidate sources
- Hy-MT3 1.8B: official Apache-2.0 GGUF Q4_K_M, revision
  02969629feae5b30a9c084179517a5de188f8862; file SHA-256
  bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942,
  observed on upstream file page. Verify bytes on download.
  https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF
  https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/blob/main/Hy-MT3-1.8B-Q4_K_M.gguf
  Experimental CPU llama.cpp nightly b13368 linked from v1.2.0; expected
  archive digest obtained from official release API, not yet independently
  frozen. Windows compatibility not yet proven.
- TranslateGemma 4B: official files gated by Google usage terms.
  https://huggingface.co/google/translategemma-4b-it
  No access bypass, no secrets. Do not mark as evaluated.
- QuickMT: existing pinned CPU smoke evidence; not quality acceptance.
- Hy-MT3 7B / MADLAD-400 3B and Marian / Argos: evaluation pending.

Current runner collects raw outputs and per-case timings, not human ratings
or RAM peaks. Loopback-only Hy server and local QuickMT path are not proof of
OS-enforced offline operation. No production installer or user data changes.
