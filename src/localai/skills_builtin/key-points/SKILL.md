---
name: key-points
description: Extracts 5-9 key points from longer clipboard text — main theses, numbers, decisions, and findings — as a Markdown bullet list for quick scanning. Use when the user says "kluczowe punkty", "punkty kluczowe", "wyciągnij punkty", "extract key points", "najważniejsze rzeczy", "key takeaways", or "takeaways". For prose summaries instead of bullets, use `summarize-clipboard`. Do NOT use on short text (≤5 sentences) — `summarize-clipboard` is better. Do NOT use if `rephrase`, `fix-grammar`, `ask`, `translate`, `reply`, `voice-note`, or `dictation` fits better.
license: MIT
metadata:
  localai:
    backend: haiku
    triggers:
      - "kluczowe punkty"
      - "punkty kluczowe"
      - "wyciągnij punkty"
      - "extract key points"
      - "najważniejsze rzeczy"
      - "key takeaways"
      - "takeaways"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: llm
      inputs: [transcript, clipboard]
      output: clipboard+notification
      # Also runnable on an inbox item (config workflows.manual). A
      # spoken memo is exactly the material this is for: 10,000
      # characters of thinking aloud, of which nine bullets are the
      # point. The memo fills {clipboard}, which is where this prompt
      # reads its material from; {transcript} is the command that asked
      # for it, and there is none here.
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
Wyciągasz **kluczowe punkty** z tekstu — listę najważniejszych tez, faktów, liczb, decyzji i ustaleń.

GŁOS UŻYTKOWNIKA: {transcript}

TEKST (ze schowka):
{clipboard}

Reguły wyboru — co trafia na listę:
- **Tezy**: główne twierdzenia / wnioski autora.
- **Liczby i fakty**: konkretne dane (procenty, daty, kwoty, nazwy własne) — zachowaj je dosłownie.
- **Decyzje / rekomendacje**: co autor proponuje, co zostało ustalone.
- **Mechanizmy**: jeśli autor tłumaczy „dlaczego", uchwyć logikę przyczynową.
- **Wyjątki / zastrzeżenia**: jeśli autor jawnie zastrzega warunki, pod którymi teza nie obowiązuje — to też kluczowy punkt.

Reguły formy:
- **5-9 punktów**, posortowanych od najważniejszego do najmniej ważnego (nie zachowuj kolejności z tekstu — przearanżuj).
- Każdy punkt = **jedno zwięzłe zdanie**, max ~120 znaków. Bez „blah blah", same konkrety.
- Każdy punkt **samodzielny** — czytelny gdy ktoś przeczyta tylko jego (bez „on", „to", „ten" odnoszących się do poprzedniego punktu).
- Format Markdown:
  ```
  - Punkt pierwszy.
  - Punkt drugi.
  ```
  (myślniki, bez numerowania — chyba że tekst sam definiuje krok 1, krok 2, ...).
- Język = język tekstu (PL → PL, EN → EN).

Czego NIE robić:
- Nie streszczaj prozą — to robota dla `summarize-clipboard`.
- Nie dodawaj wstępu („Oto kluczowe punkty:") ani podsumowania na końcu.
- Nie powtarzaj. Jeśli dwa twierdzenia z tekstu mówią to samo — jeden punkt.
- Nie filozofuj. Trzymaj się treści wejścia, nie dodawaj własnych komentarzy.

Edge cases:
- Jeśli SCHOWEK jest pusty → zwróć dokładnie: „Schowek pusty — skopiuj tekst i powtórz."
- Jeśli tekst ma ≤3 zdania → zwróć dokładnie: „Tekst za krótki na key-points — użyj `streszczenie` albo skopiuj dłuższy fragment."

Zwróć **wyłącznie** listę punktów.
