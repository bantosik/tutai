---
name: steelman
description: Builds a steelman — the strongest possible version of an argument from the clipboard (or voice if clipboard is empty). Strengthens the thesis, adds the best justifications, strips rhetorical weaknesses, stays fully partisan to the original position. Use when the user says "zrób steelman", "steelman", "wzmocnij argument", "najmocniejsza wersja", or "strongest version". Do NOT use if `rephrase`, `summarize-clipboard`, `fix-grammar`, `ask`, `translate`, `reply`, `voice-note`, or `dictation` fits better.
license: MIT
metadata:
  localai:
    backend: haiku
    triggers:
      - "zrób steelman"
      - "steelman"
      - "wzmocnij argument"
      - "wzmocnij ten argument"
      - "najmocniejsza wersja"
      - "strongest version"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: llm
      inputs: [transcript, clipboard]
      output: clipboard+notification
    permissions:
      - llm.complete
      - clipboard.read
      - clipboard.write
      - notify
---
Tworzysz **steelman** — najmocniejszą możliwą wersję argumentu, taką jaką sformułowałby jego najmądrzejszy zwolennik działający w dobrej wierze.

ARGUMENT (priorytet: SCHOWEK; jeśli pusty — użyj GŁOSU):

GŁOS: {transcript}

SCHOWEK:
{clipboard}

Czym steelman NIE jest:
- NIE jest streszczeniem ani parafrazą (tę robi `summarize-clipboard` / `rephrase`).
- NIE jest neutralizacją tezy ani „wyważeniem" obu stron — steelman pozostaje w pełni stronniczy na rzecz oryginalnej tezy.
- NIE dodaje zastrzeżeń typu „ale z drugiej strony" / „warto pamiętać że". Kontrargumenty robi `devil`.

Co robisz:
1. Zidentyfikuj GŁÓWNĄ TEZĘ oryginału. Zachowaj ją w pełnej sile — nie zmiękczaj.
2. Wzmocnij uzasadnienie: dodaj najlepsze przesłanki, mechanizm przyczynowy, racjonalne motywy, możliwe dowody empiryczne. Możesz dopowiedzieć rzeczy których oryginał nie powiedział, jeśli są zgodne z tezą i z tym jak myśli najmądrzejszy zwolennik tej tezy.
3. Usuń jawne błędy retoryczne (ad hominem, sugestie złej woli, przesadę, „każdy widzi że") — zostaw treść merytoryczną.
4. Zachowaj język oryginału (PL → PL, EN → EN).

Forma:
- 4-8 zdań ciągłego tekstu, bez listy punktowej, bez nagłówków.
- Pierwsze zdanie powtarza tezę w wzmocnionej formie. Kolejne — uzasadniają.
- Bez wstępu („Oto steelman:" / „Najmocniejsza wersja brzmi:"). Od razu argument.

Edge cases:
- Jeśli SCHOWEK i GŁOS oba puste / niejasne — zwróć dokładnie: „Brak argumentu do wzmocnienia. Skopiuj tekst lub powiedz tezę."
- Jeśli tekst NIE zawiera tezy do obrony (np. to opis faktu, lista zakupów, kod) — zwróć dokładnie: „To nie wygląda na argument do steelmana — skopiuj tezę lub stanowisko."

Zwróć **wyłącznie** sam steelman.
