# Krótka instrukcja

[English version](guide.en.md)

Od instalacji do pierwszego zapisanego nagrania. Potrzebujesz Windows 10 lub 11 i najlepiej karty graficznej NVIDIA. Bez niej aplikacja też działa, ale wolno i bez modelu Drama 3.

## 1. Zainstaluj aplikację

1. Pobierz plik `Local-AI-Voice-Studio-Setup-….exe` ze strony [Releases](https://github.com/bartekmnemo/local-ai-voice-studio/releases/latest) i uruchom go.
2. Windows może pokazać ostrzeżenie, bo instalator nie ma płatnego podpisu. Kliknij **Więcej informacji**, a potem **Uruchom mimo to**.
3. Przy pierwszym uruchomieniu wybierz folder na głosy i nagrania. Jeśli nie wiesz, co wybrać, zostaw proponowany i kliknij **Dalej**.

## 2. Pobierz to, co potrzebne do mówienia

Kliknij **Pobierz i zainstaluj wszystko**. To około 6,5 GB. Pobieranie możesz wstrzymać, a po zamknięciu aplikacji ruszy od miejsca przerwania, gdy klikniesz ten przycisk ponownie. Kiedy zobaczysz „Wszystko gotowe”, kliknij **Otwórz studio**.

![Ekran pobierania](img/install.pl.png)

## 3. Zrób swój pierwszy głos

**Głos z opisu.** Otwórz **Utwórz głos**. Napisz po angielsku, jak ma brzmieć, i wpisz jedno lub dwa zdania próbki. Kliknij **Utwórz 3 wersje**, posłuchaj ich i przy najlepszej kliknij **Zapisz głos**.

![Tworzenie głosu](img/voice.pl.png)

**Głos z nagrania.** Otwórz **Sklonuj nagranie** i dodaj od 10 do 30 sekund wyraźnej mowy jednej osoby. Przepisz dokładnie, co mówi, zaznacz **Mam prawo używać tego głosu** i kliknij **Zapisz głos**. Klonuj tylko swój głos albo głos osoby, która się na to zgodziła.

## 4. Nagraj tekst

1. Otwórz **Tekst na mowę** i wybierz głos po prawej.
2. Napisz tekst i kliknij **Generuj**. Pierwsze nagranie trwa dłużej, bo wczytuje się model.
3. Kliknij **Zapisz plik**, żeby zapisać je jako WAV, MP3 lub w innym formacie.

Jedno słowo brzmi źle? Kliknij **Popraw** przy nagraniu, wybierz to słowo i wpisz, jak ma być. Reszta nagrania się nie zmieni.

![Tekst na mowę](img/speech.pl.png)

## 5. Który model wybrać

| | Qwen3-TTS Base | Fish Audio Drama 3 |
|---|---|---|
| Szybkość | szybki | wolniejszy |
| Polski | nie | tak |
| Szept, śmiech, emocje | tylko przez wybór próbki jako nastroju | tak, w dowolnym miejscu tekstu |
| Karta graficzna | około 3 GB pamięci | karta z 16 GB pamięci i około 24 GB wolnej pamięci RAM |
| Pobieranie | 2,7 GB, już zainstalowany w kroku 2 | około 25 GB, do dodania później |

**Chcesz mówić po polsku albo grać emocjami?** Dodaj Drama 3: otwórz **Więcej narzędzi**, potem **Modele**, i kliknij **Zainstaluj** przy Fish Audio Drama 3. Emocje wstawisz przyciskami pod tekstem albo z zakładki **Emocje i dźwięki**.

## 6. Większe projekty

- **Dialog:** krótka scena na kilka głosów.
- **Scenariusz:** wklej tekst albo wczytaj plik Word, Excel lub CSV, wybierz głos dla każdej postaci i nagraj wszystkie kwestie naraz.
- **Audiobook:** wczytaj książkę EPUB, Word lub TXT i wybierz narratora. Nagrywaj po kawałku, aplikacja pamięta, gdzie skończono.
- **Edytor audio:** tnij i przesuwaj nagrania na osi czasu, dodawaj muzykę, efekty i pauzy. Same nagrania nigdy się nie zmieniają.

![Edytor audio](img/timeline.pl.png)

## 7. Kopie, przenoszenie i aktualizacje

- **Kopia zapasowa:** **Ustawienia**, część **Kopie zapasowe**.
- **Drugi komputer:** **Ustawienia**, część **Przenieś na inny komputer**. Kliknij **Zapisz wszystko do jednego pliku**, a na drugim komputerze **Wczytaj plik**. Modele mowy instaluje się tam osobno.
- **Nowa wersja:** gdy się pojawi, na górze okna zobaczysz przycisk. Nic nie instaluje się bez Twojego kliknięcia, a głosy i nagrania zostają.
- **Odinstalowanie:** folder z głosami i nagraniami zostaje na dysku.

## Coś nie działa?

- **Za mało pamięci karty:** zamknij gry i programy, które jej używają, na przykład render 3D, i spróbuj ponownie.
- **Głos nie jest podobny do nagrania:** użyj czystszego nagrania bez muzyki i szumu i sprawdź, czy zapis słów jest dokładny.
- **Coś innego:** otwórz **Więcej narzędzi**, potem **Pomoc i naprawa**, i kliknij **Napraw**.
