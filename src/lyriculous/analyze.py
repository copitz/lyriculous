"""Analyze each song once: Claude writes a compact craft profile that's stored in the DB.

Profiles describe *how* a song is written (themes, imagery, rhyme, meter, structure ...)
so that `generate` can send short profiles instead of full lyrics, and so you can
search your library by theme or technique.
"""

from __future__ import annotations

import json

from . import llm

PROFILE_FIELDS = {
    "summary": "1-2 sentences: what the song is about and how it feels.",
    "themes": "3-6 short theme labels, e.g. 'leaving home', 'jealousy'.",
    "imagery": "3-6 recurring image domains, e.g. 'weather', 'driving at night'.",
    "mood": "2-4 mood words.",
    "point_of_view": "Who speaks to whom, e.g. 'first person to an ex-lover (you)'.",
    "diction": "Register and vocabulary, e.g. 'plain conversational, regional slang'.",
    "structure": "Section order, e.g. 'V1 PC C V2 PC C B C C'.",
    "rhyme": "Rhyme scheme(s) and types (perfect, slant, internal, none) and density.",
    "meter": "Line lengths, syllable rhythm, phrasing.",
    "hook": "Where the hook sits and how it works - describe it, quote at most 5 words.",
    "techniques": "3-6 signature craft moves worth learning from.",
}

_LIST_FIELDS = {"themes", "imagery", "mood", "techniques"}

_profile_schema = {
    "type": "object",
    "properties": {
        "ref": {"type": "string"},
        **{
            k: ({"type": "array", "items": {"type": "string"}} if k in _LIST_FIELDS else {"type": "string"})
            for k in PROFILE_FIELDS
        },
    },
    "required": ["ref", *PROFILE_FIELDS],
    "additionalProperties": False,
}

SCHEMA = {
    "type": "object",
    "properties": {"songs": {"type": "array", "items": _profile_schema}},
    "required": ["songs"],
    "additionalProperties": False,
}

SYSTEM = """\
You are a songwriting teacher analysing songs for a student's reference library.
For each song you get, write a craft profile: describe how the song is built so the
student can learn from it. Be specific and concrete; avoid generic praise.
Describe rather than quote: never quote more than 5 consecutive words from a lyric.
Return one profile per song, with `ref` set to the song's ref attribute.

Fields:
""" + "\n".join(f"- {k}: {v}" for k, v in PROFILE_FIELDS.items())


def _song_block(ref: str, song: dict) -> str:
    meta = []
    if song.get("musical_key"):
        meta.append(f"key {song['musical_key']}")
    if song.get("tempo"):
        meta.append(f"{song['tempo']:.0f} BPM")
    if song.get("genres"):
        meta.append("tags: " + ", ".join(song["genres"][:5]))
    return (
        f'<song ref="{ref}" title="{song["name"]}" artist="{", ".join(song["artists"])}"'
        f' meta="{"; ".join(meta)}">\n{song["lyrics"].strip()}\n</song>'
    )


def analyze_batch(songs: list[dict], *, backend: str, effort: str) -> dict[str, dict]:
    """Returns {track_id: profile} for the songs Claude profiled."""
    refs = {f"s{i}": s for i, s in enumerate(songs, 1)}
    prompt = "\n\n".join(_song_block(r, s) for r, s in refs.items())
    out = llm.complete(SYSTEM, prompt, effort=effort, backend=backend, schema=SCHEMA)
    profiles = {}
    for p in out.get("songs", []):
        song = refs.get(p.pop("ref", None))
        if song:
            profiles[song["id"]] = p
    return profiles


def profile_to_text(p: dict) -> str:
    """Compact, prompt-friendly rendering of a stored profile."""
    lines = []
    for k in PROFILE_FIELDS:
        v = p.get(k)
        if not v:
            continue
        lines.append(f"{k}: {', '.join(v) if isinstance(v, list) else v}")
    return "\n".join(lines)


def profile_json(p: dict) -> str:
    return json.dumps(p, ensure_ascii=False)
