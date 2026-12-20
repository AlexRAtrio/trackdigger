<p align="center">
  <img src="assets/logo-512.jpg" alt="TrackDigger: dig for sounds" width="320">
</p>

# TrackDigger

**A platform-agnostic offline music library.** TrackDigger turns your playlists into plain MP3
files, tagged and filed as `Artist/Album (Year)/NN - Title.mp3` with album covers. Any music
player on any device can play them without an internet connection: on a long flight, on a
hike, or wherever streaming doesn't reach.

<p align="center">
  <img src="docs/screenshots/web-playlists.jpg" alt="The TrackDigger web UI" width="64%">
  &emsp;&emsp;&emsp;
  <img src="docs/screenshots/android-now-playing.jpg" alt="The Android player" width="22%">
</p>

- **Playlists in, tidy library out.** Paste a playlist link. TrackDigger downloads each song's
  audio, works out the real artist, title, album, year and track number, embeds the cover and
  files it.
- **Run it again any time.** Each run only handles songs it hasn't seen before. Add one song to a
  playlist today, and tomorrow's run fetches just that one.
- **Trim what isn't music, when you decide.** A waveform editor lets you cut applause, spoken
  intros or video outros. TrackDigger never cuts on its own: it *suggests* trims (long silences,
  non-music parts reported to [SponsorBlock](https://sponsor.ajay.app/)) for you to accept or
  ignore.
- **Exactly your playlist.** Every song is the video you added, named from its own title
  ("Artist - Song") or YouTube's music data. Searches never rename a song.
- **Free metadata, no keys.** [MusicBrainz](https://musicbrainz.org) and the
  [Cover Art Archive](https://coverartarchive.org) first, then Deezer and the iTunes Search API,
  only to add the album, year, track number and cover. A result is used only when it is clearly the
  same recording: covers, karaoke, live and remix versions and compilations are ignored. Songs whose
  artist is unclear wait for a quick review instead of being written wrong.
- **A library you can browse.** Search, sort any column, filter by artist, flip through albums
  with covers, and play songs right in the page.
- **Yours, locally.** A small web UI that runs on your own computer (macOS, Windows, Linux). There's
  no server, no account and no tracking. Your library is an ordinary folder. The **Phone** tab sets up
  [Syncthing](https://syncthing.net) to copy it to your phone ([step by step](docs/phone-sync.md)).
- **Long mixes split into songs.** Concerts, full albums and mixes are spotted and cut points are
  proposed from the video's chapters, its description, a track list in the comments, or the
  silences. Nothing is cut until you check the cuts on a waveform and approve them
  ([how](docs/mixes.md)).
- **Notices new music.** The **Discover** page (and the Mac menu-bar app) spots new playlists in
  your YouTube account and new songs added to old ones, and asks before downloading anything
  ([how](docs/discover.md)).
- **An Android player for it.** A gapless player with artists, albums, genres, your own
  playlists, lock-screen and Bluetooth controls, an equaliser and a sleep timer
  ([how](docs/android.md)).
- **Tidy with AI, or with Claude.** Optional: Claude proposes spelling merges, title fixes and
  duplicates for you to approve ([how](docs/tidy.md)), and an MCP server lets Claude or any MCP
  client search and fix the library, always plan first, apply after you agree
  ([how](docs/mcp.md)).

> **Status:** a personal project in active use, shared as is. Playlists to library, browsing, mix
> splitting, Discover, phone sync, the Android player, importing an existing music folder and the
> Mac menu-bar app all work on the author's Mac and Pixel. Windows and Linux are less tested.
> Recommendations exist but are switched off by default (`show_recommendations`).
>
> TrackDigger is not affiliated with or endorsed by YouTube, Google, Syncthing or any metadata
> service it uses.

## Install

TrackDigger needs **Python 3.11+**, **ffmpeg**, and **Deno** (which yt-dlp needs for YouTube).

| | macOS | Windows |
| --- | --- | --- |
| ffmpeg | `brew install ffmpeg` | `winget install ffmpeg` |
| Deno | `brew install deno` | `winget install DenoLand.Deno` |
| TrackDigger | `pipx install trackdigger` or `uv tool install trackdigger` | same |

Until the first release, install from the repository (to update later, run the same command with
`--reinstall`):

```sh
uv tool install git+https://github.com/AlexRAtrio/trackdigger
trackdigger doctor   # checks ffmpeg, Deno, yt-dlp and its YouTube challenge solver
```

## Use

```sh
trackdigger          # opens the UI at http://127.0.0.1:8765
```

1. In **Settings**, choose your library folder.
2. In **Playlists**, paste a playlist link and press **Sync all**.
3. Songs with a clear name go straight into the library. The rest show up under **Review**, where
   you can fix the name, pick an album, trim the audio and write the file.

Songs that fail are retried on each sync until you **Skip** them (or **Clear all failed**). Removing
a playlist clears its unfinished history; songs already in the library stay, and you can forget
or delete them from the Playlists page.

You can **pause**, **resume** or **stop** a run from the Playlists page; in the terminal, Ctrl+C
stops cleanly. Songs already filed stay filed, and the next sync carries on from where it stopped.

Everything works from the command line too:

```sh
trackdigger add "https://www.youtube.com/playlist?list=..."
trackdigger sync
trackdigger status
```

### Private playlists

Public and unlisted playlists work with just the link. For a **private** playlist, TrackDigger
asks yt-dlp to use the cookies of a browser where you're signed in to the account that owns it:

```sh
trackdigger config --cookies-browser chrome --cookies-profile "Profile 1"
```

Or pick the browser in **Settings**. Use a browser profile per Google account if you have more
than one. TrackDigger never stores passwords or cookies. They're read from the browser at run
time.

An API key can't open private playlists, so you don't need one.

### Getting the music onto your phone

Open the **Phone** tab. If [Syncthing](https://syncthing.net) is running on your computer,
TrackDigger shares your library with it as send-only, shows a QR code to pair the phone, and
accepts the phone when it asks. The phone only receives, and it syncs over Wi-Fi by default.
The full steps, including the phone side, are in [docs/phone-sync.md](docs/phone-sync.md).

### Recommendations

Open **Recommendations** and press **Find recommendations**. It lists the rest of albums you
have and popular songs by your artists; tick what you want and it downloads on the next sync.
Songs by similar artists can go to a private `<playlist>_recommendations` YouTube playlist to try
first, which needs a one-time Google sign-in. See [docs/recommendations.md](docs/recommendations.md).

## How the library is laid out

```
TrackDigger/
  Mariya Takeuchi/
    Variety (1984)/
      cover.jpg
      01 - Plastic Love.mp3
  Some Artist/
    A Song Without An Album.mp3
  .trackdigger/        state, audio cache and metadata cache (safe to exclude from sync)
```

- An album gets its own folder once you have **two** of its songs (change it in Settings); until
  then its songs sit directly in the `Artist` folder, and move into the album folder automatically when the
  second one arrives.
- Editions are merged: "Mainstream", "Mainstream +" and "Mainstream (Deluxe Edition)" become one
  `Mainstream (2015)` folder and album tag, with the earliest year.
- Singles and EPs released on their own sit directly in the `Artist` folder.

Every MP3 carries its cover, artist, album artist, album, title, year and track number, plus the
source video id. That's how reruns recognise songs that are already in the library.

## Please use it responsibly

TrackDigger organises audio for **offline personal use**. It contains no download or
decryption code of its own: it calls [yt-dlp](https://github.com/yt-dlp/yt-dlp), which you install
separately.

- Only download content you have the right to copy. Laws differ by country.
  Downloading from YouTube is against
  [YouTube's Terms of Service](https://www.youtube.com/terms) unless YouTube offers a download
  option, and using your account's cookies could put that account at risk.
- Don't redistribute the music or covers it saves.
- This project ships no copyrighted audio or artwork. The tests use generated tones.

## Credits

Metadata: [MusicBrainz](https://musicbrainz.org) (CC0), [Cover Art Archive](https://coverartarchive.org),
[Deezer API](https://developers.deezer.com) (also for related artists), [iTunes Search API](https://performance-partners.apple.com/search-api).
Non-music segments: [SponsorBlock](https://sponsor.ajay.app) (CC BY-NC-SA). Built on
[yt-dlp](https://github.com/yt-dlp/yt-dlp), [ffmpeg](https://ffmpeg.org),
[mutagen](https://github.com/quodlibet/mutagen), [Syncthing](https://syncthing.net) (for the phone),
[FastAPI](https://fastapi.tiangolo.com),
[htmx](https://htmx.org) and [wavesurfer.js](https://wavesurfer.xyz). The
[Jersey 15](https://fonts.google.com/specimen/Jersey+15) font is under the SIL Open Font License.
The Android app uses [AndroidX Media3](https://developer.android.com/media/media3), Jetpack Compose
and kotlinx libraries (Apache 2.0). Artist pictures come from Deezer and Wikipedia.

## More guides

- [Mac](docs/mac.md): the menu-bar app, starting at login and self-updates.
- [Discover](docs/discover.md): new playlists and new songs, and replacing lost videos.
- [Mixes](docs/mixes.md): splitting concerts and mixes into songs.
- [Phone sync](docs/phone-sync.md): Syncthing step by step, and Wi-Fi versus mobile data.
- [Android](docs/android.md): the player app. [Signing](docs/android-signing.md) for builders.
- [Import](docs/import.md): copy songs you already have into the library.
- [Tidy](docs/tidy.md) and [MCP](docs/mcp.md): fixing the library with Claude.
- [Recommendations](docs/recommendations.md): off by default; what they are and the Google setup.

## Security

- TrackDigger listens on `127.0.0.1` only. The one exception is the MCP connector link
  (`/mcp/<secret>`), which you can publish through a Tailscale Funnel so the Claude app can reach
  it. Treat that link like a password: anyone who has it can read and change your library.
  Turn it off with `--no-mcp` or `mcp_in_ui = false`.
- Keep `.env` (API keys) and `.credentials` (Google sign-in) out of the library folder if you
  sync it to other devices, and never commit them. Both are in `.gitignore`.
- Browser cookies (for private playlists) are read by yt-dlp from your browser at run time and
  are never stored by TrackDigger.
- Please report security problems privately (GitHub's "Report a vulnerability" if it is switched on,
  otherwise contact the author), not in a public issue.

## Develop

```sh
uv venv && uv pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/ruff check .
```

Copyright (C) 2026 AlexRAtrio. TrackDigger is free software under the [GNU General Public License v3.0 or later](LICENSE), with no warranty.
