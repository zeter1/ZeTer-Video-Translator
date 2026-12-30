<p align="center"><img src="docs/readme/banner.svg" alt="ZeTer Video Translator — Windows video translation and dubbing" width="100%"></p>

<p align="center"><a href="README.md">Русский</a> · English</p>

<p align="center">
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/releases/latest"><img alt="Latest release tag" src="https://img.shields.io/github/v/release/zeter1/ZeTer-Video-Translator?display_name=tag&amp;style=flat-square"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/actions/workflows/python-check.yml"><img alt="Python checks" src="https://img.shields.io/github/actions/workflow/status/zeter1/ZeTer-Video-Translator/python-check.yml?branch=main&amp;style=flat-square&amp;label=checks"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/releases"><img alt="Downloads" src="https://img.shields.io/github/downloads/zeter1/ZeTer-Video-Translator/total?style=flat-square"></a>
  <a href="https://github.com/zeter1/ZeTer-Video-Translator/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/zeter1/ZeTer-Video-Translator?style=flat-square"></a>
  <img alt="Windows x64" src="https://img.shields.io/badge/Windows-x64-0078D4?style=flat-square">
</p>

<h1 align="center">ZeTer Video Translator</h1>
<p align="center"><strong>Watch videos in your language — with translated narration and subtitles.</strong></p>
<p align="center"><a href="https://github.com/zeter1/ZeTer-Video-Translator/releases/latest"><img alt="Download for Windows" src="https://img.shields.io/badge/Windows-Download_EXE-167D56?style=for-the-badge&amp;logo=windows&amp;logoColor=white"></a></p>
<p align="center"><a href="https://github.com/zeter1/ZeTer-Video-Translator/releases/latest/download/ZeTer-Video-Translator.exe">Direct EXE download</a> · <a href="https://github.com/zeter1/ZeTer-Video-Translator/releases/latest/download/ZeTer-Video-Translator.sha256.txt">SHA-256</a> · <a href="CHANGELOG.md">Changelog</a> · <a href="https://dkoles.com">Author website</a> · <a href="https://dkoles.com/news/razrabotka_sajtov_programm_i_servisov_pod_vashi_zadachi/2026-11-11-101">Development services</a></p>

ZeTer Video Translator is a Windows application that turns local recordings into MP4 files with translated narration. Speech recognition runs on your PC, text translation takes place in an external AI service of your choice, and the application handles narration and video assembly. Use it for tutorials, courses, lectures, interviews and technical demonstrations.

> **Current workflow:** the new user-facing workflow does not require a built-in machine translation engine. You manually send the exported task to ChatGPT, Codex or Qwen and import the response. Access to or a subscription for external services is not included in the EXE.

[Features](#features) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Updates](#updates) · [Models and requirements](#models-and-requirements) · [FAQ](#faq)

## Features

| Feature | What it offers |
|---|---|
| 🎙️ Speech recognition | Whisper or TinyASR; manual selection or automatic selection based on CPU, RAM, VRAM, CUDA and installed models |
| 🧠 External AI translation | ChatGPT / Codex / Qwen, target language selection, split tasks for long recordings |
| 📦 File exchange | ZIP export for ChatGPT/Codex, ZIP/JSON import with structure, ID and completeness checks; a separate Qwen profile |
| 🔊 Narration | Local Silero and Piper voices; online Microsoft Edge TTS voices with separate consent |
| 🎬 Pause Sync | Aligns translated narration with on-screen activity |
| 📝 Subtitles | Source and translated SRT files in the applicable assembly workflow |
| 📁 Queue and history | Multiple videos, progress tracking, persistent translations and compatible checkpoint recovery |
| 🔄 Updates | Stable-release checks and notifications; users replace the EXE themselves |

## How it works

~~~mermaid
flowchart TD
    A["1. Add video"] --> B["2. Choose settings and ASR model"]
    B --> C["3. Local speech recognition"]
    C --> D["4. Export ZIP / MD task"]
    D --> E["5. ChatGPT / Codex / Qwen: translate text"]
    E --> F["6. Import ZIP / JSON and validate"]
    F --> G["7. Generate narration"]
    G --> H["8. FFmpeg + Pause Sync"]
    H --> I["Final MP4 and subtitles"]
~~~

### Why Pause Sync?

A translated sentence may be longer than the original. Simply replacing the audio can cause explanations to lag behind the screen. Pause Sync uses natural pauses first, then limited speech acceleration and, when needed, temporarily freezes the video until narration finishes. The output duration may change.

## Quick start

**1. Download and launch.** Open the [latest stable release](https://github.com/zeter1/ZeTer-Video-Translator/releases/latest), download the EXE, save it in a separate writable folder and launch it. The published build does not require a separate Python or FFmpeg installation; models are downloaded separately. If WebView2 is unavailable, the classic interface may open.

**2. Prepare models.** In Models, install a suitable recognition model and a local voice. Automatic model selection uses installed models and does not download them without your action.

**3. Add a video.** Choose input files, an output folder, target language, voice, audio settings and recognition model. Start speech recognition and follow progress in Tasks.

**4. Translate text with AI.** In the AI translation list, select a video and service profile.

| Service | Export from the app | Import into the app |
|---|---|---|
| [ChatGPT](https://chatgpt.com/) / Codex | ZIP with START_HERE.md and tasks | ZIP with completed JSON files (or supported JSON) |
| [Qwen](https://chat.qwen.ai/) | MD or ZIP with task parts | JSON responses following the profile instructions |

For ChatGPT/Codex, upload the archive to a conversation and ask the service to follow the enclosed instructions. If the task exceeds service limits, process parts separately while preserving their identifiers. Do not edit metadata fields. For Qwen, follow the instructions in each task. External service limits change; export profiles cannot guarantee that every response fits into a single conversation.

**5. Import and review.** Load the returned ZIP/JSON, check completeness and confirm the translation before assembly.

**6. Get your video.** Start narration and assembly; open the output folder when the job succeeds. A short sample is a good first test.

## Interface

<details>
<summary>Historical interface screenshots (before the external translation workflow update)</summary>

| Main window | Editor |
|---|---|
| [![Main window](docs/screenshots/home.png)](docs/screenshots/home.png) | [![Editor](docs/screenshots/editor.png)](docs/screenshots/editor.png) |
| Voices | Light theme |
| [![Voices](docs/screenshots/voices.png)](docs/screenshots/voices.png) | [![Light theme](docs/screenshots/light.png)](docs/screenshots/light.png) |

These screenshots are retained for reference and may not reflect the current interface. Follow the quick-start instructions above for the current workflow.
</details>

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

## Updates

1. Open About and check for updates, or visit [Releases](https://github.com/zeter1/ZeTer-Video-Translator/releases/latest).
2. Download the new EXE and SHA-256 file. In PowerShell, from the download folder:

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

## FAQ

**Do I need an API key?** The manual external AI file-exchange workflow does not require configuring an API key inside the app. Access conditions for the external service depend on its provider.

**What if the AI returns an incomplete translation?** Retry missing parts following the exported instructions and preserve the identifiers. The app checks response completeness and format.

**Do I have to reinstall models after updating?** Normally not if you preserve the model store and configuration.

**Can I translate long videos?** Tasks are split into parts; resource usage and service limits depend on length and model. Start with a short sample.

**What if a job fails?** Keep recovery data. See [support](SUPPORT.md) or [open an issue](https://github.com/zeter1/ZeTer-Video-Translator/issues/new/choose) with version, failing stage and sanitized logs.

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

[Website](https://dkoles.com) · [GitHub](https://github.com/zeter1) · [Development services](https://dkoles.com/news/razrabotka_sajtov_programm_i_servisov_pod_vashi_zadachi/2026-11-11-101) · [Contact](https://dkoles.com/news/dmitrij_kolesnichenko_obo_mne/2026-07-30-21#about-contact)

If the application is useful to you, consider starring the repository or suggesting an improvement through Issues.
