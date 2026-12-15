# LocalAI na drugim komputerze

Wymagany jest Mac z procesorem Apple Silicon i co najmniej 16 GB RAM.
Jeśli zadanie ma wykonać agent (np. Claude Code), otwórz go w folderze repo i
napisz: „Zainstaluj LocalAI według `docs/drugi-komputer.md`, a skróty według
`clients/karabiner/AGENT.md`”. Uprawnienia i hasła i tak podajesz Ty.

## 1. Przenieś repo

Wybierz jeden sposób.

**Przez GitHuba** (repo prywatne). Na obecnym komputerze:

```bash
gh repo create localai --private --source=. --remote=origin --push
```

Na drugim:

```bash
gh repo clone localai ~/projects/localai
```

**Jednym plikiem** (AirDrop, pendrive). Na obecnym komputerze:

```bash
git bundle create ~/Desktop/localai.bundle main
```

Na drugim:

```bash
git clone -b main ~/Downloads/localai.bundle ~/projects/localai
```

Nie kopiuj całego folderu: `.venv` ma w sobie ścieżki z pierwszego komputera.
Ścieżka do repo nie może zawierać spacji.

## 2. Zainstaluj LocalAI

Wykonaj kroki 0–5 z [Quick start](../README.md#quick-start), bez `git clone`:
Homebrew, oMLX z modelem Gemma (~4 GB), `make install`, config i
`make models`. `make doctor` zgłosi na tym etapie, że serwer i aplikacja nie
działają. Uruchamia je dopiero:

```bash
scripts/install.sh
```

Pierwszy start pobiera Whispera (~1,6 GB), więc może potrwać kilka minut.

**Konfiguracja.** Przykładowy plik ma `profile: small`, czyli wersję na 16 GB.
W `~/.config/localai/config.yaml` ustaw `whisper_language: "pl"`, jeśli
dyktujesz głównie po polsku. Nie kopiuj configu z mocniejszego komputera bez
zmian, bo wskazuje większe modele i foldery, których tu nie ma.

**Czego nie ma w repo:** Twojego `config.yaml`, własnych skilli z
`~/.localai/skills/` i vaultów. Skopiuj je osobno, jeśli są potrzebne.

**Klucz Anthropic (opcjonalny).** Używają go tylko skille w chmurze, np. `ask`
i `reply`. Polecenie zapyta o klucz i zapisze go w pęku kluczy:

```bash
security add-generic-password -a "$(id -un)" -s ANTHROPIC_API_KEY -w
```

## 3. Nadaj uprawnienia LocalAI

Ustawienia systemowe → Prywatność i ochrona:

- **Mikrofon → LocalAI**: macOS zapyta sam przy pierwszym użyciu.
- **Dostępność → LocalAI**: ikona w pasku menu → **Enable Selection Access…**,
  potem włącz przełącznik i zrestartuj obie części:

```bash
launchctl kickstart -k gui/$(id -u)/com.localai.server
```

```bash
launchctl kickstart -k gui/$(id -u)/com.localai.menubar
```

## 4. Skonfiguruj Karabinera

```bash
brew install --cask karabiner-elements ghostty
```

Otwórz Karabiner-Elements i zatwierdź wszystko, o co poprosi: rozszerzenie
sterownika, monitorowanie wejścia i działanie w tle. Potem w folderze repo:

```bash
clients/karabiner/install.py
```

Skrypt robi kopię `karabiner.json`, dodaje reguły i nie rusza innych. Można go
uruchamiać wielokrotnie. Przydatne opcje:

| Opcja | Kiedy |
|---|---|
| `--no-mouse` | nie masz tu myszy ELECOM EX-G |
| `--no-right-cmd` | prawy Cmd ma zostać zwykłym Cmd |
| `--no-caps` | Caps Lock ma zostać Caps Lockiem |
| `--editor com.microsoft.VSCode` | Caps + E ma otwierać inny edytor niż PyCharm |
| `--terminal com.apple.Terminal` | Caps + T ma otwierać inny terminal niż Ghostty |

Caps + V działa tylko z Ghostty.

## 5. Sprawdź

| Klawisz | Co powinno się stać |
|---|---|
| Prawy Cmd (przytrzymaj i mów) | po puszczeniu tekst pojawia się przy kursorze |
| Caps (stuknięty) | Escape |
| Caps + G / B / K na zaznaczonym tekście | panel w prawym górnym rogu: popraw tekst / wyjaśnij błąd / commit message; wynik w schowku |
| Caps + 1 / 2 / 3, potem Cmd+V | prompt `review` / `plan` / `debug` |
| Caps + M | Shift+Tab |
| Caps + C / T / E | Claude / terminal / edytor |
| Caps + V ze ścieżką pliku w schowku | plik w vimie, w nowym oknie Ghostty |

## Gdy coś nie działa

- **Nic się nie dzieje po żadnym klawiszu:** Karabiner nie ma uprawnień.
  Otwórz go, pokaże czego brakuje.
- **Caps działa, dyktowanie nie:** `make doctor`, a potem
  `grep '\[buttons\]' /tmp/localai-app.log | tail -1`. Ma być
  `installed (swallowing)`. Inny wynik oznacza brak Dostępności z kroku 3.
- **Panel mówi „nie udało się”:** nie działa serwer LocalAI albo oMLX.
  `make doctor` wskaże który.
- **Chcesz cofnąć reguły:** skopiuj najnowszy
  `~/.config/karabiner/karabiner.json.bak-…` na `karabiner.json`.
