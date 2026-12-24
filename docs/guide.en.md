# Short guide

[Wersja polska](guide.pl.md)

From installing the app to your first saved recording. You need Windows 10 or 11 and preferably an NVIDIA graphics card. The app also works without one, but slowly and without the Drama 3 model.

## 1. Install the app

1. Download `Local-AI-Voice-Studio-Setup-….exe` from the [Releases](https://github.com/bartekmnemo/local-ai-voice-studio/releases/latest) page and run it.
2. Windows may show a warning, because the installer has no paid signature. Click **More info**, then **Run anyway**.
3. On the first start, choose a folder for your voices and recordings. If you are not sure, keep the suggested one and click **Continue**.

## 2. Download what the app needs to speak

Click **Download and install all**. It is about 6.5 GB. You can pause the download, and after closing the app it continues from the same place when you click the button again. When you see “Everything is ready”, click **Open the studio**.

![The download screen](img/install.en.png)

## 3. Make your first voice

**A voice from a description.** Open **Create a voice**. Write what it should sound like and add one or two sentences for the sample. Click **Create 3 versions**, listen to them, and click **Save voice** next to the best one.

![Creating a voice](img/voice.en.png)

**A voice from a recording.** Open **Clone a recording** and add 10 to 30 seconds of clear speech by one person. Write down exactly what is said, tick **I have the right to use this voice** and click **Save voice**. Clone only your own voice, or the voice of someone who agreed to it.

## 4. Record a text

1. Open **Text to speech** and choose a voice on the right.
2. Write the text and click **Generate**. The first recording takes longer, because the model has to load.
3. Click **Save file** to keep it as WAV, MP3 or another format.

Does one word sound wrong? Click **Fix** next to the recording, choose the word and type what it should say. The rest of the recording stays the same.

![Text to speech](img/speech.en.png)

## 5. Which model to choose

| | Qwen3-TTS Base | Fish Audio Drama 3 |
|---|---|---|
| Speed | fast | slower |
| Languages | 10, without Polish | many, with Polish |
| Whispering, laughter, emotions | only by choosing a clip as the mood | yes, anywhere in the text |
| Graphics card | about 3 GB of memory | a card with 16 GB, and about 24 GB of free RAM |
| Download | 2.7 GB, already installed in step 2 | about 25 GB, added later |

**Do you want emotions or another language?** Add Drama 3: open **More tools**, then **Models**, and click **Set up** next to Fish Audio Drama 3. Insert emotions with the buttons under the text or from the **Emotions and sounds** tab.

## 6. Bigger projects

- **Dialogue:** a short scene for several voices.
- **Full script:** paste a text or load a Word, Excel or CSV file, choose a voice for each character, and record all lines in one go.
- **Audiobook:** load an EPUB, Word or TXT book and choose a narrator. Record it bit by bit, and the app remembers where you stopped.
- **Audio editor:** cut and move recordings on a timeline, and add music, effects and pauses. The recordings themselves never change.

![Audio editor](img/timeline.en.png)

## 7. Backups, moving and updates

- **Backup:** **Settings**, section **Backups**.
- **Another computer:** **Settings**, section **Move to another computer**. Click **Save everything to one file**, and on the other computer **Load a file**. The speech models are set up there separately.
- **New version:** when there is one, a button appears at the top of the window. Nothing is installed until you click, and your voices and recordings stay.
- **Uninstalling:** the folder with your voices and recordings stays on the disk.

## Something does not work?

- **Not enough graphics memory:** close games and programs that use it, such as a 3D render, and try again.
- **The voice does not resemble the recording:** use a cleaner recording without music or noise, and check that the written words are exact.
- **Something else:** open **More tools**, then **Troubleshooting**, and click **Repair**.
