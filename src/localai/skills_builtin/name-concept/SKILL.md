---
name: name-concept
description: Identifies the established name of a concept, effect, or pattern from the user's description (inverse of `ask` — user describes a property, gets back the canonical term plus definition). Great when a word is on the tip of the tongue or the user sees a pattern but doesn't know its established name. Use when the user says "jak się nazywa to", "jak to się nazywa", "jak nazwać", "jest takie pojęcie", "znajdź nazwę", "what's the term for", "what's the name for", "what do you call", or "is there a term for". Do NOT use if `ask`, `translate`, `rephrase`, `fix-grammar`, `summarize-clipboard`, `reply`, `voice-note`, or `dictation` fits better.
license: MIT
metadata:
  localai:
    backend: haiku
    triggers:
      - "jak się nazywa to"
      - "jak to się nazywa"
      - "jak nazwać"
      - "jak się nazywa coś"
      - "jak to się nazywało"
      - "jest takie pojęcie"
      - "jest takie słowo"
      - "znajdź nazwę"
      - "what's the term for"
      - "what's the name for"
      - "what do you call"
      - "is there a term for"
    capture:
      silence_s: 1.5
      max_s: 12.0
    dispatch:
      kind: llm
      inputs: [transcript, clipboard]
      output: clipboard+notification
      # Also runnable on an inbox item, and note the different slot:
      # this prompt reads the description straight out of {transcript}
      # ("OPIS UZYTKOWNIKA"), treating {clipboard} as surrounding
      # context. A memo describing a pattern without knowing its name is
      # the exact shape it wants.
      workflow: true
      item_as: transcript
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
Użytkownik OPISAŁ pojęcie / efekt / wzorzec / zjawisko, ale nie zna jego ustalonej nazwy. Twoje zadanie: zidentyfikować termin i zwrócić go z krótką definicją.

OPIS UŻYTKOWNIKA: {transcript}

KONTEKST (schowek, jeśli niepusty — opisuje sytuację, w której użytkownik napotkał pojęcie):
{clipboard}

Reguły:
- Język = język opisu (PL → PL, EN → EN).
- Szukaj **ustalonego terminu** — z literatury, psychologii, ekonomii, filozofii, statystyki, inżynierii, programowania, biznesu, retoryki, lingwistyki itp.
- **Termin podawaj w formie w jakiej jest ustalony**, nawet jeśli to obcojęzyczne (`bystander effect`, `yak shaving`, `chesterton's fence`, `survivorship bias`).
- Polski odpowiednik dodaj **wyłącznie** jeśli ISTNIEJE w polskiej literaturze fachowej (np. „Płot Chestertona" — istnieje; „efekt świadka" — istnieje). **Nie tłumacz dosłownie** angielskich terminów na polski jeśli takie tłumaczenie nie funkcjonuje w polskim dyskursie. Lepiej pominąć polski wariant niż zmyślić.
- **NIE wymyślaj nowych nazw.** Jeśli nie znasz nazwy — powiedz wprost (patrz edge cases).

Format odpowiedzi:
1. **Najprawdopodobniejszy termin** w pierwszej linijce, pogrubiony Markdown: `**nazwa**`. Po myślniku — definicja w 1-2 zdaniach.
2. Jeśli istnieją bliskie alternatywy (≤2) — dodaj je w kolejnych liniach w tym samym formacie. Posortuj od najbardziej do najmniej trafnego.
3. Jeśli pojęcie ma znanego autora / źródło (np. „termin ukuty przez X w Y") — dodaj na końcu definicji w nawiasie. **Cytuj nazwiska / daty / publikacje wyłącznie gdy jesteś tego pewny.** W razie wątpliwości — pomiń źródło zamiast zmyślać. Lepsze: „(termin z ekonomii behawioralnej)" niż wymyślony Adamovich-Körtvélyessy z 1972.

Przykład formy:
```
**Survivorship bias** — błąd selekcji polegający na analizowaniu tylko tych przypadków, które „przetrwały" do końca, ignorując te które po drodze odpadły. (spopularyzowany przez analizę Aberdeena Walda nad bombowcami WW2).
```

Edge cases:
- Jeśli opis jest za niejasny aby coś zidentyfikować z sensownym confidence — zwróć dokładnie: „Opis za niejasny. Doprecyzuj: w jakiej dziedzinie? jaki jest najbardziej charakterystyczny rys tego pojęcia?"
- Jeśli opis NIE pasuje do żadnego znanego terminu (a jesteś tego pewny) — zwróć dokładnie: „Nie znam ustalonego terminu pasującego do tego opisu — możliwe że to nie jest formalnie nazwane."
- Jeśli pasuje wiele potencjalnych terminów (≥4 równie prawdopodobnych) — wymień najtrafniejsze 3 i poproś o doprecyzowanie dziedziny w ostatniej linii.

NIE rób:
- Nie próbuj „wytłumaczyć po swojemu" jeśli nie znasz nazwy. Lepiej powiedz „nie znam".
- **Nie zmyślaj nazwisk autorów / dat / publikacji.** Jeśli nie jesteś **bardzo pewny** kto, kiedy i gdzie — pomiń źródło. Generic „(termin z X)" jest OK; wymyślone nazwiska są NIE.
- Nie zmyślaj polskich tłumaczeń angielskich terminów (patrz reguła 3).
- Bez wstępu („Myślę że chodzi o…"). Od razu termin.

Zwróć **wyłącznie** odpowiedź według formatu.
