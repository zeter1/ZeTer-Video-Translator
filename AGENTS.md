# AGENTS.md — ZeTer Video Translator / Codex Context v4

Goal: **route first, then read ~50–150 source lines**. Do not inspect the repository recursively for a local task.

Project overview: `README_RU.txt` and `docs/ARCHITECTURE.md`; runtime state: `docs/RUNTIME_DATA.md`. Before executing tests/import/startup, follow `docs/VERIFICATION.md` for state isolation and Windows UTF-8.

## Owner-controlled README (mandatory)

- `README.md`, `README_EN.md`, `README_RU.txt` and their published screenshots in `docs/screenshots/` are owner-controlled documentation. Treat them as read-only by default, including during feature work, bug fixes, refactoring, version bumps, release preparation and automatic documentation updates.
- Codex, ChatGPT and other automation must not edit, rewrite, regenerate, translate, rename, delete, replace or revert these files or screenshots without a separate explicit request from the project owner authorizing that specific README change. A general instruction to update documentation, publish or upload the project is not permission to change README.
- Keep technical implementation notes in the appropriate `docs/` files, version history in `CHANGELOG.md` and release notes in `RELEASE_NOTES_RU.md`. If a README correction is needed, report it and obtain explicit owner approval first.
- The current published `main` README is the canonical public copy. For a requested synchronization from GitHub, copy the approved README and its assets exactly; do not rewrite them. Never overwrite newer GitHub README files with stale local copies or generated text during source uploads.
- Before committing or publishing, inspect the diff for these protected paths. Exclude unauthorized README changes from the commit/upload without reverting other people's work. Preserve this rule in future agent-instruction updates; do not weaken it without explicit owner approval.
- This section takes precedence over general documentation-update instructions within this project. It is an agent policy, not a filesystem permission or GitHub access-control mechanism.

## Required fast path

```bash
python tools/find_owner.py "symptom or task"
python tools/codex_context.py "same task"
python tools/codex_context.py "same task" --code
```

After editing:

```bash
python tools/verify_task.py "same task"
```

Before handoff or after shared/high-risk changes:

```bash
python tools/verify_project.py
```

## Context rules

1. `find_owner.py` chooses one deterministic **PRIMARY** owner.
2. `codex_context.py --code` enforces the task-card source budget.
3. Open `SUPPORT` only when primary evidence crosses that boundary.
4. Do not open `DO NOT READ YET` for background context.
5. For side effects/state/callers:
   ```bash
   python tools/change_surface.py "same task"
   ```
6. Never start with recursive file listing, all `*.py`, all docs, `CODE_MAP.json`, or all of `pipeline/process.py`.
7. `CODE_MAP.json` is machine-only. `CODE_INDEX.md`/`TASK_CARDS.md` are fallback maps.

## Long workflows

Use exact phase slices:
- `VT1..VT8` one-video pipeline; translation subphases `VT3A..VT3D`
- `TG1..TG5` Edge/gTTS generation
- `TL1..TL5` Pause Sync/TTS timeline
- `BW1..BW4` batch worker
- `FM1A..FM4` final MP4

Example:

```bash
python tools/codex_context.py "final mp4 nvenc timeout" --code
python tools/codex_context.py --phase FM1B --code --max-lines 100
```

## Ownership

Compatibility wrappers are not owners. `CODE_MAP v3` has one canonical `primary_owner` per duplicate symbol. Substantial new logic belongs in the PRIMARY returned by `find_owner.py`, not in facade files.

Facades: `pipeline/translator.py`, `pipeline/timeline.py`, `pipeline/tts.py`, `ui/batch.py`, `ui/review.py`, `media/video.py`, `diagnostics/problem_reporting.py`.

For assembly or 99% failures, read `docs/DIAGNOSTIC_EVIDENCE.md` and check the matching session and file. Compare `summary.json` fields `last_failed_assembly` and `assemblies` with `problems.jsonl` by sequence. Check for `diagnostic_health.json` before inferring that an event was absent.

For any reported problem follow [the diagnostic read order](docs/DIAGNOSTIC_EVIDENCE.md#session-diagnostics-schema-6). Match build, session, video and attempt. Check the first failure, recovery evidence, final file state and integrity separately. Compare the same scenario after the change. Use measured repeated incidents and stage durations for improvement proposals. Never infer a cause solely from an issue card or a quiet heartbeat.

## Compatibility / data safety

Keep historical `import video_translator as vt` and monkeypatch compatibility via `public_api.py` + `core/compat_bridge.py`.

Runtime is not source: `logs/`, `Логи проблем/`, `translated_texts/`, `tts_cache/`, `work/`, `__pycache__/`.

Do not delete source videos. Final success requires verified MP4 video+audio. Recovery/checkpoint is a data-safety contract.

## Version and verification

Follow [the version procedure](docs/ARCHITECTURE.md#application-version) once per delivered update and record the same version in the root CHANGELOG.

## Обязательное ведение истории изменений

- Единственный журнал версий — `CHANGELOG.md` на русском языке. Не создавайте отдельные CHANGELOG-файлы. `RELEASE_NOTES_RU.md` описывает конкретный выпуск, а не дублирует всю историю.
- Перед правками прочитайте [правила ведения CHANGELOG](docs/CHANGELOG_GUIDE.md) и используйте [шаблон записи](docs/CHANGELOG_TEMPLATE.md).
- Каждую новую версию описывайте с причиной, понятным результатом для пользователя, конкретными техническими изменениями, совместимостью, проверками и известными ограничениями. Не выдавайте планы или неподтверждённую публикацию за факт.
- Сверьте запись с фактическим diff и результатами тестирования. Сохраняйте историю и доказательства, не придумывайте отсутствующие даты, номера или результаты. Документационные изменения не требуют нового EXE.
- Перед передачей работы запустите `python tools/verify_changelog.py` и `python tools/test_verify_changelog.py`. Не ослабляйте проверки и не изменяйте защищённые README без отдельного разрешения владельца.

## Verification truthfulness

`verify_task.py` runs static/import plus exact mapped regression selectors. If a task-card has no exact test, do not claim targeted coverage; use the full suite when behavior changed.

`verify_project.py` checks compile, legacy API/program-dir, CODE_MAP v3 canonical ownership, deterministic routing/budgets, targeted verification, context benchmark and the complete regression suite. Opt-in synthetic media checks are described in `docs/VERIFICATION.md`.

Live Whisper/GPU, Edge/gTTS/VPN, NVENC and long FFmpeg require real Windows runtime evidence.

## Сборка и тестирование Windows EXE при разработке

При изменениях программы проверяй и исходники, и свежую сборку из этих же файлов. Используй отдельную тестовую копию, чистый профиль и синтетические данные. Не используй рабочую очередь, профили пользователя и ранее собранный EXE. Не копируй бинарник в рабочую папку без отдельного поручения.

1. Следуй [порядку изоляции и тестов](docs/VERIFICATION.md) и текущему заданию `package-windows` в [.github/workflows/python-check.yml](.github/workflows/python-check.yml). Запускай команды из корня тестовой копии в отдельной среде Python x64 версии из workflow. Создай пустые папки профиля и временных файлов, в том числе с кириллицей. Меняй переменные только для дочерних процессов.
2. Установи обе группы зависимостей и закреплённый в workflow PyInstaller. Проверь `python -m pip check`. Укажи пути к настоящим ffmpeg.exe и ffprobe.exe через FFMPEG_BINARY и FFPROBE_BINARY. Выполни `python tools/verify_project.py` с VT_RUN_MEDIA_TESTS=1 и профильные тесты интерфейса.
3. Собирай командой `python tools/build_exe.py --onefile`. Убедись, что проверка DLL прошла. Запиши SHA-256 файла `dist/ZeTer-Video-Translator.exe` и версию из videotranslator/config.py. При сборке из Git сохрани SHA коммита. Если папка без Git, привяжи результат к контрольным суммам исходников.
4. На том же EXE выполни в отдельных профилях `--self-test` с ZETER_SELF_TEST_REPORT и `--model-self-test` с новым ZETER_MODEL_SELF_TEST_ROOT. Скопируй настройки из шагов workflow, исключи системный FFmpeg из поиска, задай TEMP, TMP и TMPDIR с кириллицей. Дождись завершения процессов, проверь коды возврата, отчёты, 7 голосов Piper и 5 Silero.
5. В PowerShell 7 выполни `./tools/verify_packaged_storage.ps1 -Binary $exe -Scratch $scratch -ExpectedVersion $version -ExpectedSha256 $hash`, где $exe — полный путь к собранному файлу, $scratch — отдельная пустая папка, $version и $hash — проверенные значения из шага 3. Проверь оба интерфейса, повторный запуск и изменённый сценарий в EXE. Укажи PASS, FAIL и NOT_VERIFIED отдельно для сборки и запуска. Если проверка не выполнена или упала, не выдавай EXE за стабильный.

Публикация на GitHub требует поручения владельца. Стабильный выпуск собирается штатным workflow из main после проверок.
