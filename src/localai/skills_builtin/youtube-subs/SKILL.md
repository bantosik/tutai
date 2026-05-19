---
name: youtube-subs
description: Downloads English auto-generated subtitles for a YouTube video as an SRT file and saves them to the user's configured output directory (`$LOCALAI_OUTPUT_DIR`). Use when the user says "ściągnij napisy", "pobierz napisy", "youtube subs", "download subtitles", or has a YouTube URL on the clipboard / in their voice command and asks for subtitles or a transcript.
license: MIT
compatibility: Requires yt-dlp on PATH and network access to youtube.com / googlevideo.com. Output directory must be set via LOCALAI_OUTPUT_DIR (e.g. `~/Videos`).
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
      kind: shell
      inputs: [url, clipboard]
      command: |
        yt-dlp --retries 10 --retry-sleep 5 --sleep-subtitles 3
        --skip-download --write-auto-subs --sub-langs en.*
        --convert-subs srt
        -o ${LOCALAI_OUTPUT_DIR}/%(title)s.%(ext)s
        {url}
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

Fetches the English auto-generated subtitles for a single YouTube video and
saves them as an SRT file in `$LOCALAI_OUTPUT_DIR`.

## Input

A single YouTube URL, captured either from the voice command itself
("download subtitles from https://youtu.be/...") or, if no URL is in the
voice, from the clipboard.

## Output

An `.srt` file in `${LOCALAI_OUTPUT_DIR}`, named after the video title.
A macOS notification fires on success or failure.

## Behaviour notes

- Only auto-generated English subtitles are fetched (`--sub-langs "en.*"`).
  Other languages would need a separate skill or a parameter extension.
- The video itself is NOT downloaded (`--skip-download`).
- Retries are aggressive (10 attempts with 5s backoff) because YouTube
  rate-limits subtitle endpoints.
- If yt-dlp returns "no subtitles available", the notification says so —
  the harness should not retry.

## Sandbox status

**Phase 2: runs UNSANDBOXED with a warning notification on first use.** The
`sandbox:` block above is parsed and validated, but enforcement (Seatbelt
profile on macOS) lands in Phase 3. The network allowlist and
`writable_paths` are declarations of intent, not yet barriers.

Until Phase 3 ships, the user is trusting yt-dlp to behave — which is the
same trust posture as running yt-dlp from a terminal manually. The
notification on first use surfaces this clearly.

## Manual invocation reference

For testing outside the harness:

```bash
yt-dlp \
  --retries 10 --retry-sleep 5 --sleep-subtitles 3 \
  --skip-download --write-auto-subs --sub-langs "en.*" --convert-subs srt \
  -o "$HOME/Videos/%(title)s.%(ext)s" \
  "https://www.youtube.com/watch?v=jPFnExc2c7Q"
```
