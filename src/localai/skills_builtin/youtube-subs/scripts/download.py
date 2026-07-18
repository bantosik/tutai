#!/usr/bin/env python3
"""Download YouTube subtitles in the language inferred from the user's
voice command. Two-tier strategy to dodge YouTube's 429 throttling:

  Tier 1 — `youtube-transcript-api` against the timedtext endpoint
           (the one that powers YouTube's "Show transcript" UI button).
           Different rate-limit bucket than yt-dlp's subtitle endpoint;
           rarely 429s on personal use. If the requested language isn't
           directly available, we look for any translatable track and
           translate it server-side.

  Tier 2 — `yt-dlp --write-auto-subs --convert-subs srt` as a fallback.
           Same call as before; hits the heavier subtitle endpoint that
           the user already saw 429 on. Worth trying because its
           rate-limit window is independent from Tier 1's.

The first tier writes the SRT file by hand from `FetchedTranscriptSnippet`
records (text + start + duration). Video title comes from YouTube's oEmbed
endpoint (no auth, no per-IP throttle to speak of) so the output filename
matches yt-dlp's `%(title)s.<lang>.srt` convention.

Argv (set by pipeline `_handle_subprocess_skill` from `dispatch.args`):
  argv[1]  YouTube URL (URL-regex-extracted from transcript/clipboard)
  argv[2]  Full voice transcript (for language detection)

Env:
  LOCALAI_OUTPUT_DIR  required — where the .srt lands. Validated by the
                      skill's `requires.env` at load time.

Output (stdout): one-line summary the harness routes to `notification:`.
Exit code: 0 on success, non-zero on total failure of both tiers.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request


# ─── Language detection ─────────────────────────────────────────────────

LANG_KEYWORDS: list[tuple[str, str]] = [
    # Polish
    ("polskie", "pl"), ("po polsku", "pl"), ("polish", "pl"), ("in polish", "pl"),
    # English
    ("angielskie", "en"), ("po angielsku", "en"), ("english", "en"), ("in english", "en"),
    # Spanish
    ("hiszpańskie", "es"), ("po hiszpańsku", "es"), ("spanish", "es"), ("in spanish", "es"),
    # German
    ("niemieckie", "de"), ("po niemiecku", "de"), ("german", "de"), ("in german", "de"),
    # French
    ("francuskie", "fr"), ("po francusku", "fr"), ("french", "fr"), ("in french", "fr"),
    # Italian
    ("włoskie", "it"), ("po włosku", "it"), ("italian", "it"), ("in italian", "it"),
    # Ukrainian
    ("ukraińskie", "uk"), ("po ukraińsku", "uk"), ("ukrainian", "uk"),
    # Russian
    ("rosyjskie", "ru"), ("po rosyjsku", "ru"), ("russian", "ru"),
    # Portuguese
    ("portugalskie", "pt"), ("portuguese", "pt"),
    # Czech
    ("czeskie", "cs"), ("czech", "cs"),
]

DEFAULT_LANG = "en"


def detect_lang(transcript: str) -> str:
    t = transcript.lower()
    for keyword, code in LANG_KEYWORDS:
        if keyword in t:
            return code
    return DEFAULT_LANG


# ─── URL → video ID ─────────────────────────────────────────────────────

_VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")


def extract_video_id(url: str) -> str:
    """Pull the 11-char YouTube video ID out of any common URL form.
    Raises ValueError on input that doesn't contain one."""
    # youtu.be/<id>
    m = re.search(r"youtu\.be/([A-Za-z0-9_-]{11})", url)
    if m:
        return m.group(1)
    # youtube.com/watch?v=<id>
    m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", url)
    if m:
        return m.group(1)
    # youtube.com/embed/<id> or /shorts/<id>
    m = re.search(r"/(?:embed|shorts|live)/([A-Za-z0-9_-]{11})", url)
    if m:
        return m.group(1)
    # Last resort: any 11-char token
    m = _VIDEO_ID_RE.search(url)
    if m:
        return m.group(0)
    raise ValueError(f"could not extract video ID from URL: {url!r}")


# ─── SRT formatting ─────────────────────────────────────────────────────


def _srt_timestamp(seconds: float) -> str:
    """SRT uses `HH:MM:SS,mmm` with a comma decimal separator."""
    ms_total = max(0, int(round(seconds * 1000)))
    h, ms_total = divmod(ms_total, 3_600_000)
    m, ms_total = divmod(ms_total, 60_000)
    s, ms = divmod(ms_total, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def snippets_to_srt(snippets) -> str:
    """Turn an iterable of FetchedTranscriptSnippet (text/start/duration)
    into SRT-formatted text."""
    chunks: list[str] = []
    for i, snip in enumerate(snippets, 1):
        start = float(snip.start)
        end = start + float(snip.duration)
        text = (snip.text or "").strip()
        chunks.append(f"{i}\n{_srt_timestamp(start)} --> {_srt_timestamp(end)}\n{text}\n")
    return "\n".join(chunks)


# ─── Video title via oEmbed (no auth, no real rate limit) ───────────────


_FILENAME_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def fetch_video_title(video_id: str, timeout: float = 10.0) -> str:
    """Get the video title from YouTube's oEmbed endpoint. Falls back to
    the video ID if oEmbed fails (e.g. embedding disabled)."""
    api = (
        "https://www.youtube.com/oembed?url="
        + urllib.parse.quote(f"https://www.youtube.com/watch?v={video_id}", safe="")
        + "&format=json"
    )
    try:
        with urllib.request.urlopen(api, timeout=timeout) as resp:
            data = json.loads(resp.read())
        title = data.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
    except Exception as exc:
        print(f"[youtube-subs] oEmbed title fetch failed: {exc}", file=sys.stderr)
    return video_id


def safe_filename(name: str, max_len: int = 200) -> str:
    """Strip filesystem-illegal chars and clamp length so we don't blow
    PATH_MAX on a long title."""
    cleaned = _FILENAME_BAD_CHARS.sub("_", name).strip().strip(".")
    return cleaned[:max_len] or "video"


# ─── Tier 1: youtube-transcript-api ─────────────────────────────────────


def fetch_via_api(video_id: str, lang: str) -> list:
    """Try the timedtext endpoint. Two-step strategy:
      1. Direct fetch in the requested language.
      2. If unavailable, list all tracks and translate the first
         translatable one (auto-generated or manual) to the target.
    Raises on any failure — caller falls back to Tier 2."""
    from youtube_transcript_api import YouTubeTranscriptApi
    from youtube_transcript_api._errors import NoTranscriptFound

    api = YouTubeTranscriptApi()
    try:
        return list(api.fetch(video_id, languages=[lang]))
    except NoTranscriptFound:
        # Walk the transcript list; pick a translatable source and
        # translate to the requested lang. Prefer manual over auto.
        tl = api.list(video_id)
        manual = [t for t in tl if not t.is_generated and t.is_translatable]
        auto = [t for t in tl if t.is_generated and t.is_translatable]
        for candidate in manual + auto:
            translated = candidate.translate(lang).fetch()
            print(
                f"[youtube-subs] API: translated {candidate.language_code!r} "
                f"({'manual' if not candidate.is_generated else 'auto'}) → {lang!r}",
                file=sys.stderr,
            )
            return list(translated)
        # No translatable sources — re-raise so caller falls back.
        raise


def run_tier1(video_id: str, url: str, lang: str, output_dir: str) -> tuple[bool, str]:
    """Returns (success, message_for_user)."""
    try:
        snippets = fetch_via_api(video_id, lang)
    except ImportError:
        return False, "youtube-transcript-api not installed"
    except Exception as exc:
        return False, f"API failed ({type(exc).__name__}): {str(exc).splitlines()[0]}"

    if not snippets:
        return False, "API returned no snippets"

    title = fetch_video_title(video_id)
    out_path = os.path.join(output_dir, f"{safe_filename(title)}.{lang}.srt")
    srt = snippets_to_srt(snippets)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(srt)
    return True, f"Subtitles saved ({lang}, via API, {len(snippets)} cues) to {out_path}"


# ─── Tier 2: yt-dlp fallback ────────────────────────────────────────────


def run_tier2(url: str, lang: str, output_dir: str) -> tuple[bool, str]:
    """Original yt-dlp path. Different rate-limit bucket than Tier 1, so
    sometimes works when the API is IpBlocked and vice versa.

    yt-dlp exits 0 even when no subtitles match (it considers "no subs
    in requested lang" non-fatal). We snapshot the output dir before
    running and check for new .srt files after — otherwise we'd report
    success for an empty download."""
    before = _srt_snapshot(output_dir)
    cmd = [
        "yt-dlp",
        "--retries", "10",
        "--retry-sleep", "5",
        "--sleep-subtitles", "3",
        "--skip-download",
        "--write-auto-subs",
        "--sub-langs", f"{lang}.*",
        "--convert-subs", "srt",
        "-o", f"{output_dir}/%(title)s.%(ext)s",
        url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        err_lines = (proc.stderr or "").strip().splitlines()
        last = next(
            (line for line in reversed(err_lines) if "ERROR" in line.upper()),
            err_lines[-1] if err_lines else f"exit {proc.returncode}",
        )
        return False, f"yt-dlp failed ({lang}): {last}"

    # Returncode 0 doesn't mean "wrote a file" — yt-dlp prints
    # "There are no subtitles for the requested languages" on stderr and
    # exits 0. Treat that explicitly.
    combined = (proc.stdout or "") + (proc.stderr or "")
    new_files = sorted(_srt_snapshot(output_dir) - before)
    if not new_files:
        if "no subtitles" in combined.lower():
            return False, f"No {lang} subtitles available for this video (yt-dlp)"
        return False, f"yt-dlp exited 0 but wrote no .srt files for {lang}"
    return True, f"Subtitles saved ({lang}, via yt-dlp) to {new_files[0]}"


def _srt_snapshot(output_dir: str) -> set[str]:
    """Set of .srt file paths currently under output_dir. Used to detect
    whether a yt-dlp run actually wrote anything new."""
    try:
        return {
            os.path.join(output_dir, f)
            for f in os.listdir(output_dir)
            if f.endswith(".srt")
        }
    except FileNotFoundError:
        return set()


# ─── Main ───────────────────────────────────────────────────────────────


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: download.py <youtube-url> [transcript]", file=sys.stderr)
        return 2
    url = argv[1].strip()
    transcript = argv[2] if len(argv) >= 3 else ""

    output_dir = os.environ.get("LOCALAI_OUTPUT_DIR")
    if not output_dir:
        print("LOCALAI_OUTPUT_DIR not set — set it via the menubar plist", file=sys.stderr)
        return 2
    os.makedirs(output_dir, exist_ok=True)

    try:
        video_id = extract_video_id(url)
    except ValueError as exc:
        print(str(exc))
        return 2

    lang = detect_lang(transcript)
    print(
        f"[youtube-subs] lang={lang} video_id={video_id} output_dir={output_dir}",
        file=sys.stderr,
    )

    # Tier 1
    ok, msg = run_tier1(video_id, url, lang, output_dir)
    if ok:
        print(msg)
        return 0
    print(f"[youtube-subs] tier1 miss: {msg}", file=sys.stderr)

    # Tier 2
    ok, msg = run_tier2(url, lang, output_dir)
    if ok:
        print(msg)
        return 0

    # Both failed — surface the yt-dlp error since it's the last thing
    # tried (and usually the more informative of the two for the user).
    print(msg)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
