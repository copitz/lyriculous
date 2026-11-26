"""Musical metadata: tempo / key / time signature and genre tags.

Spotify's audio-features endpoint is closed to new apps, so we combine:
- GetSongBPM (https://getsongbpm.com/api): tempo, key, time signature.
  Free, needs GETSONGBPM_API_KEY, and requires a visible backlink to getsongbpm.com
  if you publish anything built on it.
- Last.fm (https://www.last.fm/api): crowd-sourced tags -> genres / moods.
- Spotify artist genres as a last resort.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from .http import session, throttle

# Tags on Last.fm that say nothing about genre/mood.
_NOISE_TAGS = {
    "seen live", "favorites", "favourite", "favorite", "my favorite", "love",
    "awesome", "beautiful", "spotify", "albums i own", "under 2000 listeners",
}


@dataclass
class Features:
    tempo: float | None = None
    musical_key: str | None = None
    time_sig: str | None = None
    genres: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)


def getsongbpm(name: str, artist: str) -> dict | None:
    key = os.getenv("GETSONGBPM_API_KEY")
    if not key:
        return None
    throttle("getsongbpm", 1.0)
    r = session().get(
        "https://api.getsong.co/search/",
        params={"type": "both", "lookup": f"song:{name} artist:{artist}"},
        headers={"X-API-KEY": key},
        timeout=20,
    )
    if r.status_code != 200:
        return None
    results = r.json().get("search")
    if not isinstance(results, list) or not results:  # {"error": "no result"} on miss
        return None
    # Prefer the result whose artist actually matches.
    a = artist.casefold()
    best = next(
        (x for x in results if a in ((x.get("artist") or {}).get("name") or "").casefold()),
        results[0],
    )
    return best


def lastfm_tags(name: str, artist: str, limit: int = 6) -> list[str]:
    key = os.getenv("LASTFM_API_KEY")
    if not key:
        return []

    def call(method: str, **params) -> list[dict]:
        throttle("lastfm", 0.25)
        r = session().get(
            "https://ws.audioscrobbler.com/2.0/",
            params={"method": method, "api_key": key, "format": "json", "autocorrect": 1, **params},
            timeout=20,
        )
        if r.status_code != 200:
            return []
        tags = (r.json().get("toptags") or {}).get("tag") or []
        return tags if isinstance(tags, list) else [tags]

    tags = call("track.gettoptags", track=name, artist=artist)
    if len(tags) < 2:  # obscure tracks often have no tags; fall back to the artist
        tags += call("artist.gettoptags", artist=artist)
    out: list[str] = []
    for t in tags:
        n = (t.get("name") or "").strip().lower()
        if n and n not in _NOISE_TAGS and n not in out and not n.isdigit():
            out.append(n)
    return out[:limit]


def _float(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def lookup(name: str, artist: str, spotify_genres: list[str] | None = None) -> Features:
    f = Features()

    if gsb := getsongbpm(name, artist):
        f.tempo = _float(gsb.get("tempo"))
        f.musical_key = gsb.get("key_of") or None
        f.time_sig = gsb.get("time_sig") or None
        f.genres += [g.lower() for g in (gsb.get("artist") or {}).get("genres") or []]
        f.providers.append("getsongbpm")

    if tags := lastfm_tags(name, artist):
        f.genres += [t for t in tags if t not in f.genres]
        f.providers.append("lastfm")

    if spotify_genres:
        f.genres += [g for g in spotify_genres if g not in f.genres]
        f.providers.append("spotify")

    return f
