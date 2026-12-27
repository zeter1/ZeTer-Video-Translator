# Контекст и качество перевода — экспериментальная ветка

Базовый commit: 5cee456c8f265243d11705699ee706e1f2823ad4. Стабильный main не меняется. Старый fast-режим остаётся по умолчанию. Новые задачи получают снимок режима; существующие задачи и контрольные точки не пересоздаются.

## Этапы (6)

1. Зафиксирован baseline, изолированная ветка; исходная версия сохранена в Git. Полная исходная проверка ожидается.
2. Смысловые окна: в этой итерации сохраняется существующее объединение предложений и исходные времена. Расширение окон блокировано до отдельного теста миграции checkpoints (включая ручные правки и перезапуск).
3. Реализован начальный профиль музыки EN→RU: восемь проверяемых музыкальных выражений, четыре разговорных идиомы и пять узких исправлений очевидных кальк в локальном резерве; пропуск ожидаемой терминологии — сигнал, не доказательство ошибки. Пользовательский словарь сохранён. Другие профили, ручной выбор темы и корпус реальных фраз ещё не реализованы.
4. Реализованы четыре опциональных режима: fast (прежний), offline (запрет сетевого перевода текста), smart (музыкальные сигналы + выборочный Google Repair), max (запрос сравнения всех локальных сегментов через существующий пакетный Google; валидный локальный результат при сбое). Сравнение эвристическое; это не гарантия смысловой точности. Официальные API и отдельные модели оценки пока не добавлены. Offline не означает отсутствие сети для загрузки Whisper или синтеза голоса.
5. Режимы доступны в desktop settings и резервном Tk. Сохранение и снимок новых задач подключены. Реальная проверка UI, восстановления и сети ещё обязательна.
6. Тесты: добавлены unit-тесты с подменёнными провайдерами. Перед merge: полный offline regression, verify_project, реальные ролики с экспертной разметкой, Windows EXE/model-self-test/FFmpeg/Pause Sync и проверка SHA-256. До этого не публиковать Latest. Не запускать workflow_dispatch экспериментальной ветки: существующий workflow публикует release.

Не редактировать README. Реальные видео и ручные правки пользователя пока не получены. Не отправлять их внешним провайдерам без разрешения.

## Контрольная точка 27.12.2026 — R1 / R2

| Этап | Статус | Доказательства / остаток |
|---|---|---|
| R1 | PASS (GitHub baseline) | PR #3 draft, main 5cee456c8f265243d11705699ee706e1f2823ad4, исходный head e4660ab9f68968162937ae76b9a4895bac25ac5a. CI 52086169487: 449 tests, 28 skipped; 52086682323: 451 tests, 28 skipped. AGENTS/VERIFICATION прочитаны. Zeter-PC offline: локальный backup/worktree, навыки и sync не выполнены, обязательны при доступе до выпуска. |
| R2 | DOING | Реализованы опциональные bounded windows и read-only соседний контекст для smart. Unit RED→GREEN планировщика: 5 ошибок на старом blob d7e3ee38a713f42d417bbf4c0801dbe66c2d7c9c, 6/6 PASS на новом blob 9c27f18f7f914612752c5ce3df38ad837a5ca252; тестовый blob 60b73dee4f942b2cfa436184cdef7b95e9d13af9. Хеши точных копий сверены, config подменён только двумя фактическими константами 8/3900. Это изолированный Python-тест, не полный проект. |
| R3 | TODO | Универсальные профили, ручная тема, независимый корпус 60–80 примеров. |
| R4 | TODO | UI/приватность, маршрутизация, отчёт, offline и ограничения. |
| R5 | TODO | Полный gate, реальные модели/видео, синхронизация, MP4 и восстановление. |
| R6 | TODO | Проверенная EXE, локальная синхронизация, merge и stable Latest. |

Закрыт 1/6 этапов по разрешённому офлайн-ПК варианту R1. Код R2: 82b023906f3d61721f3e1cd832a9c07daa5a000c (тесты окон), d595afcf458ac5efad21809a2748e2b0fdd5e949 (планировщик), dcaea1b4d252a09092d594a7fdfa8868cfbe8cf4 (подключение), 944b2bbfd7dd658ab997c14b08e2c069865fc822 (тесты соседнего контекста), 91ab14669c96b4d0443292eeaeadeca400dc2204 (контекстный repair), c6b57bf48889331782aa3fec3e1cef8297d5b6b3 (первый проход и retry). CI для последнего кодового SHA: https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52088706293 — при записи результата ещё нет; отменённые промежуточные CI не являются PASS.

Решения R2: до 35 секунд, gap <= 0.8 с, overlap tolerance 0.12 с, существующие 8 сегментов / 3900 символов, неизменные checkpoint IDs/времена/содержимое записей. Разрывы по пропущенным IDs, известным speaker/language, неверному времени, музыке и ручным правкам. Smart может добавить ближайшую принятую локальную реплику в уже разрешённый online запрос; соседний перевод read-only, дополнительные контекстные строки не повторяются поштучно. Один дополнительный bounded request при структурном отказе; временная ошибка использует прежний локальный fallback без дополнительного запроса. Fast/offline не подключают эту логику. Порядок и маркеры валидируются, это не доказательство семантического выравнивания или того, что Google использует контекст. Существующее join_sentences и его subtitle projection не менялись. Speaker boundary проверяется только на доступных метаданных после существующего merge_short_segments: diarization не добавлена. Нельзя считать R2 завершённым: CI новых двух тестов repair, интеграция resume/manual/subtitles, реальный провайдер и безопасная обработка целой неразмеченной фразы ещё не подтверждены. До R4 явно объяснить передачу соседнего текста в UI и обеспечить настройку разрешения. Не менять main, README, Latest; не запускать workflow_dispatch экспериментальной ветки. Следующий шаг — CI текущего head и точечный RED→GREEN при необходимости, затем безопасное сопоставление/границы и R3, не добавляя новые этапы.


## CHECKPOINT 03 — подтверждение CI (27.12.2026)

- CI 52089066739 для 68b3800: 459 tests, 28 skipped, 431 без пропуска, 0 failures/errors (по предыдущему checkpoint).
- RED CI 52089783264 для 8978af1: 462 tests, 2 failures (smart/max singleton invalid repair), 28 skipped; timeout/cancel PASS. Fix fc98499 изолирует provisional ответы на копиях target rows, не меняет fast.
- 5bf367d / 5395726: raw ASR provenance для первого прохода/retry, только однозначные последовательные строки; merged/duplicate/unknown изолируются. Legacy merge, checkpoint keys и subtitle projection не изменены. Это не diarization. 17190b5: тесты raw provenance; isolated RED 3 errors / GREEN 9/9 (с шестью предыдущими тестами), точные blobs 57dd93c1d979d472eb7ba502d9c3611d8411c062 и a9722103b412ace722835b22c4047909d5e48dc1 по предыдущему checkpoint.
- CI https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52090307514 для 17190b5618a2be3132d8719338b960c0da1fee08: completed SUCCESS, verify job 161067326361, compile и offline regression SUCCESS, package/publish skipped. Запрошенный raw job log вернул 404 BlobNotFound; точное число тестов не подтверждено.
- PR #3 open/draft/unmerged, main 5cee456c8f265243d11705699ee706e1f2823ad4, Zeter-PC offline. R2 DOING: проверить прямой online fallback без local route, интеграцию resume/manual/skip_tts/cached gap и subtitle projection; verify_project/CODE_MAP. Реальный смысловой выигрыш и безопасное выравнивание не доказаны. Не менять main/Latest, не запускать workflow_dispatch. R1 PASS GitHub; 1/6.

## CHECKPOINT 07 — R2 integration GREEN / R3 corpus (27.12.2026)

- RED 52090908564: 468 tests, 4 subtest failures, 28 skipped (direct online). Fix 83b61046862e0fa8efeb0fbca5fedceb32e0ff58, GREEN 52091548416: 468 tests, 28 skipped, 440 passed. Fake providers, not live HTTP.
- Integration 882a7527289e105e63328f56922ca8995e42baa2, CI https://github.com/zeter1/ZeTer-Video-Translator/actions/runs/52092395821, verify 161074003441: completed SUCCESS, 470 tests in 25.283s, OK (skipped=28), 442 passed, 0 failures/errors; both new tests PASS; compile SUCCESS, package/publish skipped. Tests use mocked media/model boundaries, real planner/translation batch. Subtitle projection proves windows and word preservation, not semantic alignment.
- R2 HOLD (structural regression PASS): live semantic alignment, real provider/model and full verify_project/CODE_MAP remain unproved. No further speculative R2 fixes. Strict markers/fallback unchanged. Zeter-PC offline. R1 PASS GitHub; 1/6 closed.
- R3 DOING: frozen corpus and manifest integrated under tests/fixtures, exact SHA-256 c714526b4a6bdf340c05418f1eedf14c0719a2fb14060dd1b5cf557ea319ce97 / b6c70c9e1e2195d446e9afbee7c5a3c4a74a1bdee46dabbcf31df9c3348686f2; 64 cases, 84 synthetic ASR segments. See docs/CONTEXT_QUALITY_EVALUATION_V1.md. No live MT measurements. Next: neutral Auto, manual topic snapshot, narrow profile rules and counterexamples without fitting to the corpus. R4–R6 TODO. No main/Latest/README changes, no workflow_dispatch.


## CHECKPOINT 08 — R3 implementation (27.12.2026)

- CI 52093017725, job 161075988449: completed SUCCESS, compile and offline regression SUCCESS, full log: 470 tests in 21.222s, OK (skipped=28), 442 passed; package/publish skipped. Corpus and methodology unchanged.
- R3 DOING: stable IDs auto/general/music/it/education/business/video-games; English auto requires two distinct evidence families and stays General on competing qualifying topics. Other languages default General in Auto; manual ID retained, legacy correction adapter only EN→RU. Fast keeps legacy detector and corrections. New modes restrict old course corrections to narrow source triggers, without forced formality. Manual profile is normalized into opt-in task audio snapshot, including automatic Russian job path. UI selection still R4; pending CI and dedicated pipeline/resume integration tests. No live MT results. R2 HOLD and R1 PASS unchanged. Zeter-PC offline. No main/Latest/README changes.

## CHECKPOINT 09 — profile regression GREEN / GitHub-only development (27.12.2026)

- CI 52093635625, verify 161078008673: completed SUCCESS, compile and offline regression SUCCESS; full log 473 tests in 25.133s, OK (skipped=28), 445 passed, all three new profile tests PASS. Package/publish skipped.
- Owner explicitly directs development without access to their computer. Continue in GitHub only; no Bridgerator/local skills or local sync. Prepare a candidate binary for owner Windows/live model/media acceptance; do not replace stable Latest before acceptance. R1–R6 unchanged; owner testing is acceptance, not extra development scope.
- Added real process() profile/resume coverage (mocked media/provider boundaries, real resolver/normalization), and automatic-RU task snapshot/queue roundtrip coverage. CI 52094207165, job 161079832010: SUCCESS, 474 tests in 22.734s, OK (skipped=28), 446 passed; both new integration assertions passed. Compile/regression GREEN, package/publish skipped. R3 profile implementation and technical integration GREEN; live quality evaluation remains pending.

## CHECKPOINT 10 — R4 implementation (27.12.2026)

- R4 adds topic selection in Tk and desktop, stable IDs, Russian labels, settings persistence and immutable new-task snapshots. Fast ignores profile. Auto on non-English source is General.
- Explicit smart-only online context consent defaults off; only literal True is accepted by task normalization. No consent means target-only repair (ordinary online translation can still send text needing translation); offline MT sends no text to online translators. Consent is captured per task; changing form does not rewrite existing tasks. Initial and retry calls use the same normalized snapshot. Switching out of Smart clears UI consent.
- Added regression coverage of literal consent, target-only repair, process calls and automatic-RU queue reload. New CI pending; no claim of successful execution yet. Windows UI/live models/media not exercised. R1 PASS, R2 HOLD live gates, R3 technical integration PASS/live quality HOLD, R4 DOING, R5/R6 TODO. No PC access, no main/Latest/README/corpus changes. No workflow_dispatch.

## CHECKPOINT 11 — R4 targeted settings gates

CI 52094804054, verify 161081779592: SUCCESS, 476 tests / 28 skipped / 448 passed, 0 failures/errors; package-windows skipped. Consent normalization and process/resume/queue integration passed. Added headless tests for real desktop read_form/set_option, Tk Tcl variable trace, real save/load and normalized task snapshots, legacy harness/settings, strict booleans and revocation when leaving smart. Extracted the existing Tk trace binding unchanged into a testable helper; no Windows widget rendering claimed. New tests are pending CI. R5 full project gate and synthetic FFmpeg/MP4 remain; R6 separate candidate workflow, no stable publication. No owner PC, main, README or frozen corpus changes.

## CHECKPOINT 12 — R4 technical GREEN / R5–R6 candidate gates

CI 52095314631, job 161083424523: completed SUCCESS, 480 tests in 24.935s, OK (skipped=28), 452 passed, 0 failures/errors. All four targeted settings tests passed. R4 technical PASS; native Windows UI acceptance pending. R2/R3 live quality remains HOLD, no new speculative changes.

Candidate version 2026.12.27.28. Separate push-only branch workflow uses read-only repository permissions, exact checkout SHA, UTF-8, real FFmpeg/ffprobe and libx264, JS syntax, full verify_project with synthetic media, existing onefile build and packaged self/model tests. Generated navigation documents are retained as evidence and tracked checkout restored before packaging. Upload verified candidate with checksum and manifest only on successful gates; preserve diagnostics even on failure. No release/tag/merge/main changes and no publishing workflow dispatch. Candidate CI is not yet a PASS. External acceptance remains separate; no access to owner PC.
