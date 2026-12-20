# TrackDigger on the Mac

Run once in a terminal (after installing with `uv tool install ...`):

    trackdigger launcher

It puts **TrackDigger.app** (with the logo) on your Desktop; you can move it to Applications.
Double-click it:

- TrackDigger appears in the **menu bar** (top right). There is no Terminal window.
- It updates itself every time you open it (the app icon, the Dock icon, or "Open TrackDigger" in the menu): it asks GitHub for a newer version first and, if there is one, installs it with TrackDigger stopped for about a minute, then opens. A sync that is running is paused (it keeps its progress and its queue) and Discover picks it up again. No terminal commands.
- It starts TrackDigger, the Claude tools and the phone link, and turns the Tailscale Funnel on
  (needs Tailscale installed and signed in).
- The menu shows the status, "Open TrackDigger", the questions waiting (see docs/discover.md),
  **Start when I log in**, and **Quit TrackDigger**. Quit stops everything and turns the Funnel off.

The first time, macOS may refuse to open it: right-click it and choose Open.
Logs: `~/Library/Logs/TrackDigger.log`. Turn the automatic Funnel off by setting
`auto_funnel = false` in the settings file (`trackdigger config` prints where it is).
For a terminal instead, run `trackdigger` as before.
