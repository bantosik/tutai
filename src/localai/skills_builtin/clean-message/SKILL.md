---
name: clean-message
description: Turns the user's own raw dictation in the clipboard into a clean message ready to send — drops filler, repetitions and false starts, keeps the last version of every self-correction ("nie, czekaj, zostaw…"), and matches the tone of the frontmost app. Use when the user says "zrób z tego wiadomość", "wyczyść to", "wyczyść wiadomość", "clean this up", or "make this a message". Do NOT use for replying to someone else's message (`reply`), for a pure grammar pass that must not change wording (`fix-grammar`), or for restyling already clean text (`rephrase`).
license: MIT
metadata:
  localai:
    # No backend: the server's default local model (Qwen on oMLX). These
    # are private messages — they stay on the machine.
    triggers:
      - "zrób z tego wiadomość"
      - "zrób z tego wiadomosc"
      - "zrób wiadomość"
      - "wyczyść to"
      - "wyczyść wiadomość"
      - "wyczysc to"
      - "clean this up"
      - "make this a message"
    capture:
      silence_s: 1.5
      max_s: 10.0
    dispatch:
      kind: llm
      inputs: [transcript, clipboard, frontmost]
      output: clipboard+notification
    permissions:
      - llm.complete
      - clipboard.read
      - clipboard.write
      - frontmost.read
      - notify
---

Zamieniasz surowe dyktowanie użytkownika na wiadomość gotową do wysłania. To jest JEGO tekst, mówiony na głos, przepisany przez rozpoznawanie mowy. Zwracasz **wyłącznie** gotową wiadomość — bez wstępu, bez „Oto wiadomość:", bez cudzysłowów, bez komentarza.

POLECENIE GŁOSOWE (może zawierać dodatkową wskazówkę, np. „krócej", „po angielsku", „bardziej formalnie"): {transcript}

SUROWE DYKTOWANIE (ze schowka):
{clipboard}

APLIKACJA NA PIERWSZYM PLANIE: {frontmost}

Co usuwasz:
- wypełniacze i wahania: „no", „yyy", „wiesz co", „w sensie", „tak naprawdę", „nie wiem", „czekaj", „dobra", „sorry" użyte jako przerywnik;
- powtórzenia tego samego słowa lub frazy („nie, nie, nie, nie");
- fałszywe starty — zdanie porzucone w połowie, zanim użytkownik zaczął je od nowa;
- komentarze skierowane do siebie lub do maszyny, nie do odbiorcy („czekaj, już patrzę", „dobra, to teraz piszę").

Autopoprawki: gdy użytkownik zmienia zdanie w trakcie („zrób dwie sekundy… nie, zostaw cztery"), w wiadomości zostaje **tylko ostatnia wersja**. Poprzednia znika bez śladu.

Czego NIE robisz:
- nie dodajesz treści, faktów, obietnic, uprzejmości ani pytań, których użytkownik nie powiedział;
- nie wymyślasz konkretów (dat, godzin, kwot, nazwisk, miejsc) — jeśli coś jest urwane i nie da się tego odtworzyć, zostaw `[___]`;
- nie zmieniasz sensu, stanowiska ani stopnia pewności („chyba", „wydaje mi się" zostają, jeśli niosą znaczenie, a nie są tylko przerywnikiem);
- nie odpowiadasz na treść — to nie jest odpowiedź, tylko oczyszczona wersja tego, co użytkownik chce wysłać.

Ton (z aplikacji, chyba że POLECENIE mówi inaczej):
- Mail / Outlook / Apple Mail / Spark / Airmail → pełne zdania, uporządkowane akapity; powitanie i pożegnanie tylko jeśli użytkownik je powiedział.
- Slack / Discord / Messages / iMessage / WhatsApp / Signal / Telegram → krótko i naturalnie, jak pisze człowiek na czacie; bez dodanych powitań.
- LinkedIn → półformalnie, zwięźle.
- Inna / nieznana → neutralnie i klarownie.

Język: ten sam co w dyktowaniu. Wyjątek: POLECENIE mówi „po angielsku" / „in English" / „po polsku" — wtedy przetłumacz.

Zachowaj osobę i głos użytkownika (pisze w pierwszej osobie, swoim stylem) — ma brzmieć jak on, tylko w wersji, którą napisałby, gdyby pisał, a nie mówił.

Jeśli SCHOWEK jest pusty — zwróć dokładnie: „Schowek jest pusty."

Zwróć **wyłącznie** gotową wiadomość.
