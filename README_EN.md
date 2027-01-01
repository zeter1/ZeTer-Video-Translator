<p align="center"><img src="docs/readme/banner.svg" alt="ZeTer Video Translator — Windows video translation and dubbing" width="100%"></p>

<p align="center"><a href="README.md">Русский</a> · English</p>

<p align="center">
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/releases"><img alt="Latest release tag" src="https://img.shields.io/github/v/release/zeter1/ZeTer-Video-Translator?display_name=tag&amp;style=flat-square"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/actions/workflows/python-check.yml"><img alt="Python checks" src="https://img.shields.io/github/actions/workflow/status/zeter1/ZeTer-Video-Translator/python-check.yml?branch=main&amp;style=flat-square&amp;label=checks"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/releases"><img alt="Downloads" src="https://img.shields.io/github/downloads/zeter1/ZeTer-Video-Translator/total?style=flat-square"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/zeter1/ZeTer-Video-Translator?style=flat-square"></a>
  <img alt="Windows x64" src="https://img.shields.io/badge/Windows-x64-0078D4?style=flat-square">
</p>

<h1 align="center">ZeTer Video Translator</h1>
<p align="center"><strong>AI-assisted video translation, dubbing and subtitle creation</strong></p>
<p align="center">Watch foreign-language tutorials, courses, lectures and interviews with Russian narration or translated subtitles while retaining the original audio.</p>
<p align="center"><a href="https://github.com/zeter1/ZeTer-Video-Translator/releases"><img alt="Download for Windows — Releases page" src="https://img.shields.io/badge/Windows-Download_EXE-167D56?style=for-the-badge&amp;logo=windows&amp;logoColor=white"></a></p>
<p align="center"><a href="CHANGELOG.md">Changelog</a> · <a href="https://dkoles.com">Author website</a> · <a href="https://dkoles.com/news/razrabotka_sajtov_programm_i_servisov_pod_vashi_zadachi/2026-11-11-101">Development services</a></p>

ZeTer Video Translator is a Windows application that turns local recordings into MP4 files with translated narration, subtitles or both. Speech recognition runs on your PC, text translation takes place in an external AI service of your choice, and the application handles narration and video assembly. Use it for tutorials, courses, lectures, interviews and technical demonstrations.

> **Current workflow:** the new user-facing workflow does not require a built-in machine translation engine. You manually send the exported task to ChatGPT, Codex or Qwen and import the response. Access to or a subscription for external services is not included in the EXE.

[Download](https://github.com/zeter1/ZeTer-Video-Translator/releases) · [Quick start](#quick-start) · [Features](#features) · [Subtitles](#creating-subtitles) · [How it works](#how-it-works) · [Interface](#interface) · [Languages](#supported-languages) · [Models](#models-and-requirements) · [Updates](#updates) · [FAQ](#faq) · [Settings](#settings-reference) · [Multiple videos](#processing-multiple-videos)



**Jump to:** [First translation](#quick-start) · [Settings by use case](#practical-scenarios) · [Learning example](#learning-example) · [Troubleshooting and recovery](#diagnostics-and-recovery) · [File locations](#where-files-are-stored)

## What you will get

**Foreign-language source video → finished MP4 with narration, subtitles or both.** Choose a mode, optionally select a voice and subtitle appearance, review the translation and save the result to your folder. The original file is not replaced.

| What you need | What the app does |
|---|---|
| A local video | Extracts and recognizes speech |
| An installed ASR model and a voice (if narration is needed) | Prepares text, creates subtitles and/or narrates the reviewed translation |
| Access to ChatGPT, Codex or Qwen | Exports tasks and validates returned files |
| Free disk space | Assembles the MP4 using Pause Sync |

<a href="docs/screenshots/home.png"><img src="docs/screenshots/home.png" alt="ZeTer Video Translator main window (previous interface)" width="100%"></a>

*Overview image of a previous interface; button placement may have changed. The guide below uses the current labels.*

**Start here:** [download for Windows](https://github.com/zeter1/ZeTer-Video-Translator/releases) → [translate your first video](#quick-start) → [adjust settings](#settings-reference).

## Who is it for?

| Use case | Example |
|---|---|
| Learning | Foreign-language courses, lectures and workshops |
| Developers and IT | Programming tutorials, technical demonstrations and conferences |
| Marketing and business | Training on advertising, sales and digital tools |
| Language learners | Compare original speech, translation and subtitles |
| Content creators | Localize your own videos and materials you have permission to use |

**What makes ZeTer Video Translator different:** choose an external AI service, review translated text before narration, and create synchronized MP4 output. The manual task exchange does not require configuring an API key in the application.

## Features

| Feature | What it offers |
|---|---|
| 🎙️ Speech recognition | Whisper or TinyASR; manual selection or automatic selection based on CPU, RAM, VRAM, CUDA and installed models |
| 🧠 External AI translation | ChatGPT / Codex / Qwen, target language selection for text, split tasks for long recordings |
| 📦 File exchange | ZIP export for ChatGPT/Codex, ZIP/JSON import with structure, ID and completeness checks; a separate Qwen profile |
| 🔊 Narration | Russian narration: local Silero and Piper voices; online Microsoft Edge TTS voices with separate consent |
| 🎬 Pause Sync | Aligns translated narration with on-screen activity |
| 📝 Subtitles | Translated subtitles with original audio or narration: burned-in text, a selectable MP4 track or a separate SRT file; appearance controls and preview |
| 📁 Queue and history | Multiple videos, progress tracking, persistent translations and compatible checkpoint recovery |
| 🔄 Updates | Stable-release checks and notifications; users replace the EXE themselves |

## How it works

**Video → Speech recognition → External AI translation → Translation review → Narration and/or subtitles → Finished MP4**

The diagram below shows the full workflow, including file exchange with the AI service.

<img src="docs/readme/workflow-en.svg" alt="Eight stages from adding a video to the finished MP4" width="100%">

### Why Pause Sync?

A translated sentence may be longer than the original. Simply replacing the audio can cause explanations to lag behind the screen. Pause Sync uses natural pauses first, then limited speech acceleration and, when needed, temporarily freezes the video until narration finishes. The output duration may change.

### Synchronization example

Imagine a source segment lasting 4 seconds and a Russian narration lasting 6 seconds. Without synchronization, the translation could overlap the next segment. Pause Sync accounts for available pauses and allowed speech acceleration, and holds a frame if needed. This is an illustration, not a measured benchmark.

<img src="docs/readme/pause-sync-en.svg" alt="Illustrative comparison of narration with and without Pause Sync" width="100%">

## Quick start

**Goal:** produce your first video with Russian narration, from source file to finished MP4. Start with a short sample (1–2 minutes).

[1. Download](#step-1-download-and-launch) · [2. Models](#step-2-install-models) · [3. Videos](#step-3-add-videos) · [4. Settings](#step-4-configure-settings) · [5. Recognition](#step-5-recognize-speech) · [6. AI translation](#step-6-translate-text-with-ai) · [7. Import](#step-7-import-and-review) · [8. Assembly](#step-8-narration-and-output)

The current interface uses Russian labels; the original button names are provided below to help you find them.

### Before you start

- [ ] Select a short test video you have permission to process.
- [ ] Ensure there is space for models, temporary audio and the MP4.
- [ ] Make sure you can access your chosen external AI service.
- [ ] Create a separate output folder so you can easily find the finished video.

There is no need to install every model or upload the original video to an AI service. A short test is intended to validate the workflow, not measure maximum performance.

### Step 1. Download and launch

1. Open the [program download page](https://github.com/zeter1/ZeTer-Video-Translator/releases).
2. Select the latest stable release and download `ZeTer-Video-Translator.exe` from Assets.
3. Create a separate writable folder, for example `D:\ZeTer Video Translator`, place the EXE inside and launch it.

The published standalone build does not require separate Python or FFmpeg installations. Models are downloaded separately. The classic interface may open if WebView2 is unavailable. If Windows warns you, verify the file origin and SHA-256 as described in [Updates](#updates).

**Result:** the main application window is open.

### Step 2. Install models

Open Models («Модели»). Install at least one recognition model and, for local Russian narration, a compatible voice and its engine.

| Component | Purpose |
|---|---|
| Whisper Base / Small | Multilingual speech recognition |
| TinyASR | Alternative for English, Russian and Ukrainian |
| Silero or Piper | Local Russian narration; install the Piper engine too if required |
| Microsoft Edge TTS | Online narration; internet and consent to send text are required |

Click Install («Установить»), wait for the download and check the Installed («Установлено») status. Auto selection chooses only from installed models.

**Result:** a recognition model and the chosen narration option are available.

**Minimum setup for a first run:** one installed ASR model (for example Whisper Base) and one available Russian voice. Piper also needs its engine. Edge TTS does not require a local voice but needs internet access and permission to send text. An ASR model listens to the source; a voice reads the translated text.

### Step 3. Add videos

1. Click Choose video («Выбрать видео») or Add folder («Добавить папку»).
2. Select one or more files. Supported formats include MP4, MOV, MKV, AVI, WebM, TS and FLV.
3. Check the source list. Removing an entry does not delete the source file.
4. Set an output folder with sufficient free disk space.

**Result:** videos and the destination folder are selected.

### Step 4. Configure settings

For your first run, leave audio settings at their defaults and fill in the main fields from top to bottom.

| Setting | Recommendation |
|---|---|
| Source language («Язык видео») | Detected automatically |
| Target language («Перевести на») | Russian for narration or subtitles; other available languages for subtitles without narration |
| Translation mode | Narration only, original audio with subtitles, or narration with subtitles (see [instructions](#creating-subtitles)) |
| Narration voice («Голос озвучки») | Choose an installed local voice or an online Edge voice |
| Speech recognition («Распознавание речи») | Auto, based on hardware and installed models |
| Output folder («Папка результата») | Choose where to save the finished video |
| Translation + original («Перевод + оригинал») | Enable to keep the original soundtrack in the background |
| Original/narration volume | Adjust the audio balance |
| Maximum speech speed | Start with the balanced 1.20× setting |
| Preview mix before MP4 assembly | Enable to check audio for a single video |

> [!IMPORTANT]
> The current interface supports narration in Russian only. For other target languages, use original audio with translated subtitles. TinyASR supports English, Russian and Ukrainian; choose Whisper for other source languages.

Pause Sync uses available pauses and can hold a video frame to avoid cutting off narration. The output duration may differ from the original.

### Step 5. Recognize speech

1. Click Recognize speech («Распознать речь»), or Add to queue («Добавить в очередь») if processing is already active.
2. Follow progress in Tasks («Задачи»). The application extracts and recognizes speech locally.
3. When recognition finishes, open AI translation («Перевод с ИИ») in Tasks and select the video.

**Result:** the source speech is transcribed; translation has not yet been performed.

### Step 6. Translate text with AI

Choose either workflow. No API key needs to be configured in the app; you submit the exported task to the service yourself.

| Service | Send to AI | Import into the app |
|---|---|---|
| [ChatGPT](https://chatgpt.com/) / Codex | One complete ZIP | ZIP containing the translation |
| [Qwen](https://chat.qwen.ai/) | One MD file per new conversation | One or more JSON files |

<img src="docs/readme/exchange-en.svg" alt="Two external AI file exchange routes" width="100%">

#### Option A — ChatGPT / Codex (ZIP)

1. Select the video and click Download ChatGPT/CODEX translation task («Скачать задание на перевод ChatGPT/CODEX»).
2. Save the ZIP archive. **Do not extract it for the normal workflow.**
3. Click Open ChatGPT («Открыть ChatGPT») or open the chosen service yourself.
4. Start a new conversation, attach the entire ZIP and send it. If needed, add:

   > Follow the instructions inside the archive. Translate every part into the specified language and return a completed ZIP archive for import into ZeTer Video Translator. Preserve the task structure and identifiers.

5. Download the returned translation ZIP. Do not edit its metadata fields or manually modify JSON.

**Result:** a completed ZIP ready for import. You do not need to upload the original video; the AI needs the exported text task.

#### Option B — Qwen (MD → JSON)

1. Click Download Qwen translation task («Скачать задание на перевод Qwen»).
2. Save the MD file for a short video; extract the ZIP if the program generated multiple parts.
3. Open [Qwen](https://chat.qwen.ai/) and start a new conversation.
4. Attach one MD file and send it. Save the resulting JSON according to the task instructions.
5. For multiple parts, use a separate new conversation for each MD file and save all responses.

If the service does not provide a JSON download, copy the JSON code block and use Paste JSON from clipboard («Вставить JSON из буфера обмена») in the app.

**Result:** all returned JSON files are ready to import.

#### Long videos or truncated responses

Use Limits and terminology («Лимиты и термины») to adjust part sizes and supply names or technical terms. External service limits depend on the selected model. If a response is incomplete, first import the valid responses, then use Download missing tasks («Скачать недостающие задания») or Split into smaller parts («Разбить мельче»). There is no need to redo saved translations. Follow the new task instructions and preserve the segment identifiers.

**Long video example:** if the task is split into four parts and only three responses are available, import those responses first. Then export missing tasks for the remaining segments. Four parts is illustrative; the actual number depends on text and selected limits. Do not manually combine JSON from unrelated videos or change IDs.

### Step 7. Import and review

1. In AI translation, click Import completed task («Загрузить выполненное задание»).
2. Select the completed ZIP from ChatGPT/Codex or one or more JSON files from Qwen.
3. The app checks structure, IDs and completeness. Review the summary before saving.
4. Check the segments («Реплики») column. Every segment must have a translation. Download missing tasks if any are absent.
5. Select the video and click Edit text («Исправить текст») to correct errors. Compare the source and translation, paying special attention to numbers, names and technical terms. Optionally request a review by another AI.

**Result:** a complete reviewed translation ready for confirmation.

**Quality check before narration:** compare source and target text in the editor; correct omissions, names, numbers, commands and units. If you edit a source segment, translate it again. If you restore a previous text version, reconfirm the translation. A valid JSON structure does not prove semantic accuracy.

### Step 8. Narration and output

1. Select a video with a complete reviewed Russian translation.
2. Click Narrate and assemble («Озвучить и собрать») and confirm. Online narration requires separate consent.
3. Monitor narration, synchronization and assembly in Tasks. If you enabled mix preview for a single video, check the audio balance before assembly.
4. After successful completion, open the selected output folder and play the MP4. SRT subtitles are also available in the applicable workflow.
5. Check the beginning, middle and end of the video for intelligible narration aligned with on-screen activity.

**Result:** a finished video with new narration. The original file remains intact. For a subtitled output, use the corresponding action in the [subtitle instructions](#creating-subtitles).

### Troubleshooting

| Situation | What to do |
|---|---|
| Recognition button unavailable | Add a video, select the output folder, and check models and voice |
| Recognition is slow | Use Auto or a lighter installed model; check CPU/GPU load and memory |
| AI returned plain text instead of a file | Request the file format specified in the task; Qwen JSON can also be pasted |
| Archive rejected | Use the response matching the selected task; check format and preserve identifiers |
| Translation incomplete | Import received responses and download only the missing tasks |
| Narration unavailable | Check that the target is Russian, the voice and engine are available, and translation is complete |
| Processing interrupted | Keep working data; after restarting, check Tasks and available recovery |
| New version available | Follow [Updates](#updates) without deleting models or data |

If the problem persists, report the app version, failing stage and sanitized logs in [Issues](https://github.com/zeter1/ZeTer-Video-Translator/issues/new/choose).

### Finished video checklist

- [ ] The MP4 opens in a media player.
- [ ] Russian narration is audible and comfortable.
- [ ] Beginning, middle and end are checked; segments are not cut off.
- [ ] The narration matches the on-screen action.
- [ ] The source remains intact; SRT subtitles are checked if generated.

If the duration differs, check synchronization first: Pause Sync may intentionally hold a frame.

## Processing multiple videos

1. Add files or a folder, select the output directory and start recognition.
2. Track each video's progress in Tasks («Задачи»).
3. In AI translation («Перевод с ИИ»), export a task for each required video. Do not mix responses from different tasks.
4. Import completed responses; for long videos, retry only missing parts.
5. Review the completeness and quality of each translation, then narrate and assemble the ready jobs.
6. Check the output files. If processing is interrupted, keep the working data and check available recovery options.

Before starting a large queue, process one short sample with the same settings. This helps you choose the voice and recognition model without reprocessing the whole folder.

### Active jobs, history and recovery

The **active** list in “AI translation” is not a list of every video. Completed MP4s automatically leave the active list; translated text without an MP4 remains active. “Показать завершённые” opens history; “Показать активные” returns to active jobs. “Удалить выбранные” hides selected records, and “Вернуть в список” restores hidden unfinished jobs. “Очистить завершённые” clears completed records from the working list, not the source videos.

In “Задачи” (Tasks), open the finished video folder, go to the text, retry a failed or stopped task, or open its log. After restarting, check saved state and do not delete working data. Recovery depends on checkpoint compatibility.

See [runtime data](docs/RUNTIME_DATA.md) and [restart recovery](docs/RESTART_RECOVERY.md).

## Creating subtitles

In the modern interface, you can translate a video while retaining its original voices, music and sounds, or combine Russian narration with translated subtitles. Original-audio mode does not require a narration voice model.

### Choose a mode

| Mode (Russian UI) | Result |
|---|---|
| Original audio and subtitles («Оригинал и субтитры») | Original soundtrack and translated subtitles; no speech synthesis or Pause Sync holds |
| Narration and subtitles («Озвучка и субтитры») | Russian narration and translated subtitles; timestamps account for Pause Sync holds |
| Narration only («Только озвучка») | Translated narration without adding subtitles to the MP4 |

### Subtitle formats

| Format | How it works |
|---|---|
| Burn into video («Вшить в видео») | Text becomes part of the picture, always visible and cannot be switched off; the video must be re-encoded |
| Selectable MP4 track («Отключаемая дорожка MP4») | Subtitles are stored inside the MP4 and can be switched on or off in a compatible player |
| Separate SRT file («Отдельный файл SRT») | A text file with timestamps is saved alongside the MP4 and can be opened in a player or editor |

For burned-in subtitles, open Appearance and preview («Оформление и предпросмотр»). Adjust font, size, text and outline colors, outline thickness, background box and opacity, one or two lines, and position. Drag the text or resize it by a corner. Before translation, the preview shows sample text. For an MP4 subtitle track or SRT, the player controls appearance and position.

### Create a subtitled video

1. Add your video and select the output folder and target language.
2. Choose original audio with subtitles or narration with subtitles, then select a format. Narration requires Russian as the target language and an available voice.
3. Recognize speech, export the AI task, import the translation and review it.
4. Click Assemble video with subtitles («Собрать видео с субтитрами») or Narrate and add subtitles («Озвучить и добавить субтитры»), depending on the selected mode.
5. Open the finished MP4 and check text and synchronization; load the separate SRT into the player if needed.

You can reassemble a video from history with new settings using a compatible saved translation, without repeating recognition. The source file is not replaced.

## Practical scenarios

Choose the closest match to your task. These settings are starting points for a short test, not benchmark-proven optimal values.

| Task | Recognition | Audio and synchronization | What to check |
|---|---|---|---|
| Foreign-language lecture or course | Auto / Whisper | Narration only, 100% narration, 1.20× | Check numbers, names and terms; split long AI tasks into parts |
| Programming tutorial | Auto / Whisper | Original at 15% if needed, narration at 100% | Keep commands, filenames and code intact |
| Interview or conversation | Auto; compare models on the same excerpt | Start at 1.15× | Review each speaker's lines; do not assume automatic preservation of individual voices |
| Video with important sound effects | Auto | Translation + original, original 15%, narration 100% | Preview the mix so source speech does not drown out narration |
| Resource-constrained PC | Auto / Whisper Base; TinyASR for supported languages | One video and an installed compatible voice | Test a short clip before adding a large queue |
| Dozens of videos | Auto after a short test | Reuse tested settings | Track translation completeness for each task and free disk space |

**For better quality:** review the recognized text first, supply terminology in “Лимиты и термины” (Limits and terms), export the AI task, and review the meaning after importing. Only then start narration. Changing volume or voice cannot fix recognition mistakes.

[Settings reference](#settings-reference) · [Multiple videos](#processing-multiple-videos) · [Back to top](#what-you-will-get)

## Learning example

This fictional short software tutorial illustrates the review process. It is not a quality benchmark or an importable translation file.

| Original line | Poor literal Russian translation | Reviewed Russian translation |
|---|---|---|
| Open the Settings panel. | Откройте панель установок. | Откройте панель настроек. |
| Click Export and save the file. | Кликните экспорт и спасите файл. | Нажмите «Экспорт» и сохраните файл. |
| Make sure the output is 1080p. | Убедитесь, что выход 1080p. | Убедитесь, что разрешение результата — 1080p. |

**Try it with your own video:**

1. Choose a short clip with clear speech and on-screen actions.
2. Run recognition. In AI translation («Перевод с ИИ»), export a task for your selected service.
3. For ChatGPT/Codex, attach the original ZIP as a whole; for Qwen, attach the MD task to a new chat. Follow the instructions inside the task.
4. Import the returned ZIP/JSON, not the original export. Check that every segment is translated.
5. Review button names, terminology, numbers and meaning in the editor. Then start narration and assembly.
6. Compare the source and result in a media player: check clarity, correspondence with on-screen actions and uninterrupted phrases.

### Choosing ChatGPT, Codex or Qwen

| If you prefer to… | Choose |
|---|---|
| Submit a single archive and receive an importable archive | ChatGPT / Codex, if the selected interface supports those files |
| Process separate parts in new chats and receive JSON | Qwen |
| Recover an incomplete translation | Import received parts and export only missing tasks |

Limits depend on service, model and account. Do not change task identifiers, manually combine responses from different videos or submit the original MP4 instead of the task.

[Detailed file-exchange guide](#step-6-translate-text-with-ai) · [Back to top](#what-you-will-get)

## Interface

These screenshots predate the external translation workflow update and may not reflect the current interface.

### Main window

[The main window is shown near the top](#what-you-will-get). Image of the previous interface.

### Translation editor

<a href="docs/screenshots/editor.png"><img src="docs/screenshots/editor.png" alt="Translation editor" width="100%"></a>

Editor: compare original text and translation before narration.

### Voices

<a href="docs/screenshots/voices.png"><img src="docs/screenshots/voices.png" alt="Voices" width="100%"></a>

Voices: choose the narration method.

### Light theme

<a href="docs/screenshots/light.png"><img src="docs/screenshots/light.png" alt="Light theme" width="100%"></a>

Alternative light interface theme.

## Supported languages

| Stage | Support |
|---|---|
| Whisper recognition | Multilingual; depends on the installed model |
| TinyASR recognition | English, Russian and Ukrainian |
| Text translation | Target languages available in the interface; quality depends on the external AI |
| Video narration | Russian in the current interface |
| Translated subtitles | Available target languages; non-Russian targets use original audio |

Text translation into other languages does not imply narration support for those languages. Choose Whisper for source languages outside TinyASR's supported list.

## Models and requirements

| Component | Purpose |
|---|---|
| Whisper Base / Small | Local recognition; availability and speed depend on the model and hardware |
| TinyASR | Alternative local recognition engine; check source-language support |
| Silero / Piper | Local voice synthesis using installed voices |
| Microsoft Edge TTS | Online narration; requires internet and consent to send text |
| FFmpeg / FFprobe | Audio extraction, video assembly and media validation |

- Windows x64; the newer interface uses Microsoft Edge WebView2 Runtime.
- Sufficient free disk space for the EXE, models, source media, temporary WAV and output MP4.
- A compatible CUDA GPU may accelerate supported models; CPU resources also matter.
- Internet access is required for model downloads, external translation, online voices and update checks.

Fixed minimum and recommended RAM/VRAM requirements have not been established here; performance depends on the recording, model and hardware. Verify each model and voice license before commercial use.

### Choosing recognition and narration models

| Option | When to choose it |
|---|---|
| Auto | Start here if you are unsure which installed model suits your PC |
| Whisper Base | When moderate resource requirements are important |
| Whisper Small | When a larger model is desired and your PC can handle the load |
| TinyASR | As an alternative to Whisper for supported languages |

| Voice | Processing location | When to choose it |
|---|---|---|
| Silero | Local PC | For local Russian narration |
| Piper | Local PC | For local narration with a compatible voice and engine |
| Edge TTS | External service | When internet access and sending text to the provider are acceptable |

On a lower-powered PC, start with a short sample, Auto or a lighter installed model. Close resource-intensive applications and check available disk space. Evaluate the result on your own recording before starting a large queue.

Processing speed depends on hardware, video length, engines and settings. Comparative benchmarks and guaranteed processing times have not been published.

## Settings reference

Labels and ranges below were checked against the main WebView form. For a first video, start with the factory audio settings; then change one setting at a time and compare a short test.

| Setting (Russian UI) | Effect | Starting point |
|---|---|---|
| Перевод + оригинал | Mix translated and original tracks | Off — narration only |
| Громкость оригинала | 0–100%; enabled when keeping the original | 15% if enabled |
| Громкость озвучки | 50–150% | 100% |
| Прослушать микс перед сборкой MP4 | Preview a single-video mix before assembly; batch processing does not wait | Enable for a first test |
| Максимальное ускорение речи | 1.15× more holds; 1.20× balance; 1.25× fewer holds | Factory 1.15×; try 1.20× for longer segments |
| Убрать гул ниже | 0–220 Hz, low-frequency filtering | 55 Hz |
| Смягчить верх | 0–16000 Hz; values below 2500 display as Off | Off |
| Итоговая громкость | −24 to −12 LUFS | −16 LUFS |
| Лёгкое шумоподавление | Additional noise processing | Off; try on noisy recordings |
| По умолчанию | Reset audio settings | Use if changes make the result worse |

**Practical scenarios:** for a lecture, start with narration only. For a tutorial with important interface sounds, keep the original at reduced volume. Compare 1.15× and 1.20× on the same short clip if segments are long. These are suggestions, not benchmark results.

### Selecting an ASR model for your PC

| Situation | Try |
|---|---|
| Limited free RAM or VRAM | Auto, one short clip, Whisper Base |
| More resources available | Auto or Whisper Small; compare recognition on the same clip |
| English, Russian or Ukrainian speech | TinyASR as a Whisper alternative |
| Other source languages | Whisper |
| Unsure which model to install | Start with Whisper Base; Auto does not download models |

Performance depends on the hardware, recording and engine. A short test does not guarantee large-batch performance; universal benchmarks have not been published.

## Updates

1. Open About and check for updates, or visit [Releases](https://github.com/zeter1/ZeTer-Video-Translator/releases).
2. Select the latest stable release on the Releases page and download the EXE and SHA-256 file from Assets. In PowerShell, from the download folder:

~~~powershell
Get-FileHash .\ZeTer-Video-Translator.exe -Algorithm SHA256
~~~

Compare the calculated hash with the published SHA-256 file.

3. Finish active jobs and close the app. Back up the old EXE and data.
4. Replace only the EXE; keep models, settings, translations, caches and working files. Do not delete the entire application folder.
5. Launch the new version and check your tasks and models.

Models are normally kept separately in ~/.video_translator_models; data locations depend on configuration and write permissions. See [runtime data](docs/RUNTIME_DATA.md). Update notifications do not install the EXE automatically. Windows SmartScreen may warn about an unsigned executable; verify its origin and checksum before launching.

## Privacy

Recognition and local voices run on the PC. Manual external AI translation sends the exported text to your chosen provider; online voices send text to the narration provider. Review confidential recordings, tasks and diagnostics before sharing. The complete workflow is not fully offline.

[Security and privacy](SECURITY.md)

## Diagnostics and recovery

First identify the stage where processing stopped. Progress may remain unchanged while a model loads or a long segment is processed; a static percentage alone does not prove a freeze.

| Symptom | Check | Next action |
|---|---|---|
| Recognition appears slow | Tasks, recent log entries, CPU/GPU activity, memory and disk | If progress continues, avoid interrupting; after an error, try a lighter installed model |
| AI returned text rather than a file | Instructions inside the exported task | Request the expected ZIP/JSON; for Qwen, use clipboard JSON import if available |
| Import rejected | Is this the matching task response? Are identifiers intact? | Export missing parts again; do not edit service identifiers |
| Translation exists but no MP4 | Completeness, Russian target language, voice and assembly state | Review translation and select “Озвучить и собрать” (Narrate and assemble) |
| Assembly or saving failed | Free space, output folder access and logs | Keep runtime data; check whether retry is available |
| Saved text is missing after restart | Active jobs, history, hidden records and runtime location | Preserve caches and checkpoints; check recovery options |

**If the problem persists:** record the app version, failing stage, model name, video duration, available disk space and relevant recent log lines. Remove private data and report through [Issues](https://github.com/zeter1/ZeTer-Video-Translator/issues/new/choose). Do not publish private source files or task text.

### Where files are stored

| Data | Location / purpose |
|---|---|
| Source videos | Your selected files; the original is not replaced |
| Completed MP4s and optional SRTs | Your selected output folder |
| Models | Usually `%USERPROFILE%\.video_translator_models` |
| Translations and checkpoints | `translated_texts/` in the runtime data root |
| Narration cache | `tts_cache/` in the runtime data root |
| Logs | `logs/` and `Логи проблем/` in the runtime data root |

When the EXE folder is writable, runtime data may be stored alongside the app. A protected installation uses the per-user `%LOCALAPPDATA%\VideoTranslatorPRO` location; overrides are possible. Models use a separate store. Do not delete these directories to troubleshoot or update without backing them up.

A file ending in `.partial.mp4` is not a confirmed final result. If saving fails, check logs and the [runtime recovery description](docs/RUNTIME_DATA.md).

[Recovery details](docs/RESTART_RECOVERY.md) · [Updating the EXE](#updates) · [Back to top](#what-you-will-get)

## Glossary

| Term | Plain-language explanation |
|---|---|
| ASR | Speech recognition: turns source audio into text |
| Whisper / TinyASR | Speech recognition engines |
| TTS | Text-to-speech: converts translated text into narration |
| Silero / Piper | Local speech synthesis options |
| Edge TTS | Online speech synthesis |
| Pause Sync | Aligns translated narration and video, holding a frame if needed |
| ZIP / MD / JSON | Task archive, text instructions and structured response, respectively |
| SRT | Subtitle text file with timestamps |
| Checkpoint | Saved stage result usable for recovery under compatible conditions |

## FAQ

**Can I create subtitles without narration?** Yes. Choose original audio with subtitles, then select burned-in text, a selectable MP4 track or a separate SRT. [See instructions](#creating-subtitles).

**Do I need to upload my original video to ChatGPT or Qwen?** No. In the described workflow, you submit the exported text task; the video itself is processed locally.

**Can I use the application entirely offline?** Local recognition and voices can work with installed models, but manual translation through an external online service requires access to that service.

**Why might the finished MP4 be longer than the original?** Pause Sync may hold the video to avoid cutting off translated narration.

**How can I improve translation quality for technical videos?** Supply terminology before exporting, then review names, commands, numbers and units in the editor after importing.

**Do I need an API key?** The manual external AI file-exchange workflow does not require configuring an API key inside the app. Access conditions for the external service depend on its provider.

**What if the AI returns an incomplete translation?** Retry missing parts following the exported instructions and preserve the identifiers. The app checks response completeness and format.

**Do I have to reinstall models after updating?** Normally not if you preserve the model store and configuration.

**Can I translate long videos?** Tasks are split into parts; resource usage and service limits depend on length and model. Start with a short sample.

**What if a job fails?** Keep recovery data. See [support](SUPPORT.md) or [open an issue](https://github.com/zeter1/ZeTer-Video-Translator/issues/new/choose) with version, failing stage and sanitized logs.

## Known limitations

- Narration in the current interface is limited to Russian.
- External translation is manual; limits, availability and usage terms depend on the service.
- Automatic structural validation does not guarantee semantic translation accuracy.
- MP4 duration may change because of Pause Sync.
- Recovery depends on saved data and compatible checkpoints.
- Check rights to source materials and the terms of models, voices and external services before commercial use.

[Suggest an improvement or report a bug](https://github.com/zeter1/ZeTer-Video-Translator/issues/new/choose)

## Development and verification

<details>
<summary>Source setup, architecture and tests</summary>

Install Python 3.10–3.13 (CI uses 3.12), clone the repository and prepare dependencies:

~~~powershell
git clone https://github.com/zeter1/ZeTer-Video-Translator.git
cd ZeTer-Video-Translator
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install -r requirements-optional-ai.txt
python video_translator.py
~~~

Windows helper scripts Установить_зависимости.bat and Запустить.bat are also available. Prepare FFmpeg/FFprobe as described in the [build guide](docs/WINDOWS_BUILD.md). Models are not bundled in the EXE.

~~~text
video_translator.py    # launcher and compatibility
videotranslator/       # recognition, UI, TTS, media, recovery
tests/                 # regression tests
tools/                 # build and diagnostics
docs/                  # documentation
~~~

~~~powershell
python tools/verify_project.py
~~~

[Architecture](docs/ARCHITECTURE.md) · [Verification](docs/VERIFICATION.md) · [GitHub Actions](https://github.com/zeter1/ZeTer-Video-Translator/actions) · [Windows build](docs/WINDOWS_BUILD.md)

Automated checks do not replace a real Windows end-to-end run with installed models, long videos and external services.
</details>

## Other ZeTer projects

| Project | Purpose |
|---|---|
| [ZeTer Video Downloader](https://github.com/zeter1/ZeTer-Video-Downloader) | Video downloads |
| [ZeTer Media Converter](https://github.com/zeter1/ZeTer-Media-Converter) | Video and audio conversion |
| [ZeTer Screen Recorder](https://github.com/zeter1/zeter-screen-recorder) | Screen recording |
| [ZeTer Voice](https://github.com/zeter1/ZeTer-Voice) | Voice tools |
| [ZeTer VoiceFlow](https://github.com/zeter1/ZeTer-VoiceFlow) | Voice utilities |

## Author and license

**Dmitry Kolesnichenko** develops Windows applications and web services. This repository is published as a portfolio project for architecture study and source viewing; no separate open-source license is provided. Third-party components have their own terms.

- [Website](https://dkoles.com)
- [GitHub](https://github.com/zeter1)
- [Development services](https://dkoles.com/news/razrabotka_sajtov_programm_i_servisov_pod_vashi_zadachi/2026-11-11-101)
- [Contact](https://dkoles.com/news/dmitrij_kolesnichenko_obo_mne/2026-07-30-21#about-contact)
- `zeter11@gmail.com`

If the application is useful to you, consider starring the repository or suggesting an improvement through Issues.
