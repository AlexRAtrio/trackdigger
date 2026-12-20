# TrackDigger for Android

A music player for the library Syncthing copies to your phone. It lives in `android/`.

## Install

1. On the phone, open the repo's Releases page and tap the newest `TrackDigger-x.y.z.apk`
   (allow installs from your browser the first time). A newer APK installs over the old one.
2. Open TrackDigger and choose the folder Syncthing fills (for example `Music/TrackDigger`).

## How it finds your music

TrackDigger on the computer writes `.trackdigger-library.json` into the library folder whenever
the library changes (while the web UI runs, and after `sync`, `import` and `regroup`). Syncthing
copies it to the phone with the music, and the app reads it: artists, albums, genres, playlists
and file paths, without scanning every file. Covers come from the MP3s themselves.

## What it does (0.2)

- Artists (with pictures), Albums, Genres, Playlists and Search.
- Gapless playback, queue (play next, add to queue, remove, jump), shuffle, repeat.
- Lock screen, notification, Bluetooth and headset controls; pauses when headphones come out.
- Sleep timer (minutes, or the end of the current song). The queue is kept when the app closes.
- **Your own playlists.** Playlists tab → New, or long-press a song → "Add to playlist…", or
  the + next to Play on an album, artist or genre. A playlist is only an order of steps (songs,
  albums, artists, genres), so the same songs can be in as many playlists as you like. They are
  kept on the phone only.
- **Report a problem** (⋮ menu, top right). Write what went wrong; the app adds the screen, the
  song playing, the app version and the phone. Reports wait on the phone until TrackDigger runs on
  the computer with the Tailscale Funnel on, then go to the Phone page ("Problems reported from
  the phone"), where Claude can also read them with the `phone_reports` tool.
- **Voice.** "Hey Google, play Norah Jones on TrackDigger" (Gemini or Google Assistant) plays
  an artist, one of your playlists, a YouTube playlist, an album, a genre or a song, in that
  order of preference. "Play something on TrackDigger" shuffles everything. Voice can't make
  playlists; the Claude app on Android can't control other apps.

Artist pictures: while it runs, TrackDigger looks each artist up on Deezer (only exact name
matches) and saves the picture in `.artists/` in the library, so Syncthing brings it along. The
Phone page shows how many artists have one.

- **Equaliser** (Now playing → Equaliser): the phone's own equaliser with a slider per band and
  presets (Bass boost, Vocal, Rock...). Hidden on phones without one.
- **Favourites:** the heart on the Now playing screen, or long-press a song → "Add to
  favourites". They collect in a Favourites playlist at the top of Playlists.
- **Send to Review:** long-press a song (or the button on Now playing). The song goes back to
  the Review list in TrackDigger on the computer, the same way as problem reports (it waits on
  the phone until TrackDigger can be reached).

## Building

GitHub Actions builds and releases the APK on every push that touches `android/`
(`.github/workflows/android.yml`). Locally: `cd android && ./gradlew assembleRelease` with the
Android SDK installed. The signing key in `android/keystore/` only exists so updates install over
each other; move it to a CI secret before the repository goes public.
