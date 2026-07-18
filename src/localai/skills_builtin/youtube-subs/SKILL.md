---
name: youtube-subs
description: Downloads YouTube subtitles as an SRT file and saves them to the user's configured output directory (`$LOCALAI_OUTPUT_DIR`). Two-tier fetch strategy to dodge YouTube's HTTP 429 throttling — first tries the timedtext API via `youtube-transcript-api` (different rate-limit bucket, very fast), then falls back to `yt-dlp` if the API is IP-blocked or the language isn't directly available. Auto-translates from any available language when the requested one isn't there. The subtitle LANGUAGE is inferred from the voice command — say "polskie napisy" / "po polsku" / "in polish" for Polish, "angielskie" / "english" for English, similar keywords for Spanish/German/French/Italian/Ukrainian/Russian/Portuguese/Czech. Defaults to English when no language hint is present. Use when the user says "ściągnij napisy", "pobierz napisy", "youtube subs", "download subtitles", or has a YouTube URL on the clipboard / in voice and asks for subtitles or a transcript.
license: MIT
compatibility: Requires `youtube-transcript-api` Python package (in the harness venv) for the primary fetch path, plus `yt-dlp` on PATH as fallback. Network access to youtube.com / googlevideo.com. Output directory must be set via LOCALAI_OUTPUT_DIR (e.g. ~/Videos or the project's `output/`).
metadata:
  localai:
    triggers:
      - "ściągnij napisy"
      - "pobierz napisy"
      - "youtube subs"
      - "download subtitles"
      - "youtube subtitles"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: python
      inputs: [url, transcript]
      script: download.py
      args:
        - "{url}"
        - "{transcript}"
      output: notification
    permissions:
      - shell.exec
      - fs.write
      - net.http
      - notify
    requires:
      bins: [yt-dlp]
      env: [LOCALAI_OUTPUT_DIR]
    install:
      - kind: uv
        package: yt-dlp
        bins: [yt-dlp]
      - kind: pipx
        package: yt-dlp
        bins: [yt-dlp]
      - kind: brew
        formula: yt-dlp
        bins: [yt-dlp]
        isolated: false
    sandbox:
      writable_paths:
        - "${LOCALAI_OUTPUT_DIR}"
        - "/tmp/localai-youtube-subs"
      network:
        allow:
          - youtube.com
          - "*.youtube.com"
          - googlevideo.com
          - "*.googlevideo.com"
          - i.ytimg.com
      timeout_s: 300
---

# YouTube subtitles downloader

Fetches YouTube subtitles in the requested language and saves them as
`.srt` files in `$LOCALAI_OUTPUT_DIR`. Two-tier fetch strategy designed
to survive YouTube's per-IP HTTP 429 throttling: the first tier hits a
different endpoint than yt-dlp does, so even when one is throttled the
other often still works.

## Fetch strategy

**Tier 1 — `youtube-transcript-api` (default).** Hits the **timedtext**
endpoint that powers YouTube's own "Show transcript" UI. Different
rate-limit bucket than yt-dlp's subtitle endpoint; in practice 5-20×
less likely to 429 on personal use. If the requested language isn't
directly available but at least one track is translatable
(auto-generated or manual), the script translates that track
server-side to the requested language. Output written as SRT
hand-formatted from the `text + start + duration` snippets the API
returns. Video title fetched via YouTube's oEmbed endpoint (no auth,
not throttled) so the filename matches yt-dlp's
`%(title)s.<lang>.srt` convention.

**Tier 2 — `yt-dlp --write-auto-subs --convert-subs srt` (fallback).**
Original path. Same flags as before. Runs only if Tier 1 failed for
any reason (`ImportError`, `IpBlocked`, `NoTranscriptFound` with no
translatable source, etc.). yt-dlp's rate-limit window is independent
from Tier 1's, so this often still wins when the timedtext API is
blocked.

If both tiers fail, the notification surfaces yt-dlp's last `ERROR:`
line (the more informative of the two failure modes).

## Input

- A YouTube URL, captured either from the voice command ("download
  subtitles from https://youtu.be/...") or, if no URL is in the voice,
  from the clipboard. The harness pre-extracts the first `http(s)://`
  match before invoking the script. The script's `extract_video_id`
  handles `watch?v=`, `youtu.be/`, `embed/`, `shorts/`, and `live/` URL
  shapes.
- The full voice transcript, used by `scripts/download.py` to infer
  the desired subtitle language via a small PL/EN keyword table (see
  the script header for the supported phrases).

## Output

A single `.srt` file in `$LOCALAI_OUTPUT_DIR`, named after the video
title. A macOS notification fires with a one-line summary —
`Subtitles saved (pl, via API, 412 cues) to /Users/.../output/...`
on Tier 1 success, `Subtitles saved (pl, via yt-dlp) to ...` on Tier 2
success, or the last `ERROR:` line on total failure.

## Behaviour notes

- Default language is `en` when no language keyword matches the
  transcript. The skill is forgiving about phrasing — "polskie napisy"
  and "po polsku" both produce `pl.*`.
- The script translates between languages when needed: ask for Polish
  subs on a video that only has Spanish auto-generated, and Tier 1
  will translate `es → pl` via YouTube's translation service.
- yt-dlp's `--skip-download` flag is hardcoded — the video itself is
  never downloaded, only the subtitle tracks.

## Sandbox status

**Phase 2: runs UNSANDBOXED with a warning notification on first use.**
The `sandbox:` block above is parsed and validated, but enforcement
(Seatbelt profile on macOS) lands in Phase 3. The network allowlist and
`writable_paths` are declarations of intent, not yet barriers.

## Manual invocation reference

The script works standalone (without the harness) — useful for testing
language detection or yt-dlp options:

```bash
export LOCALAI_OUTPUT_DIR="$HOME/Videos"
.venv/bin/python src/localai/skills_builtin/youtube-subs/scripts/download.py \
  "https://www.youtube.com/watch?v=jPFnExc2c7Q" \
  "ściągnij polskie napisy"
```
