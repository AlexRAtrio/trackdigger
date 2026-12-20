# Discover: TrackDigger notices what you saved on YouTube

While TrackDigger runs it looks at your YouTube account every 30 minutes (using the browser you
chose in Settings, which must be signed into YouTube). It asks before it does anything:

1. **A playlist it doesn't know** → *Download all and watch*, *Watch, only new songs* (today's
   songs are marked as known and not downloaded) or *Don't watch*.
2. **New songs in a playlist it watches** → *Download*, *Not now* (asks again in 6 hours) or
   *Stop watching*.

Questions show on the **Discover** page and as pop-up dialogs from the menu-bar app (if more than
three are waiting, it opens the page instead). If the Mac was off, it catches up on the next start.
A handy habit: keep one catch-all playlist, save what you find into it, and watch it.

Only songs you saved yourself are involved; recommendations are separate. Turn watching off with
`watch_youtube = false` in the settings file. A manual **Sync** still downloads everything, as before.

## When you say yes during another sync

A "Download" (or "Download all and watch") is remembered until that playlist has synced, even
if a sync is already running or TrackDigger restarts in between. The playlists wait their turn
(listed under "Waiting to download" on this page) and start one after another as soon as
nothing else runs. You are not asked again about songs you already said yes to.

A playlist that YouTube fails to list once is retried quietly; the page only warns when the
same playlist fails twice in a row.

## Songs whose video is gone

When a video in your playlist was deleted, blocked or made private, TrackDigger takes its name
(from the playlist, or from the Internet Archive's copy of the page when YouTube no longer
shows it) and searches for another upload. It uses one by itself only when it is clearly the
same recording: every word of the artist and title, no live/cover/remix the original didn't
have, and the same length or an official "Topic"/VEVO upload. Otherwise the possible uploads
are listed under Review ("Songs whose video is gone"): pick one or say none of them. The song
always keeps the name of the video in your playlist. Each lost song is looked up once.

## Faster syncs

Songs download a few at a time (Settings, "Songs downloading at the same time", default 4)
while the one before is being named and filed.
