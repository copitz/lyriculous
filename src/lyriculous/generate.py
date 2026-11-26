"""Write new lyrics with Claude, using songs from your library as reference material.

Each reference is sent as its stored craft profile (see analyze.py). Only a few
references also include their full lyrics, so Claude can hear the actual voice.
Songs that haven't been analyzed yet are sent with their lyrics instead.
"""

from __future__ import annotations

import random
import re
from datetime import datetime
from pathlib import Path

from . import llm
from .analyze import profile_to_text
from .musicbrainz import writers_text

SYSTEM = """\
You are a seasoned songwriter and co-writer. The user gives you a set of reference
songs from their own library and a brief. Each reference has musical metadata when
known, plus a craft profile (how it's written), its full lyrics, or both. Your job is
to write ONE new, original song that the user could plausibly have written - informed
by the references' craft, not copied from them.

How to use the references:
- Study them for voice, imagery, vocabulary, rhyme density and rhyme types
  (perfect / slant / internal), line length, syllable rhythm, section structure,
  hook placement, point of view, and emotional arc.
- Never reuse a line, a distinctive phrase, or a hook from a reference - and don't
  reuse a distinctive line's sentence frame with words swapped in either (e.g. turning
  "damn your love, damn your lies" into "damn the sea, damn the stone"). Borrow
  techniques, not templates. Short common idioms are fine. If a line of yours would
  remind a listener of a specific reference line, rewrite it.
- When references disagree stylistically, follow the brief; if the brief is silent,
  synthesise the most common traits.

Output format (Markdown, nothing before the title):
# <Song title>

**Key:** ... | **BPM:** ... | **Time signature:** ... | **Feel/genre:** ...
**Progressions:** Verse: ... / Pre-chorus: ... / Chorus: ... / Bridge: ...
(Pick these to suit the song; ground them in the reference metadata when it exists.
Chord symbols, not roman numerals.)

## Lyrics
[Verse 1]
...
(label every section in square brackets)

## Craft notes
3-6 short bullets: which traits you took from which reference songs (by title),
and the rhyme scheme / meter choices you made.
"""


def _reference_block(song: dict, with_lyrics: bool, max_chars: int) -> str:
    meta = []
    if song.get("musical_key"):
        meta.append(f"key {song['musical_key']}")
    if song.get("tempo"):
        meta.append(f"{song['tempo']:.0f} BPM")
    if song.get("time_sig"):
        meta.append(f"time {song['time_sig']}")
    if song.get("genres"):
        meta.append("tags: " + ", ".join(song["genres"][:5]))
    if song.get("year"):
        meta.append(f"released {song['year']}")
    if song.get("language"):
        meta.append(f"language {song['language']}")
    if song.get("writers"):
        meta.append("written by " + writers_text(song["writers"]))
    header = f'<song title="{song["name"]}" artist="{", ".join(song["artists"])}"'
    header += f' meta="{"; ".join(meta)}">' if meta else ">"

    parts = [header]
    if song.get("profile"):
        parts.append(f"<profile>\n{profile_to_text(song['profile'])}\n</profile>")
    if with_lyrics or not song.get("profile"):
        lyrics = song["lyrics"].strip()
        if len(lyrics) > max_chars:
            lyrics = lyrics[:max_chars].rsplit("\n", 1)[0] + "\n[... truncated]"
        parts.append(f"<lyrics>\n{lyrics}\n</lyrics>")
    parts.append("</song>")
    return "\n".join(parts)


def build_prompt(songs: list[dict], brief: str, full_lyrics: int = 2, max_chars_per_song: int = 2500) -> str:
    """The first `full_lyrics` songs also get their lyrics; the rest only their profile."""
    refs = "\n\n".join(
        _reference_block(s, i < full_lyrics, max_chars_per_song) for i, s in enumerate(songs)
    )
    return (
        f"<references>\n{refs}\n</references>\n\n"
        f"<brief>\n{brief.strip() or 'Surprise me - write the song these references have in common.'}\n</brief>"
    )


def pick(songs: list[dict], n: int, seed: int | None = None) -> list[dict]:
    rng = random.Random(seed)
    return songs if len(songs) <= n else rng.sample(songs, n)


def generate(
    songs: list[dict],
    brief: str,
    out_dir: Path = Path("output"),
    effort: str = "high",
    backend: str = "claude-code",
    full_lyrics: int = 2,
) -> Path:
    prompt = build_prompt(songs, brief, full_lyrics)
    text = llm.complete(SYSTEM, prompt, effort=effort, backend=backend, stream=True)

    title = re.search(r"^#\s+(.+)$", text, re.M)
    slug = re.sub(r"[^a-z0-9]+", "-", (title.group(1) if title else "song").lower()).strip("-")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{slug[:50]}.md"
    refs = "\n".join(f"- {s['name']} — {', '.join(s['artists'])}" for s in songs)
    path.write_text(
        f"{text}\n\n---\n**Brief:** {brief or '(none)'}\n\n**References:**\n{refs}\n",
        encoding="utf-8",
    )
    return path
