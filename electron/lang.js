// The few sentences that Windows dialogs and the start screen show, in the language chosen in the app.
"use strict";
const { app } = require("electron"), fs = require("node:fs"), path = require("node:path");
const PL = {
  "Starting…": "Uruchamiam…",
  "Finishing the update. This takes up to a minute…": "Kończę aktualizację. Potrwa to do minuty…",
  "Some program files are missing. Install the app again.": "Brakuje części plików programu. Zainstaluj aplikację ponownie.",
  "The studio could not start": "Studio nie mogło się uruchomić",
  "Your voices and recordings are not affected.": "Twoje głosy i nagrania są bezpieczne.",
  "Try again": "Spróbuj ponownie", "Show log": "Pokaż dziennik", "Close": "Zamknij", "Keep working": "Pracuj dalej",
  "Undo": "Cofnij", "Redo": "Ponów", "Cut": "Wytnij", "Copy": "Kopiuj", "Paste": "Wklej", "Select all": "Zaznacz wszystko",
  "Close the studio now?": "Zamknąć teraz studio?",
  "The studio backend took longer than 60 seconds to start.": "Silnik aplikacji uruchamiał się dłużej niż 60 sekund.",
  "The studio backend stopped several times in a row.": "Silnik aplikacji zatrzymał się kilka razy z rzędu.",
};
const file = () => path.join(app.getPath("userData"), "language");
let lang = null;
const current = () => {
  if (!lang) { try { lang = fs.readFileSync(file(), "utf8").trim(); } catch { /* not chosen yet */ } }
  return lang === "pl" || lang === "en" ? lang : /^pl/i.test(app.getPreferredSystemLanguages()[0] ?? "") ? "pl" : "en";
};
/** Called by the page whenever its language is set, so the next start already speaks it. */
const remember = l => { if ((l === "pl" || l === "en") && l !== lang) { lang = l; try { fs.writeFileSync(file(), l); } catch { /* not important */ } } };
module.exports = { tr: s => current() === "pl" ? PL[s] ?? s : s, current, remember, system: () => app.getPreferredSystemLanguages()[0] ?? "en" };
