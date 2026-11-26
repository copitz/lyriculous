"""Lyrics lookup via LRCLIB (https://lrclib.net) - free, no API key."""

from __future__ import annotations

from dataclasses import dataclass

from .http import session, throttle

BASE = "https://lrclib.net/api"


@dataclass
class LyricsResult:
    status: str  # found | not_found | instrumental
    plain: str | None = None
    synced: str | None = None


def _from_record(rec: dict) -> LyricsResult:
    if rec.get("instrumental"):
        return LyricsResult("instrumental")
    plain = rec.get("plainLyrics")
    if plain:
        return LyricsResult("found", plain, rec.get("syncedLyrics"))
    return LyricsResult("not_found")


def fetch(name: str, artist: str, album: str | None, duration_ms: int | None) -> LyricsResult:
    s = session()

    # 1) Exact signature match (fast, most accurate).
    params = {"track_name": name, "artist_name": artist}
    if album:
        params["album_name"] = album
    if duration_ms:
        params["duration"] = round(duration_ms / 1000)
    throttle("lrclib", 0.3)
    r = s.get(f"{BASE}/get", params=params, timeout=20)
    if r.status_code == 200:
        res = _from_record(r.json())
        if res.status != "not_found":
            return res
    elif r.status_code != 404:
        r.raise_for_status()

    # 2) Fuzzy search; prefer a hit whose duration is close to ours.
    throttle("lrclib", 0.3)
    r = s.get(f"{BASE}/search", params={"track_name": name, "artist_name": artist}, timeout=20)
    r.raise_for_status()
    hits = [h for h in r.json() if h.get("plainLyrics") or h.get("instrumental")]
    if not hits:
        return LyricsResult("not_found")
    if duration_ms:
        hits.sort(key=lambda h: abs((h.get("duration") or 0) - duration_ms / 1000))
    return _from_record(hits[0])
