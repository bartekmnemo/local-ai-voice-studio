# Local AI Voice Studio

A Windows desktop app that designs, clones and performs voices on your own computer. It works offline once a speech engine and at least one model are installed.

**New here?** Read the [short guide](docs/guide.en.md) or the [Polish version](docs/guide.pl.md).

![Text to speech](docs/img/speech.en.png)

## Install

1. Download `Local-AI-Voice-Studio-Setup-<version>.exe` from the Releases page, run it and choose a folder. No administrator rights are needed.
2. The installer is not code-signed, so Windows SmartScreen may show a warning. Choose **More info**, then **Run anyway**, if you trust its source.
3. Start the app and choose a data folder. Voices, recordings, models and settings are kept there.
4. Press **Download and install all**. It gets the speech engine, FFmpeg and the two Qwen3-TTS models, about 6.5 GB, and shows every size, source and licence first. If you already have models, choose **Find models automatically** or **Choose a models folder** instead. Drama 3 can be added later under **Choose the parts yourself** or on the **Models** page.

The app is in English and Polish. It follows the Windows language, and you can change it on the first screen or in **Settings**. This does not limit which language your voices speak.

You need Windows 10 or 11, 64-bit. An NVIDIA GPU is strongly recommended.

| Component | Size | Needed for | GPU memory |
|---|---|---|---|
| audio.cpp engine (CUDA) | 0.9 GB | Everything | |
| FFmpeg | 0.1 GB | Importing, editing and exporting | |
| Qwen3-TTS VoiceDesign, 8-bit | 2.8 GB | Creating voices from a description | about 3 GB |
| Qwen3-TTS Base, 8-bit | 2.7 GB | Fast cloning, 10 languages | about 3 GB |
| Fish Audio Drama 3, Q4 | 24.6 GB | Expressive speech, many languages, scenes | about 13.4 GB, plus about 24 GB of RAM |
| Qwen3-TTS CustomVoice, 8-bit | 2.8 GB | Nine preset speakers (optional) | about 3 GB |
| Whisper and faster-whisper | from 0.7 GB | Draft transcripts (optional) | runs on the CPU |

## What each model can do

- **VoiceDesign** makes a new voice from text. The same description can give a different speaker with each seed. Save a take, then clone from it to keep that speaker.
- **Base** clones a voice. It accepts no emotion input, but it follows the recording it hears: choose a whispering or excited clip as the **Mood** and it speaks that way.
- **Drama 3** follows free-form directions such as `[whispering]` and needs an exact transcript of the reference. It performs native multi-speaker scenes.
- **CustomVoice** uses official preset speakers with style instructions.

**Full script** records a whole script line by line. It reads pasted text, Word, Excel, CSV and text files, gives each character a voice, and records only the lines that are new or changed. You can save all lines at once, named by line ID or by number and character. Lines can have a set length for dubbing, typed in or read from time columns or subtitles (SRT, VTT). The app then changes the pace within the limit you choose, keeps the pitch, and tells you which lines are still too long.

**Audiobook** loads an EPUB, Word or text file, finds the chapters and records them with a narrator and, if you like, separate voices for the characters. You can stop at any time and continue another day. The result is an M4B file with chapters and a cover, or an MP3 or WAV file for each chapter. Books protected against copying (DRM) cannot be opened.

**Audio editor** is a timeline with tracks: cut, move, copy and blend clips, add music and effects, and set volumes and pauses. It opens from a recording, a dialogue, a script or a book chapter. Recordings are never changed.

**Subtitles** (SRT) can be saved with any recording, dialogue or script. The app knows the words already, so it needs no speech recognition: it splits the text into short subtitles and matches them to the pauses in the recording.

**Fixing one word** needs no speech recognition. The same voice says the words before and after the spot, these two helpers are matched to the recording by sound, and the new word is joined where both versions sound alike. The code is in `backend/lavs/splice.py`.

Every tag on the **Emotions and sounds** tab is marked as an official native tag, an official instruction, processing done by this app, experimental, or unsupported.

## Design decisions

- **One native engine instead of PyTorch.** The official Drama 3 code needs 48 GB of VRAM on Linux or WSL. [audio.cpp](https://github.com/0xShug0/audio.cpp) runs both model families natively on Windows from GGUF files, and Drama 3 fits a 16 GB card by keeping part of the model in RAM. This port is not made by Qwen or Fish Audio, and its Drama 3 support is experimental.
- **Isolation.** The window (Electron), the backend (its own bundled Python) and the engine are separate processes. The backend listens only on 127.0.0.1, on a random port, with a new random token each time. If a process fails, the others recover.
- **No hidden traffic.** The app goes online only when you open a download dialog that needs a file list, start a download, or check for engine updates. The only automatic request asks GitHub twice a day whether a new version of the app exists. It carries no personal data, and you can turn it off during setup or in **Settings**. The window itself is blocked from every address except the local backend.

## Known limits

- The engine cannot pause inside one generation. The queue pauses between jobs.
- No speaker-similarity score is shown, because no local verification model is included.
- Qwen3-TTS does not support Polish. Use Drama 3 for it.
- Seeds repeat exactly only with the same model file and the same performance settings.

## Updates

When a new version is published, a button appears at the top of the window. Nothing is downloaded or installed until you click. The file is checked against its published SHA-512 checksum, your library is backed up, and the app restarts by itself. Your data folder is not touched. Version 1.0.0 has no updater, so install the first newer version over it by hand.

## Data and removal

`%APPDATA%\Local AI Voice Studio` holds only the location of your data folder and window settings. Everything else is in the data folder you chose. Single folders can be moved to other drives in **Models > Storage**. Uninstalling the app leaves all of this in place.

**Settings > Move to another computer** saves voices, recordings, books, scripts and projects to one file and adds them on the other computer. Nothing there is deleted, and if something exists on both computers, the version changed last is kept. Speech models are not in the file.

## Command-line options

- `--data-root=D:\Folder` uses another data folder for this run.
- `--safe-mode` starts with the queue paused and without GPU drawing in the window.

## Development

```powershell
cd frontend; npm install; cd ..\electron; npm install; cd ..
uv venv backend\.venv --python 3.12
uv pip install --python backend\.venv\Scripts\python.exe -r backend\requirements.txt pytest httpx
cd backend; .venv\Scripts\python -m pytest; cd ..
backend\.venv\Scripts\python scripts\dev.py      # backend and interface in a browser
backend\.venv\Scripts\python scripts\build.py --version 2.0.0    # installer in dist\
```

To start the desktop window without building it, first run `node node_modules\electron\install.js` once in `electron/`, then `npm start`.

### Publishing a version

1. Describe the changes in `CHANGELOG.md`.
2. Run `scripts\build.py --version X.Y.Z`. The first time, add `--repo OWNER/NAME`, so that the app knows where to look for updates.
3. Create a GitHub release with the tag `vX.Y.Z` and upload all three files: the installer, its `.blockmap` and `latest.yml`. Do not rename them. The repository must be public, and the release must not be a draft or a pre-release.

The release description is shown in the app under **What's new**.

### Source layout

- `backend/lavs`: FastAPI backend, job queue, SQLite library, engine control, audio processing
- `frontend/src`: React interface. The English text is the key, and `pl.ts` holds the Polish version. `scripts/check_i18n.py` lists sentences that have none
- `electron`: desktop window

Licences are listed in [THIRD_PARTY.md](THIRD_PARTY.md).
