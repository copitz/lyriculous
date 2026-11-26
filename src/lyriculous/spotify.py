"""Pull liked songs and playlists from Spotify.

Notes on Spotify's Development Mode (rules since Feb 2026):
- The app owner needs Spotify Premium; at most 5 allow-listed users.
- Playlist *items* are only returned for playlists you own or collaborate on.
  Followed playlists from others come back as metadata only and are skipped.
- Audio features (key/BPM) are not available to new apps -> see metadata.py.
"""

from __future__ import annotations

from collections.abc import Iterator

import spotipy
from spotipy.oauth2 import SpotifyOAuth

SCOPES = "user-library-read playlist-read-private playlist-read-collaborative"


def client() -> spotipy.Spotify:
    # Reads SPOTIPY_CLIENT_ID / SECRET / REDIRECT_URI from the environment.
    # First run opens a browser for login; the token is cached in .cache
    return spotipy.Spotify(
        auth_manager=SpotifyOAuth(scope=SCOPES, open_browser=True),
        requests_timeout=20,
        retries=5,
    )


def _normalize(t: dict | None) -> dict | None:
    if not t or t.get("type", "track") != "track" or not t.get("id"):
        return None  # podcasts episodes, local files, removed tracks
    return {
        "id": t["id"],
        "name": t["name"],
        "artists": [a["name"] for a in t.get("artists", [])],
        "artist_ids": [a["id"] for a in t.get("artists", []) if a.get("id")],
        "album": (t.get("album") or {}).get("name"),
        "duration_ms": t.get("duration_ms"),
        "isrc": (t.get("external_ids") or {}).get("isrc"),
    }


def _paginate(sp: spotipy.Spotify, page: dict) -> Iterator[dict]:
    while page:
        yield from page.get("items", [])
        page = sp.next(page) if page.get("next") else None


def liked_songs(sp: spotipy.Spotify) -> Iterator[dict]:
    for item in _paginate(sp, sp.current_user_saved_tracks(limit=50)):
        if track := _normalize(item.get("track")):
            yield track


def my_playlists(sp: spotipy.Spotify) -> list[dict]:
    me = sp.current_user()["id"]
    playlists = list(_paginate(sp, sp.current_user_playlists(limit=50)))
    for p in playlists:
        p["_owned"] = (p.get("owner") or {}).get("id") == me or p.get("collaborative")
    return playlists


def playlist_tracks(sp: spotipy.Spotify, playlist_id: str) -> Iterator[dict]:
    for item in _paginate(sp, sp.playlist_items(playlist_id, limit=50)):
        # Feb 2026 API renamed 'track' -> 'item'; accept both.
        if track := _normalize(item.get("item") or item.get("track")):
            yield track


def artist_genres(sp: spotipy.Spotify, artist_id: str) -> list[str]:
    """Spotify artist genres (often empty nowadays; Last.fm is the better source)."""
    try:
        return sp.artist(artist_id).get("genres") or []
    except spotipy.SpotifyException:
        return []
