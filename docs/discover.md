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
