"""Command line interface.

    lyriculous sync [--no-liked] [--playlist NAME ...]   # Spotify -> data/library.db
    lyriculous lyrics [--retry]                          # fetch lyrics (LRCLIB)
    lyriculous enrich                                    # BPM / key / genre tags
    lyriculous analyze                                   # craft profile per song (once)
    lyriculous stats                                     # what's in the database
    lyriculous generate "a breakup song set at a gas station" [filters]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from . import db


def cmd_sync(args, conn):
    from . import spotify

    sp = spotify.client()
    n = 0
    if not args.no_liked:
        print("Fetching liked songs ...")
        for t in spotify.liked_songs(sp):
            db.upsert_track(conn, t, "liked")
            n += 1
        conn.commit()
        print(f"  {n} liked songs")

    if args.playlists is not None:
        wanted = {p.casefold() for p in args.playlists}
        for p in spotify.my_playlists(sp):
            if wanted and p["name"].casefold() not in wanted:
                continue
            if not p["_owned"]:
                print(f"  skip '{p['name']}' (not yours - Spotify only returns items of own/collab playlists)")
                continue
            count = 0
            for t in spotify.playlist_tracks(sp, p["id"]):
                db.upsert_track(conn, t, f"playlist:{p['name']}")
                count += 1
            conn.commit()
            print(f"  playlist '{p['name']}': {count} tracks")


def cmd_lyrics(args, conn):
    from . import lyrics

    todo = db.tracks_missing(conn, "lyrics", retry_failed=args.retry)
    print(f"Fetching lyrics for {len(todo)} tracks ...")
    found = 0
    for i, t in enumerate(todo, 1):
        artist = json.loads(t["artists"])[0]
        try:
            res = lyrics.fetch(t["name"], artist, t["album"], t["duration_ms"])
            db.save_lyrics(conn, t["id"], res.status, res.plain, res.synced, "lrclib")
            found += res.status == "found"
            mark = {"found": "+", "instrumental": "~"}.get(res.status, "-")
        except Exception as e:  # network hiccup: record and keep going
            db.save_lyrics(conn, t["id"], "error", provider=f"lrclib: {e}")
            mark = "!"
        print(f"  [{i}/{len(todo)}] {mark} {artist} – {t['name']}")
        if i % 20 == 0:
            conn.commit()
    conn.commit()
    print(f"Done: {found}/{len(todo)} found.")


def cmd_enrich(args, conn):
    if args.only in (None, "bpm"):
        _enrich_bpm_tags(args, conn)
    if args.only == "musicbrainz" or (args.only is None and _musicbrainz_enabled(args)):
        _enrich_musicbrainz(args, conn)
    elif args.only is None:
        print("MusicBrainz lookup is off (slow: ~4 s per song). "
              "Enable with --musicbrainz or MUSICBRAINZ_ENABLED=true in .env.")


def _musicbrainz_enabled(args) -> bool:
    import os

    env = os.getenv("MUSICBRAINZ_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
    return args.musicbrainz or env


def _enrich_musicbrainz(args, conn):
    from . import musicbrainz

    todo = db.tracks_missing(conn, "musicbrainz", retry_failed=args.retry)
    print(f"MusicBrainz: looking up {len(todo)} tracks (max 1 request/s, ~4 s per track) ...")
    for i, t in enumerate(todo, 1):
        artist = json.loads(t["artists"])[0]
        try:
            info = musicbrainz.lookup(t["name"], artist, t["album"], t["duration_ms"], t["isrc"])
        except Exception as e:  # recorded as error; retried with --retry
            db.save_musicbrainz(conn, t["id"], musicbrainz.MBInfo("error"))
            print(f"  [{i}/{len(todo)}] ! {artist} – {t['name']}: {e}")
            continue
        db.save_musicbrainz(conn, t["id"], info)
        if info.status == "found":
            bits = [str(info.year or "?"), info.language or "", musicbrainz.writers_text(info.writers)[:60]]
            print(f"  [{i}/{len(todo)}] + {artist} – {t['name']}  {' | '.join(b for b in bits if b)}")
        else:
            print(f"  [{i}/{len(todo)}] - {artist} – {t['name']}")
        if i % 10 == 0:
            conn.commit()
    conn.commit()


def _enrich_bpm_tags(args, conn):
    import os

    from . import metadata, spotify

    if not (os.getenv("GETSONGBPM_API_KEY") or os.getenv("LASTFM_API_KEY")):
        print("Hint: set GETSONGBPM_API_KEY and/or LASTFM_API_KEY in .env for tempo/key/genres.")
    sp = spotify.client() if args.spotify_genres else None
    genre_cache: dict[str, list[str]] = {}

    todo = db.tracks_missing(conn, "features")
    print(f"Enriching {len(todo)} tracks ...")
    for i, t in enumerate(todo, 1):
        artist = json.loads(t["artists"])[0]
        sp_genres: list[str] = []
        if sp and (ids := json.loads(t["artist_ids"])):
            if ids[0] not in genre_cache:
                genre_cache[ids[0]] = spotify.artist_genres(sp, ids[0])
            sp_genres = genre_cache[ids[0]]
        try:
            f = metadata.lookup(t["name"], artist, sp_genres)
        except Exception as e:
            print(f"  [{i}/{len(todo)}] ! {artist} – {t['name']}: {e}")
            continue
        db.save_features(conn, t["id"], f.tempo, f.musical_key, f.time_sig, f.genres, f.providers)
        bits = [x for x in (f.musical_key, f"{f.tempo:.0f}bpm" if f.tempo else None) if x]
        print(f"  [{i}/{len(todo)}] {artist} – {t['name']}  {' '.join(bits)}  {', '.join(f.genres[:3])}")
        if i % 20 == 0:
            conn.commit()
    conn.commit()


def cmd_analyze(args, conn):
    from . import analyze, llm

    todo = db.tracks_to_analyze(conn, redo=args.redo)
    if args.limit:
        todo = todo[: args.limit]
    if not todo:
        print("Nothing to analyze (need songs with lyrics; use --redo to re-analyze).")
        return
    batches = [todo[i : i + args.batch] for i in range(0, len(todo), args.batch)]
    print(f"Analyzing {len(todo)} songs in {len(batches)} batches of up to {args.batch} ...")
    done = 0
    for b, batch in enumerate(batches, 1):
        try:
            profiles = analyze.analyze_batch(batch, backend=args.backend, effort=args.effort)
        except Exception as e:  # keep going; failed songs are retried next run
            print(f"  batch {b}/{len(batches)} failed: {e}")
            continue
        for song in batch:
            p = profiles.get(song["id"])
            mark = "+" if p else "-"
            if p:
                db.save_profile(conn, song["id"], analyze.profile_json(p), llm.MODEL)
                done += 1
            themes = ", ".join((p or {}).get("themes", [])[:3])
            print(f"  [{b}/{len(batches)}] {mark} {song['artists'][0]} – {song['name']}  {themes}")
        conn.commit()  # after every batch, so an interrupted run loses little
    print(f"Done: {done}/{len(todo)} profiled.")


def cmd_stats(args, conn):
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    print(f"tracks:         {q('SELECT COUNT(*) FROM tracks')}")
    for status, n in conn.execute("SELECT status, COUNT(*) FROM lyrics GROUP BY status"):
        print(f"lyrics {status + ':':<13}{n}")
    print(f"with tempo/key: {q('SELECT COUNT(*) FROM features WHERE tempo IS NOT NULL')}")
    mb_found = q("SELECT COUNT(*) FROM musicbrainz WHERE status = 'found'")
    print(f"musicbrainz:    {mb_found} matched")
    writers: dict[str, int] = {}
    for (w,) in conn.execute("SELECT writers FROM musicbrainz WHERE status = 'found'"):
        for name in {x["name"] for x in json.loads(w or "[]")}:
            writers[name] = writers.get(name, 0) + 1
    if writers:
        top = sorted(writers.items(), key=lambda kv: -kv[1])[:10]
        print("top writers: " + ", ".join(f"{n} ({c})" for n, c in top))
    print(f"profiled:       {q('SELECT COUNT(*) FROM profiles')}")
    themes: dict[str, int] = {}
    for (p,) in conn.execute("SELECT profile FROM profiles"):
        for t in json.loads(p).get("themes", []):
            themes[t.lower()] = themes.get(t.lower(), 0) + 1
    if themes:
        top = sorted(themes.items(), key=lambda kv: -kv[1])[:15]
        print("top themes: " + ", ".join(f"{t} ({n})" for t, n in top))
    print("sources:")
    for src, n in conn.execute("SELECT source, COUNT(*) FROM track_sources GROUP BY source ORDER BY 2 DESC"):
        print(f"  {n:>5}  {src}")
    tags: dict[str, int] = {}
    for (g,) in conn.execute("SELECT genres FROM features"):
        for tag in json.loads(g or "[]"):
            tags[tag] = tags.get(tag, 0) + 1
    if tags:
        top = sorted(tags.items(), key=lambda kv: -kv[1])[:15]
        print("top tags: " + ", ".join(f"{t} ({n})" for t, n in top))


def cmd_generate(args, conn):
    from . import generate

    songs = db.songs_for_generation(
        conn, source=args.source, artist=args.artist, genre=args.genre,
        key=args.key, min_bpm=args.min_bpm, max_bpm=args.max_bpm, about=args.about,
        writer=args.writer, year_from=args.years[0], year_to=args.years[1],
    )
    if not songs:
        sys.exit("No songs with lyrics match those filters. Run `sync` and `lyrics` first, or loosen filters.")
    chosen = generate.pick(songs, args.n, args.seed)
    print(f"Using {len(chosen)} of {len(songs)} matching songs as references:")
    for i, s in enumerate(chosen):
        sent = "profile" if s["profile"] else "lyrics"
        if s["profile"] and i < args.full_lyrics:
            sent = "profile + lyrics"
        print(f"  - {', '.join(s['artists'])} – {s['name']}  ({sent})")
    print()
    if args.dry_run:
        print(generate.build_prompt(chosen, args.brief, args.full_lyrics))
        return
    path = generate.generate(chosen, args.brief, effort=args.effort, backend=args.backend,
                             full_lyrics=args.full_lyrics)
    print(f"\nSaved to {path}")


def _year_range(s: str) -> tuple[int | None, int | None]:
    a, sep, b = s.partition("-")
    try:
        lo = int(a) if a else None
        hi = (int(b) if b else None) if sep else lo
    except ValueError:
        raise argparse.ArgumentTypeError("use e.g. 1970-1979, 1990- or -1965") from None
    return lo, hi


def main(argv: list[str] | None = None) -> None:
    load_dotenv()
    p = argparse.ArgumentParser(prog="lyriculous", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", type=Path, default=db.DEFAULT_DB)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sync", help="import liked songs / playlists from Spotify")
    s.add_argument("--no-liked", action="store_true", help="skip liked songs")
    s.add_argument("--playlist", dest="playlists", action="append", nargs="?", const=None,
                   help="import playlists; repeat with a name to pick specific ones, "
                        "or pass bare --playlist for all of yours")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("lyrics", help="fetch lyrics for tracks that don't have them yet")
    s.add_argument("--retry", action="store_true", help="also retry not_found / error tracks")
    s.set_defaults(func=cmd_lyrics)

    s = sub.add_parser("enrich", help="fetch tempo, key and genre tags")
    s.add_argument("--spotify-genres", action="store_true", help="also query Spotify artist genres")
    s.add_argument("--musicbrainz", action="store_true",
                   help="also look up writers / year / language on MusicBrainz (off by default; slow)")
    s.add_argument("--only", choices=["bpm", "musicbrainz"],
                   help="run just one source: bpm (GetSongBPM + Last.fm) or musicbrainz")
    s.add_argument("--retry", action="store_true", help="retry tracks MusicBrainz didn't find")
    s.set_defaults(func=cmd_enrich)

    backend_help = ("claude-code: `claude -p` on your Claude subscription (default); "
                    "api: Anthropic API with ANTHROPIC_API_KEY")

    s = sub.add_parser("analyze", help="have Claude write a craft profile for each song (once)")
    s.add_argument("--batch", type=int, default=5, help="songs per Claude call (default 5)")
    s.add_argument("--limit", type=int, help="only analyze this many songs this run")
    s.add_argument("--redo", action="store_true", help="re-analyze songs that already have a profile")
    s.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    s.add_argument("--backend", default="claude-code", choices=["claude-code", "api"], help=backend_help)
    s.set_defaults(func=cmd_analyze)

    sub.add_parser("stats", help="summarise the database").set_defaults(func=cmd_stats)

    s = sub.add_parser("generate", help="write a new song with Claude")
    s.add_argument("brief", nargs="?", default="", help="what the song should be about / feel like")
    s.add_argument("-n", type=int, default=10, help="number of reference songs (default 10)")
    s.add_argument("--source", help="only songs from a source, e.g. 'liked' or a playlist name")
    s.add_argument("--artist")
    s.add_argument("--genre", help="match a genre/mood tag, e.g. 'indie folk'")
    s.add_argument("--key", help="exact key as stored, e.g. 'Em'")
    s.add_argument("--min-bpm", type=float)
    s.add_argument("--max-bpm", type=float)
    s.add_argument("--seed", type=int, help="random seed for reference selection")
    s.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    s.add_argument("--writer", help="songwriter credit from MusicBrainz, e.g. 'Stevie Nicks'")
    s.add_argument("--years", type=_year_range, default=(None, None),
                   help="original release years, e.g. 1970-1979, 1990- or -1965")
    s.add_argument("--about", help="match words in the craft profiles, e.g. 'leaving home'")
    s.add_argument("--full-lyrics", type=int, default=2,
                   help="how many references also include full lyrics (default 2)")
    s.add_argument("--backend", default="claude-code", choices=["claude-code", "api"], help=backend_help)
    s.add_argument("--dry-run", action="store_true", help="print the prompt instead of calling Claude")
    s.set_defaults(func=cmd_generate)

    args = p.parse_args(argv)
    if args.cmd == "sync" and args.playlists is not None:
        args.playlists = [x for x in args.playlists if x]  # [] means "all"
    conn = db.connect(args.db)
    try:
        args.func(args, conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
