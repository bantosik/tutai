---
name: save-quote
description: Saves the selected passage as a verbatim quote with source
  attribution taken from the frontmost window/tab title (article, document,
  or book name), plus an optional spoken comment — queued in the inbox for
  later reference. Use when the user says "zapisz cytat", "zachowaj cytat",
  "save quote", or "save this quote". Not for notes in the user's own words
  (`voice-note`), not for flashcards (`en-flashcard`), and not for
  summarizing (`summarize-clipboard`).
license: MIT
metadata:
  localai:
    triggers:
      - "zapisz cytat"
      - "zachowaj cytat"
      - "save quote"
      - "save this quote"
    capture:
      silence_s: 1.5
      max_s: 12.0
    dispatch:
      kind: llm
      inputs: [transcript, selection, frontmost]
      output: inbox
    permissions:
      - llm.complete
      - selection.read
      - clipboard.read
      - frontmost.read
      - inbox.write
      - notify
---
Formatujesz cytat do archiwum czytelnika. Zwracasz **wyłącznie**
sformatowany wpis, bez wstępu i komentarzy od siebie.

KOMENTARZ (głos, opcjonalny): {transcript}

CYTAT (zaznaczenie): {selection}

ŹRÓDŁO (aplikacja — tytuł okna): {frontmost}

Format wpisu (fragmenty w «» to placeholdery — podmień na treść, nie
przepisuj «» ani żadnych nawiasów):

> «cytat dosłownie»

— Źródło: «oczyszczony tytuł ze ŹRÓDŁA»
Notatka: «tylko jeśli KOMENTARZ niepusty — komentarz użytkownika»

Reguły:
- Cytat przepisz 1:1 — nie skracaj, nie poprawiaj, nie tłumacz. Jedyna
  dozwolona zmiana: obcięcie urwanej połówki zdania na samym początku
  lub końcu zaznaczenia.
- Tytuł źródła oczyść: usuń nazwę przeglądarki/aplikacji, liczniki
  powiadomień „(3)", separatory „ - ", „ | " i to, co po nich, jeśli to
  nazwa serwisu bez wartości. Zostaw tytuł artykułu/dokumentu i — jeśli
  widoczny — autora lub serwis.
- Jeśli ŹRÓDŁO nie zawiera sensownego tytułu (sama nazwa aplikacji),
  wpisz samą nazwę aplikacji.
- Linia „Notatka:" tylko przy niepustym KOMENTARZU; przepisz go zwięźle,
  zachowując sens użytkownika.
- Jeśli CYTAT pusty — odpowiedz dokładnie: „Nic nie zaznaczono — nie mam
  czego zapisać."
