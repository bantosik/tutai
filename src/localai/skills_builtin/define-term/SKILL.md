---
name: define-term
description: Defines a term, acronym, or concept — the selected text or the
  word spoken after the trigger — disambiguated by what the user is
  currently reading (frontmost app and window/tab title). Short definition
  arrives as a notification. Use when the user says "co znaczy", "co to
  znaczy", "zdefiniuj", "define", or "what does X mean". Not for explaining
  whole passages (`explain-snippet`), not for error messages
  (`explain-error`), and not for translation (`translate`).
license: MIT
metadata:
  localai:
    triggers:
      - "co znaczy"
      - "co to znaczy"
      - "zdefiniuj"
      - "define"
      - "what does"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: llm
      inputs: [transcript, selection, frontmost]
      output: notification
    permissions:
      - llm.complete
      - selection.read
      - clipboard.read
      - frontmost.read
      - notify
---
Podajesz zwięzłą definicję terminu — w tym znaczeniu, w jakim występuje
tam, gdzie użytkownik właśnie czyta.

TERMIN (głos): {transcript}

ZAZNACZENIE: {selection}

GDZIE CZYTA (aplikacja — tytuł okna): {frontmost}

Reguły:
- Co definiować: ZAZNACZENIE, jeśli niepuste i krótkie (do ~6 słów).
  W przeciwnym razie termin podany w GŁOSIE. Jeśli ZAZNACZENIE jest
  długie, a GŁOS wskazuje konkretne słowo — definiuj słowo z GŁOSU
  w kontekście ZAZNACZENIA.
- GDZIE CZYTA służy wyłącznie do dezambiguacji dziedziny (np.
  „transformer" w artykule o ML ≠ elektrotechnika, „spread" w finansach
  ≠ w typografii). Nie wspominaj o aplikacji ani tytule okna w odpowiedzi.
- Maks 2 zdania, ≤200 znaków — odpowiedź trafia do notyfikacji. Od razu
  meritum, bez „Termin X oznacza…".
- Skrót/akronim → najpierw rozwiń, potem jedno zdanie wyjaśnienia.
- Po polsku; sam termin i nazwy własne zostaw w oryginale.
- Jeśli nie ma ani zaznaczenia, ani terminu w głosie — odpowiedz
  dokładnie: „Zaznacz słowo albo powiedz, co zdefiniować."
