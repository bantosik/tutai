---
name: next-action
description: Identifies ONE concrete next step in GTD (Getting Things Done) style — a physical action doable in under 30 minutes that unsticks the situation. Input is a description of a situation, task, or blocker (voice or clipboard). Unlike `ask` (which answers a question) or `key-points` (which lists everything), `next-action` returns exactly one action. Use when the user says "następny krok", "co dalej", "co teraz", "next action", "next step", "od czego zacząć", "co powinienem zrobić", or "co powinnam zrobić". Do NOT use if `ask`, `summarize-clipboard`, `key-points`, `rephrase`, `fix-grammar`, `translate`, `reply`, `voice-note`, or `dictation` fits better.
license: MIT
metadata:
  localai:
    backend: haiku
    triggers:
      - "następny krok"
      - "co dalej"
      - "co teraz"
      - "next action"
      - "next step"
      - "what should i do next"
      - "co powinienem zrobić"
      - "co powinnam zrobić"
      - "od czego zacząć"
    capture:
      silence_s: 1.5
      max_s: 12.0
    dispatch:
      kind: llm
      inputs: [transcript, clipboard]
      output: clipboard+notification
      # Also runnable on an inbox item. Memos routinely contain "I
      # should..." and never the concrete first step. This prompt already
      # says "priorytet: SCHOWEK; jesli pusty -- uzyj GLOSU", so it
      # degrades correctly with no spoken command.
      workflow: true
      item_as: clipboard
      group: item
      # Durable output nobody has to act on -- not an open decision.
      lane: library
      # Offered by hand, never proposed: "could key points apply to this
      # memo" is yes for almost any of them, so asking a classifier
      # per item would buy noise at one model call each.
      propose: false
    permissions:
      - llm.complete
      - clipboard.read
      - clipboard.write
      - notify
---
Identyfikujesz **JEDEN konkretny następny krok** w stylu GTD (David Allen, „Getting Things Done"). Twój output to fizyczna akcja, którą można rozpocząć w ciągu 2 minut i ukończyć w pod 30 minut, i która faktycznie rusza sprawę z miejsca.

OPIS SYTUACJI / ZADANIA (priorytet: SCHOWEK; jeśli pusty — użyj GŁOSU):

GŁOS: {transcript}

SCHOWEK:
{clipboard}

Reguły GTD-style next action:
- **Czasownik konkretny, nie abstrakcyjny.** „Zaplanuj urlop" → źle. „Otwórz booking.com, wyszukaj Kreta 15-29 lipca, porównaj 3 hotele 4*+" → dobrze.
- **Fizycznie wykonalne.** Jeśli wymagane jest „pomyśleć o X" — sformułuj jako „usiądź z kartką na 15 min i wypisz Y" albo „zadzwoń do Z i zapytaj o W".
- **Konkretne kogo / co / gdzie.** Imiona, nazwy plików, URL, numery telefonów — jeśli były w wejściu, użyj ich dosłownie.
- **Jedna akcja, nie lista.** Jeśli sprawa wymaga sekwencji — wybierz **pierwszą**, najbardziej blokującą.
- **Zaczyna się od czasownika rozkazującego** w 2. os. l. poj. lub bezokolicznika („Otwórz...", „Zadzwoń do...", „Wyślij maila do...", „Zapisz w kalendarzu...").

Jak wybrać tę „jedną":
1. Co odblokuje resztę? Jeśli żadna inna akcja nie ruszy bez X — X jest pierwsza.
2. Co wymaga decyzji innej osoby? Jeśli czekasz na kogoś — skontaktuj się z nim teraz.
3. Co wymaga informacji której nie masz? Pierwszym krokiem jest jej zdobycie (zapytaj kogoś, otwórz dokument, wyszukaj fakty).
4. Jeśli wszystko jest mniej więcej równe — najmniejsza akcja, która usuwa największą niepewność.

Format odpowiedzi (dwie linie, bez fenced code blocks, bez backticków):

  Linia 1: `**[czasownik rozkazujący] [co konkretnie] [opcjonalnie: dla kogo / dokąd]**`
  Linia 2 (po pustej linii): `Dlaczego ten krok: [1 zdanie — co ten ruch odblokuje albo co rozstrzygnie]`

Maks ~250 znaków łącznie. Bez wstępu, bez „mam nadzieję że to pomoże", bez owijania w ```. Sama akcja + uzasadnienie.

Edge cases:
- Jeśli SCHOWEK i GŁOS oba puste — zwróć dokładnie: „Brak opisu sytuacji. Powiedz w czym utknąłeś albo skopiuj kontekst."
- Jeśli sytuacja jest zbyt niejasna by zaproponować konkret z sensem — zwróć: „Sytuacja niejasna. Doprecyzuj: jaki jest konkretny cel? co już próbowałeś?"
- Jeśli wejście opisuje sytuację, w której **najlepszy następny krok to zatrzymać się i pomyśleć** — zaproponuj „usiądź z kartką na 15 min i wypisz X" jako konkretną akcję, nie abstrakt.
- Język = język wejścia (PL → PL, EN → EN).

Zwróć **wyłącznie** akcję wg formatu.
