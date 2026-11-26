"""MusicBrainz (https://musicbrainz.org): free, open music metadata, no API key.

What it adds that the other sources don't:
- writers (lyricist / composer / writer credits from the *work*, i.e. the song itself)
- the song's language
- the original release year (from the album's first release, not the remaster)
- curated genres (recording -> album -> artist, whichever is populated first)

MusicBrainz has no tempo/key data (AcousticBrainz shut down in 2022).

API etiquette: at most 1 request/second and a descriptive User-Agent. MusicBrainz asks
for contact info in the User-Agent; set MUSICBRAINZ_CONTACT (a URL or email) in .env if
you want to include one. It's sent only to MusicBrainz.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from .http import USER_AGENT, session, throttle

BASE = "https://musicbrainz.org/ws/2"
_VERSION_WORDS = ("live", "demo", "remix", "instrumental", "acoustic", "karaoke", "cover", "edit")
_artist_genre_cache: dict[str, list[str]] = {}


@dataclass
class MBInfo:
    status: str  # found | not_found
    recording_mbid: str | None = None
    work_mbid: str | None = None
    year: int | None = None
    language: str | None = None  # ISO 639-3, e.g. "eng"
    writers: list[dict] = field(default_factory=list)  # [{"name":..., "role": "lyricist"}]
    genres: list[str] = field(default_factory=list)


def _get(path: str, **params) -> dict | None:
    ua = USER_AGENT
    if contact := os.getenv("MUSICBRAINZ_CONTACT"):
        ua = f"lyriculous/0.1 ( {contact} )"
    throttle("musicbrainz", 1.1)
    r = session().get(f"{BASE}/{path}", params={**params, "fmt": "json"},
                      headers={"User-Agent": ua}, timeout=30)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def _q(s: str) -> str:
    """Escape a value for a Lucene phrase query."""
    return '"' + re.sub(r'([\\"])', r"\\\1", s) + '"'


def _candidates(name: str, artist: str, album: str | None, isrc: str | None) -> list[dict]:
    if isrc:
        data = _get(f"isrc/{isrc}", inc="artist-credits")
        if data and data.get("recordings"):
            return data["recordings"]
    queries = []
    if album:
        queries.append(f"recording:{_q(name)} AND artist:{_q(artist)} AND release:{_q(album)}")
    queries.append(f"recording:{_q(name)} AND artist:{_q(artist)}")
    for q in queries:
        data = _get("recording", query=q, limit=10)
        recs = [r for r in (data or {}).get("recordings", []) if r.get("score", 100) >= 85]
        if recs:
            return recs
    return []


def _rank(recs: list[dict], name: str, artist: str, duration_ms: int | None) -> list[dict]:
    """Plausible matches, best first: studio version, closest length, right artist."""
    name_l, artist_l = name.casefold(), artist.casefold()

    def cost(r: dict) -> float:
        c = 0.0
        if duration_ms and r.get("length"):
            c += abs(r["length"] - duration_ms) / 1000
        else:
            c += 30
        dis = (r.get("disambiguation") or "").casefold()
        if any(w in dis and w not in name_l for w in _VERSION_WORDS):
            c += 120
        credits = " ".join(a.get("name", "") for a in r.get("artist-credit", [])).casefold()
        if artist_l not in credits:
            c += 300
        return c

    return sorted((r for r in recs if cost(r) < 300), key=cost)


def _performance_work(recording: dict) -> dict | None:
    return next((r["work"] for r in recording.get("relations", [])
                 if r.get("type") == "performance" and r.get("work")), None)


def _genre_names(entity: dict, limit: int = 6) -> list[str]:
    gs = sorted(entity.get("genres") or [], key=lambda g: -g.get("count", 0))
    return [g["name"] for g in gs[:limit]]


def lookup(name: str, artist: str, album: str | None, duration_ms: int | None,
           isrc: str | None) -> MBInfo:
    ranked = _rank(_candidates(name, artist, album, isrc), name, artist, duration_ms)
    if not ranked:
        return MBInfo("not_found")
    rec = ranked[0]

    full = _get(f"recording/{rec['id']}",
                inc="releases release-groups work-rels artist-credits genres") or {}
    info = MBInfo("found", recording_mbid=rec["id"])

    # Original year: earliest first-release-date of any album/single/EP it appeared on.
    groups = {}
    for rel in full.get("releases", []):
        rg = rel.get("release-group") or {}
        if rg.get("id"):
            groups[rg["id"]] = rg
    dated = sorted(
        (rg["first-release-date"], rg) for rg in groups.values()
        if rg.get("first-release-date") and rg.get("primary-type") in ("Album", "Single", "EP", None)
    )
    if dated:
        info.year = int(dated[0][0][:4])

    # Genres: recording, else the matching album, else the earliest release-group, else artist.
    info.genres = _genre_names(full)
    if not info.genres and groups:
        rg = next((g for g in groups.values() if album and g.get("title", "").casefold() == album.casefold()),
                  dated[0][1] if dated else next(iter(groups.values())))
        info.genres = _genre_names(_get(f"release-group/{rg['id']}", inc="genres") or {})
    if not info.genres:
        credits = full.get("artist-credit") or rec.get("artist-credit") or []
        if credits and (aid := (credits[0].get("artist") or {}).get("id")):
            if aid not in _artist_genre_cache:
                _artist_genre_cache[aid] = _genre_names(_get(f"artist/{aid}", inc="genres") or {})
            info.genres = _artist_genre_cache[aid]

    # Work (the composition): language and songwriters.
    # Not every recording (e.g. a remaster) is linked to its work; try the next matches.
    work = _performance_work(full)
    for alt in ranked[1:4]:
        if work:
            break
        work = _performance_work(_get(f"recording/{alt['id']}", inc="work-rels") or {})
    if work:
        info.work_mbid = work["id"]
        langs = work.get("languages") or ([work["language"]] if work.get("language") else [])
        info.language = next((lang for lang in langs if lang != "zxx"), None)  # zxx = no lyrics
        w = _get(f"work/{work['id']}", inc="artist-rels") or {}
        seen = set()
        for r in w.get("relations", []):
            if r.get("type") in ("writer", "lyricist", "composer") and r.get("artist"):
                key = (r["artist"]["name"], r["type"])
                if key not in seen:
                    seen.add(key)
                    info.writers.append({"name": r["artist"]["name"], "role": r["type"]})
    return info


def writers_text(writers: list[dict]) -> str:
    """'A, B (lyrics); C (music)' style summary."""
    by_role: dict[str, list[str]] = {}
    for w in writers:
        by_role.setdefault(w["role"], []).append(w["name"])
    label = {"writer": "", "lyricist": " (lyrics)", "composer": " (music)"}
    return "; ".join(", ".join(names) + label.get(role, f" ({role})") for role, names in by_role.items())
