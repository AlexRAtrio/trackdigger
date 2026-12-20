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

## What it does (0.1)

- Artists, Albums, Genres, Playlists (your YouTube playlists) and Search.
- Gapless playback, queue (play next, add to queue, remove, jump), shuffle, repeat.
- Lock screen, notification, Bluetooth and headset controls; pauses when headphones come out.
- Sleep timer (minutes, or the end of the current song).
- The queue is kept when the app is closed.

Next: equaliser, favourites, "send to Review", and your own playlists on the phone (an ordering
of songs, albums or artists; the same song can be in as many as you like).

## Building

GitHub Actions builds and releases the APK on every push that touches `android/`
(`.github/workflows/android.yml`). Locally: `cd android && ./gradlew assembleRelease` with the
Android SDK installed. The signing key in `android/keystore/` only exists so updates install over
each other; move it to a CI secret before the repository goes public.
