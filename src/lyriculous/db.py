"""SQLite storage for tracks, lyrics and musical metadata."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

DEFAULT_DB = Path("data/library.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id          TEXT PRIMARY KEY,          -- Spotify track id
    name        TEXT NOT NULL,
    artists     TEXT NOT NULL,             -- JSON list of names
    artist_ids  TEXT NOT NULL,             -- JSON list of Spotify artist ids
    album       TEXT,
    duration_ms INTEGER,
    isrc        TEXT
);

-- Where a track came from: 'liked' or 'playlist:<name>'
CREATE TABLE IF NOT EXISTS track_sources (
    track_id TEXT NOT NULL REFERENCES tracks(id),
    source   TEXT NOT NULL,
    PRIMARY KEY (track_id, source)
);

CREATE TABLE IF NOT EXISTS lyrics (
    track_id     TEXT PRIMARY KEY REFERENCES tracks(id),
    status       TEXT NOT NULL,            -- found | not_found | instrumental | error
    plain        TEXT,
    synced       TEXT,
    provider     TEXT,
    fetched_at   TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS features (
    track_id     TEXT PRIMARY KEY REFERENCES tracks(id),
    tempo        REAL,
    musical_key  TEXT,                     -- e.g. "Em", "F#"
    time_sig     TEXT,
    genres       TEXT,                     -- JSON list of tags
    providers    TEXT,                     -- JSON list of sources used
    fetched_at   TEXT DEFAULT CURRENT_TIMESTAMP
);

-- MusicBrainz match (see musicbrainz.py)
CREATE TABLE IF NOT EXISTS musicbrainz (
    track_id        TEXT PRIMARY KEY REFERENCES tracks(id),
    status          TEXT NOT NULL,         -- found | not_found | error
    recording_mbid  TEXT,
    work_mbid       TEXT,
    year            INTEGER,               -- original release year
    language        TEXT,                  -- ISO 639-3, e.g. "eng"
    writers         TEXT,                  -- JSON [{"name", "role"}]
    genres          TEXT,                  -- JSON list
    fetched_at      TEXT DEFAULT CURRENT_TIMESTAMP
);

-- Craft profile written once per song by Claude (see analyze.py)
CREATE TABLE IF NOT EXISTS profiles (
    track_id     TEXT PRIMARY KEY REFERENCES tracks(id),
    profile      TEXT NOT NULL,            -- JSON object
    model        TEXT,
    analyzed_at  TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def connect(path: Path = DEFAULT_DB) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def upsert_track(conn: sqlite3.Connection, track: dict, source: str) -> None:
    conn.execute(
        """INSERT INTO tracks (id, name, artists, artist_ids, album, duration_ms, isrc)
           VALUES (:id, :name, :artists, :artist_ids, :album, :duration_ms, :isrc)
           ON CONFLICT(id) DO UPDATE SET
             name=excluded.name, artists=excluded.artists, artist_ids=excluded.artist_ids,
             album=excluded.album, duration_ms=excluded.duration_ms,
             isrc=COALESCE(excluded.isrc, tracks.isrc)""",
        {
            **track,
            "artists": json.dumps(track["artists"]),
            "artist_ids": json.dumps(track["artist_ids"]),
        },
    )
    conn.execute(
        "INSERT OR IGNORE INTO track_sources (track_id, source) VALUES (?, ?)",
        (track["id"], source),
    )


def save_lyrics(conn, track_id: str, status: str, plain=None, synced=None, provider=None):
    conn.execute(
        """INSERT OR REPLACE INTO lyrics (track_id, status, plain, synced, provider)
           VALUES (?, ?, ?, ?, ?)""",
        (track_id, status, plain, synced, provider),
    )


def save_features(conn, track_id: str, tempo, musical_key, time_sig, genres, providers):
    conn.execute(
        """INSERT OR REPLACE INTO features
           (track_id, tempo, musical_key, time_sig, genres, providers)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (track_id, tempo, musical_key, time_sig, json.dumps(genres), json.dumps(providers)),
    )


def save_musicbrainz(conn, track_id: str, info) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO musicbrainz
           (track_id, status, recording_mbid, work_mbid, year, language, writers, genres)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (track_id, info.status, info.recording_mbid, info.work_mbid, info.year,
         info.language, json.dumps(info.writers), json.dumps(info.genres)),
    )


def save_profile(conn, track_id: str, profile_json: str, model: str):
    conn.execute(
        "INSERT OR REPLACE INTO profiles (track_id, profile, model) VALUES (?, ?, ?)",
        (track_id, profile_json, model),
    )


def tracks_to_analyze(conn, redo: bool = False) -> list[dict]:
    """Tracks with lyrics but (unless redo) no profile yet."""
    rows = conn.execute(
        f"""SELECT t.id, t.name, t.artists, l.plain AS lyrics,
                   f.tempo, f.musical_key, f.genres
            FROM tracks t
            JOIN lyrics l ON l.track_id = t.id AND l.status = 'found'
            LEFT JOIN features f ON f.track_id = t.id
            {'' if redo else 'WHERE t.id NOT IN (SELECT track_id FROM profiles)'}
            ORDER BY t.name"""
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["artists"] = json.loads(d["artists"])
        d["genres"] = json.loads(d["genres"]) if d["genres"] else []
        out.append(d)
    return out


def tracks_missing(conn, table: str, retry_failed: bool = False) -> list[sqlite3.Row]:
    """Tracks with no row in `table` (or, with retry_failed, a non-'found' lyrics row)."""
    assert table in ("lyrics", "features", "musicbrainz")
    extra = ""
    if retry_failed and table in ("lyrics", "musicbrainz"):
        extra = " OR x.status IN ('not_found', 'error')"
    return conn.execute(
        f"""SELECT t.* FROM tracks t LEFT JOIN {table} x ON x.track_id = t.id
            WHERE x.track_id IS NULL{extra} ORDER BY t.name"""
    ).fetchall()


def songs_for_generation(
    conn,
    source: str | None = None,
    artist: str | None = None,
    genre: str | None = None,
    key: str | None = None,
    min_bpm: float | None = None,
    max_bpm: float | None = None,
    about: str | None = None,
    writer: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
) -> list[dict]:
    """Songs that have lyrics, filtered by the given criteria.

    `about` matches words anywhere in the craft profile (themes, imagery, mood,
    techniques ...), e.g. "leaving home" or "internal rhyme"; all words must match.
    """
    where = ["l.status = 'found'"]
    params: list = []
    if about:
        for word in about.lower().split():
            where.append("LOWER(p.profile) LIKE ?")
            params.append(f"%{word}%")
    if source:
        where.append("t.id IN (SELECT track_id FROM track_sources WHERE source LIKE ?)")
        params.append(f"%{source}%")
    if artist:
        where.append("t.artists LIKE ?")
        params.append(f"%{artist}%")
    if genre:
        where.append("(LOWER(f.genres) LIKE ? OR LOWER(m.genres) LIKE ?)")
        params += [f"%{genre.lower()}%"] * 2
    if writer:
        where.append("LOWER(m.writers) LIKE ?")
        params.append(f"%{writer.lower()}%")
    if year_from is not None:
        where.append("m.year >= ?")
        params.append(year_from)
    if year_to is not None:
        where.append("m.year <= ?")
        params.append(year_to)
    if key:
        where.append("f.musical_key = ?")
        params.append(key)
    if min_bpm is not None:
        where.append("f.tempo >= ?")
        params.append(min_bpm)
    if max_bpm is not None:
        where.append("f.tempo <= ?")
        params.append(max_bpm)

    rows = conn.execute(
        f"""SELECT t.id, t.name, t.artists, t.album, l.plain AS lyrics,
                   f.tempo, f.musical_key, f.time_sig, f.genres, p.profile,
                   m.year, m.language, m.writers, m.genres AS mb_genres
            FROM tracks t
            JOIN lyrics l ON l.track_id = t.id
            LEFT JOIN features f ON f.track_id = t.id
            LEFT JOIN profiles p ON p.track_id = t.id
            LEFT JOIN musicbrainz m ON m.track_id = t.id
            WHERE {' AND '.join(where)}""",
        params,
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["artists"] = json.loads(d["artists"])
        # Merge genre sources: MusicBrainz (curated) first, then GetSongBPM / Last.fm tags.
        genres = json.loads(d.pop("mb_genres") or "[]")
        genres += [g for g in json.loads(d["genres"] or "[]") if g not in genres]
        d["genres"] = genres
        d["writers"] = json.loads(d["writers"]) if d["writers"] else []
        d["profile"] = json.loads(d["profile"]) if d["profile"] else None
        out.append(d)
    return out
