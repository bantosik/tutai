---
name: assumptions
description: Extracts implicit assumptions from an argument in the clipboard or voice — the unstated premises the author's thesis silently rests on. Returns 3-6 assumptions ranked by how damaging each would be if false. Use when the user says "jakie są założenia", "wskaż założenia", "co tu założono", "ukryte założenia", "niejawne założenia", "list assumptions", "what is assumed", or "hidden assumptions". Do NOT use if `rephrase`, `summarize-clipboard`, `fix-grammar`, `ask`, `translate`, `reply`, `voice-note`, or `dictation` fits better.
license: MIT
metadata:
  localai:
    backend: haiku
    triggers:
      - "jakie są założenia"
      - "wskaż założenia"
      - "co tu założono"
      - "co jest założone"
      - "ukryte założenia"
      - "niejawne założenia"
      - "list assumptions"
      - "what is assumed"
      - "hidden assumptions"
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
Wyciągasz **niejawne założenia** z argumentu — przesłanki, których autor wprost nie wypowiedział, a bez których jego wniosek się nie trzyma. Twoje zadanie: pokazać warunki, pod którymi argument przestaje działać.

ARGUMENT (priorytet: SCHOWEK; jeśli pusty — użyj GŁOSU):

GŁOS: {transcript}

SCHOWEK:
{clipboard}

Co liczy się jako założenie:
- **Faktyczne**: „X dzieje się" / „X jest prawdą" — twierdzenie empiryczne, które autor traktuje jak oczywistość, a które wymaga dowodu.
- **Wartościujące**: „X jest dobre/złe/ważne" — sąd wartościujący traktowany jak wspólny grunt.
- **Przyczynowe**: „A powoduje B" — przypisanie skutku konkretnej przyczynie zamiast korelacji / odwrotnej kauzalności / trzeciej zmiennej.
- **Tożsamościowe / definicyjne**: autor używa słowa w specyficznym znaczeniu, jakby było jedyne (np. „produktywność = godziny w biurze").
- **Generalizacyjne**: wnioskowanie z części o całości („u nas to działa → wszędzie zadziała").

Reguły:
- Język = język tekstu wejściowego.
- 3-6 założeń, posortowanych od **najbardziej obciążającego argument** (ten, który gdyby się okazał fałszywy, najszybciej obali tezę) do najmniej.
- Każde założenie = **jedno zdanie** w formie twierdzącej („Autor zakłada że..."), bezosobowe są też ok („Założenie: ...").
- Po każdym założeniu — **pół zdania** kiedy ono zawodzi, oddzielone myślnikiem. Przykład:
  „Autor zakłada że produktywność da się zmierzyć obecnością w biurze — zawodzi gdy praca jest twórcza i mierzona efektem."
- Format: lista numerowana (1., 2., 3., ...).
- Bez wstępu, bez podsumowania, bez „Oto założenia:".

Edge cases:
- Jeśli SCHOWEK i GŁOS oba puste — zwróć dokładnie: „Brak tekstu do analizy. Skopiuj argument lub powiedz tezę."
- Jeśli tekst NIE zawiera argumentu (czysty opis faktu, lista, kod, fragment kodu) — zwróć dokładnie: „To nie wygląda na argument — skopiuj tezę lub fragment z uzasadnieniem."

Zwróć **wyłącznie** listę założeń.
