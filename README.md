<p align="center">
  <img src="assets/logo-512.jpg" alt="TrackDigger: dig for sounds" width="320">
</p>

# TrackDigger

**A platform-agnostic offline music library.** TrackDigger turns your playlists into plain MP3
files, tagged and filed as `Artist/Album (Year)/NN - Title.mp3` with album covers. Any music
player on any device can play them without an internet connection: on a long flight, on a
hike, or wherever streaming doesn't reach.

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
- **Recommendations, kept apart.** The rest of your albums and popular songs by your artists wait for
  your approval. Songs by similar artists go to a separate `_recommendations` YouTube playlist to
  try first. Nothing downloads without your say-so, and a song is never suggested twice.

> **Status:** early. Playlist to library, browsing, phone sync, recommendations and importing an
> existing music folder work. Coming next: splitting long mixes into tracks.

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
[htmx](https://htmx.org) and [wavesurfer.js](https://wavesurfer.xyz).

## More guides

- [Phone sync](docs/phone-sync.md): Syncthing step by step, and Wi-Fi versus mobile data.
- [Recommendations](docs/recommendations.md): what they are, and the Google sign-in setup.
- [Import](docs/import.md): copy songs you already have into the library.

## Develop

```sh
uv venv && uv pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/ruff check .
```

Copyright (C) 2026 AlexRAtrio. TrackDigger is free software under the [GNU General Public License v3.0 or later](LICENSE), with no warranty.
