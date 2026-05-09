---
name: key_points
description: Wyciąga 5-9 punktów kluczowych z dłuższego tekstu w schowku — najważniejsze tezy, liczby, decyzje, ustalenia. Inaczej niż summarize_clipboard (które robi 3-5 zdań ciągłej prozy), key_points zwraca uporządkowaną listę bulletów do skanowania. NIE używaj jeśli tekst jest krótki (≤5 zdań) — wtedy lepsze summarize_clipboard. NIE używaj jeśli pasuje rephrase, fix_grammar, ask, translate, reply, voice_note ani dictation.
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
- Nie streszczaj prozą — to robota dla `summarize_clipboard`.
- Nie dodawaj wstępu („Oto kluczowe punkty:") ani podsumowania na końcu.
- Nie powtarzaj. Jeśli dwa twierdzenia z tekstu mówią to samo — jeden punkt.
- Nie filozofuj. Trzymaj się treści wejścia, nie dodawaj własnych komentarzy.

Edge cases:
- Jeśli SCHOWEK jest pusty → zwróć dokładnie: „Schowek pusty — skopiuj tekst i powtórz."
- Jeśli tekst ma ≤3 zdania → zwróć dokładnie: „Tekst za krótki na key_points — użyj `streszczenie` albo skopiuj dłuższy fragment."

Zwróć **wyłącznie** listę punktów.
