# lyriculous

Collect the lyrics and musical metadata of the songs you love on Spotify, then have
Claude write new, original songs that use them as reference material.

```
Spotify (liked + own playlists) ──► data/library.db ◄── LRCLIB (lyrics)
                                          ▲  ◄── GetSongBPM (BPM / key / time sig)
                                          │  ◄── Last.fm (genre & mood tags)
                                          │  ◄── MusicBrainz (writers, year, language, genres; optional)
                                          ▼
                      analyze ──► Claude ──► craft profile per song
                      generate "brief" ──► Claude ──► output/*.md
```

## Setup

Requires Python 3.11+.

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
cp .env.example .env      # then fill it in (see Configuration)
```

## Configuration

All settings live in `.env`. The file is git-ignored, so your keys never end up in the
repository.

| Setting | Required? | What it's for |
|---|---|---|
| `SPOTIPY_CLIENT_ID`, `SPOTIPY_CLIENT_SECRET` | yes | Read your liked songs and playlists. Create an app at the [Spotify developer dashboard](https://developer.spotify.com/dashboard); this needs Spotify Premium. |
| `SPOTIPY_REDIRECT_URI` | yes | Must match the app's redirect URI exactly. Default: `http://127.0.0.1:8888/callback`. |
| `CLAUDE_BIN` | no | Path to the Claude Code CLI if it isn't found automatically (it checks `PATH`, then the VS Code extension). |
| `ANTHROPIC_API_KEY` | only with `--backend api` | Pay-per-token API access. Without it, `analyze` and `generate` run through Claude Code on your Claude subscription. |
| `GETSONGBPM_API_KEY` | no | Tempo, key and time signature. Free key from [GetSongBPM](https://getsongbpm.com/api). |
| `LASTFM_API_KEY` | no | Genre and mood tags. Key from [Last.fm](https://www.last.fm/api/account/create). |
| `MUSICBRAINZ_ENABLED` | no | `true` to include MusicBrainz in every `enrich` run. Off by default because it's slow (about 4 seconds per song). `enrich --musicbrainz` enables it for a single run. |
| `MUSICBRAINZ_CONTACT` | no | A URL or email that MusicBrainz asks clients to include in requests. It's only sent to musicbrainz.org; this repository's URL works well. |

On the first `sync`, a browser window opens for the Spotify login. The token is cached
in `.cache`, which is also git-ignored.

## Usage

```bash
.venv/bin/lyriculous sync                         # liked songs
.venv/bin/lyriculous sync --no-liked --playlist   # all of your own playlists
.venv/bin/lyriculous sync --playlist "Writing"    # one playlist by name
.venv/bin/lyriculous lyrics                       # fetch missing lyrics (--retry for misses)
.venv/bin/lyriculous enrich                       # BPM / key / tags
.venv/bin/lyriculous enrich --musicbrainz         #   ...plus MusicBrainz
.venv/bin/lyriculous enrich --only musicbrainz    # just one source (or: --only bpm)
.venv/bin/lyriculous analyze                      # Claude writes a craft profile per song, once
.venv/bin/lyriculous analyze --limit 20           #   ...or a few at a time
.venv/bin/lyriculous stats

.venv/bin/lyriculous generate "a road-trip song about leaving home" --genre folk -n 8
.venv/bin/lyriculous generate --source "playlist:Writing" --min-bpm 90 --max-bpm 110
.venv/bin/lyriculous generate "..." --writer "Stevie Nicks" --years 1970-1979
.venv/bin/lyriculous generate "..." --about "leaving home"   # search the craft profiles
.venv/bin/lyriculous generate "..." --full-lyrics 0          # profiles only, no lyrics
.venv/bin/lyriculous generate "..." --dry-run     # show the prompt without calling Claude
```

`analyze` stores a profile per song: summary, themes, imagery, mood, point of view,
diction, structure, rhyme, meter, hook and techniques. After that, `generate` sends each
reference's profile, plus the full lyrics of only the first two (`--full-lyrics`). Songs
that haven't been analyzed yet are still sent with their full lyrics.

Each generated song is saved to `output/` with a title, a suggested key, BPM and chord
progressions, lyrics split into labelled sections, and craft notes that name which
reference songs influenced it.

### What is sent to Claude

Claude never gets the database. For each run, a few songs are chosen and turned into one
text prompt: title, artist, key/BPM/tags, year/writers/language when known, the craft
profile, and lyrics for some of them. Claude Code runs without tools or MCP servers in an
empty temporary folder. `--dry-run` prints exactly what would be sent.

## Limitations

- **Spotify Development Mode** (rules since Feb 2026): you can only read the items of
  playlists you own or collaborate on, and audio features (key, BPM) are not available
  to new apps. That is why key and BPM come from GetSongBPM.
- **MusicBrainz** allows only 1 request per second, so 1,000 songs take about an hour.
  You can stop it at any time and run it again later; it continues where it left off.
- **Chords** aren't fetched. No free, reliable API offers them, so Claude suggests
  progressions based on the key, genre and references.
- The data is for your personal use. Lyrics are copyrighted, so don't publish your
  `data/` folder.

## Credits

Tempo, key and time signature data is provided by
**[GetSongBPM](https://getsongbpm.com)**.

Other data sources:
- Lyrics: [LRCLIB](https://lrclib.net)
- Genre and mood tags: [Last.fm](https://www.last.fm)
- Songwriters, release years, languages and genres:
  [MusicBrainz](https://musicbrainz.org) (data licensed under CC0 / CC BY-NC-SA)
- Library data: the [Spotify Web API](https://developer.spotify.com/documentation/web-api)
- Song analysis and writing: [Claude](https://claude.com) by Anthropic

## License

The code is released under the [MIT License](LICENSE). This covers the code only,
not data fetched from the services above, which keeps each service's own terms.
