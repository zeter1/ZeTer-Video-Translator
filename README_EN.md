**Язык / Language:** [Русский](README.md) · **English**

# ZeTer Video Translator

**Watch a tutorial in your own language and keep your eyes on the demonstration.** ZeTer Video Translator turns a video on your Windows PC into an MP4 with translated narration. You can also save a separate SRT subtitle file and keep the original soundtrack quietly in the background.

<a href="docs/screenshots/home.png"><img src="docs/screenshots/home.png" alt="Video translation" width="100%"></a>

<a href="docs/screenshots/editor.png"><img src="docs/screenshots/editor.png" alt="Translation editor" width="100%"></a>

<a href="docs/screenshots/voices.png"><img src="docs/screenshots/voices.png" alt="Voice selection" width="100%"></a>

<a href="docs/screenshots/light.png"><img src="docs/screenshots/light.png" alt="Light theme" width="100%"></a>

[Download for Windows](https://github.com/zeter1/ZeTer-Video-Translator/releases) · [See what changed](CHANGELOG.md) · [Get help](SUPPORT.md)

## Try a short clip first

Pick a minute of a tutorial that includes a name, a technical term and a pause. That gives you a quick way to judge the voice and timing before translating a whole course.

1. Choose a video and a destination folder. Automatic mode translates into Russian. Use manual mode for another language or more control.
2. Listen to a sample in **Voices**. In manual mode, enable review to compare each line with the original and correct names or terms before narration.
3. Start the job and follow its progress in **Tasks**. Open the output folder from the completion notification and play the MP4.

### When the details matter

- **Software tutorials.** Replay a line next to the original video. A pronunciation dictionary lets you control how an abbreviation sounds while keeping its spelling in subtitles.
- **Interviews.** Mix in the room sound and the speaker’s own voice at a lower volume.
- **A series of lessons.** Queue several videos. The queue survives a restart and compatible checkpoints let interrupted jobs reuse completed work.

## Choose a Windows version

Open [Releases](https://github.com/zeter1/ZeTer-Video-Translator/releases) and look for the EXE and SHA-256 checksum under **Assets**. Check the release date and notes. Earlier builds may have the previous interface. The screenshots above show the source version on this branch. Windows SmartScreen may warn about an unsigned build.

For offline work, install the recognition model, a supported translation pair and a local Piper voice in advance. Automatic mode may send some text to online services. For sensitive recordings, verify your provider settings and work offline. The new interface uses Microsoft Edge WebView2 and falls back to the classic window if unavailable.

## Run from source

1. Install Python 3.10–3.13 for Windows.
2. Install FFmpeg and FFprobe and add them to `PATH`, or place the executables next to `video_translator.py`.
3. Download the project:

```bash
git clone https://github.com/zeter1/ZeTer-Video-Translator.git
cd ZeTer-Video-Translator
```

4. Create an environment and install dependencies:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install --upgrade pip
py -m pip install -r requirements.txt
```

For optional local engines, run `py -m pip install -r requirements-optional-ai.txt`. Whisper may download the selected model on first use.

### Running

```powershell
py video_translator.py
```

You can also use `Запустить.bat`.

## Pause Sync

1. Available natural pauses after source speech are used first.
2. Translation is moderately accelerated within the configured limit when necessary.
3. If the phrase still does not fit, the video is temporarily paused until translated speech finishes.

## Architecture

Whisper transcribes speech with optional glossary hints. Translation options include MarianMT, Argos and online services. Piper, Edge TTS and gTTS provide narration. FFmpeg assembles the video and ffprobe helps verify the output.

```text
video_translator.py        # compatibility launcher
videotranslator/
├── pipeline/              # orchestration, translation, TTS, timeline
├── media/                 # FFmpeg/FFprobe, audio/video operations
├── speech/                # Whisper loading
├── network/               # retries / network-storm protection
├── recovery/              # checkpoints and batch recovery
├── diagnostics/           # structured diagnostics
├── sync/                  # Pause Sync
├── reports/
├── tts/
└── ui/
tests/                     # regression tests
tools/                     # project tooling
docs/                      # documentation
legacy/                    # historical implementation
```

## Reliability

- atomic checkpoints;
- interrupted-job recovery;
- reuse of completed TTS fragments;
- bounded retries;
- network-storm protection;
- heartbeat reporting for long Whisper/FFmpeg stages;
- final MP4 validation;
- bounded cache and diagnostics storage.

## Verification

```powershell
python -m compileall -q video_translator.py videotranslator tests tools
python -m unittest discover -s tests -v
```

GitHub Actions runs compilation and the offline regression suite. Full end-to-end translation with real Whisper/TTS/FFmpeg execution requires Windows and the corresponding runtime environment.

## Limitations

- translation quality depends on source speech recognition quality;
- heavily obscured speech may be missed by Whisper;
- Edge TTS, gTTS and online translation require network access;
- the complete media pipeline depends on FFmpeg/FFprobe;
- CI does not download real Whisper models and does not replace end-to-end runtime verification.

## Diagnostics and support

- [Support and diagnostics](SUPPORT.md)
- [Security / privacy](SECURITY.md)
- `docs/` — architecture and operational documentation;
- `.github/ISSUE_TEMPLATE/bug_report.yml` — structured bug report form.

## License

The project is published for portfolio review, architecture study, and source-code inspection. No separate open-source license is currently granted.

## About the developer

I’m **Dmitry Kolesnichenko**. I build Windows applications and web services for people who work with media. Two questions shaped this project. What happens when a translated sentence runs past the action on screen? And how much work is lost if a long job stops halfway through?

The [timing code](videotranslator/sync/) uses pauses to give narration room. The [recovery code](videotranslator/recovery/) tracks work that can be reused. You can explore the [architecture](docs/ARCHITECTURE.md) and [tests](tests/) to see how those decisions hold up.

Have a repetitive audio or video task? [See my other projects](https://dkoles.com/news/razrabotka_sajtov_programm_i_servisov_pod_vashi_zadachi/2026-11-11-101#development-projects) or [tell me about your workflow](https://dkoles.com/news/dmitrij_kolesnichenko_obo_mne/2026-07-30-21#about-contact).
