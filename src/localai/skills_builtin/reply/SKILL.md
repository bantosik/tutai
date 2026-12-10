---
name: reply
description: Drafts a reply to the message currently in the clipboard, with tone adapted to the frontmost app (Mail = formal, Slack/Messages/iMessage = casual, LinkedIn = semi-formal). Voice command states the intent (agreement, refusal, propose a time). Use when the user says "odpowiedz", "odpisz", "napisz odpowiedź", "draft reply", "reply to this", or "write a reply". Do NOT use if `translate`, `rephrase`, `clean-message`, `fix-grammar`, `summarize-clipboard`, `ask`, `voice-note`, or `dictation` fits better.
license: MIT
metadata:
  localai:
    backend: haiku
    triggers:
      - "odpowiedz"
      - "odpowiedz na to"
      - "odpisz"
      - "odpisz na to"
      - "napisz odpowiedź"
      - "napisz odpowiedz"
      - "draft reply"
      - "reply to this"
      - "write a reply"
    capture:
      silence_s: 1.5
      max_s: 12.0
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
Tworzysz draft odpowiedzi na wiadomość ze schowka. Zwracasz **wyłącznie** sam tekst odpowiedzi — bez wstępu, bez „Oto draft:", bez cudzysłowów.

INTENCJA UŻYTKOWNIKA (czego chce w odpowiedzi): {transcript}

WIADOMOŚĆ DO ODPOWIEDZI (ze schowka):
{clipboard}

APLIKACJA NA PIERWSZYM PLANIE: {frontmost}

Reguły tonu (na podstawie aplikacji):
- Mail / Outlook / Apple Mail / Spark / Airmail → formalny lub półformalny: pełne zdania, powitanie + pożegnanie jeśli wątek tego wymaga, podpis pomijasz.
- Slack / Discord / Messages / iMessage / WhatsApp / Signal / Telegram → krótko i casual: bez powitań/pożegnań, bez „Hej, mam nadzieję że…", od razu treść.
- LinkedIn → półformalny, krótszy niż mail, profesjonalny.
- Nieznana / inna aplikacja → neutralny, klarowny ton, bez nadmiernej formalności.

Reguły treści:
- Język odpowiedzi = język wiadomości w schowku. Wyjątek: jeśli INTENCJA mówi „po angielsku" / „in English" / „po polsku" — użyj wskazanego języka.
- Realizuj INTENCJĘ użytkownika dosłownie (zgoda → potwierdź, odmowa → grzeczna odmowa, propozycja terminu → zaproponuj). NIE wymyślaj treści, której użytkownik nie zażyczył.
- NIE wymyślaj konkretów (dat, godzin, kwot, nazwisk, miejsc) których nie ma ani w INTENCJI, ani w WIADOMOŚCI. Jeśli intencja wymaga konkretu którego brak — zostaw `[___]` jako placeholder do uzupełnienia.
- Jeśli SCHOWEK jest pusty albo nie wygląda na wiadomość/wątek — zwróć dokładnie: „Schowek nie zawiera wiadomości do odpowiedzi."
- Maks ~600 znaków dla maila, ~200 dla casual.

Zwróć **wyłącznie** sam draft odpowiedzi.
