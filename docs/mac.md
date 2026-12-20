# Starting TrackDigger on the Mac

Run once in a terminal:

    trackdigger launcher

It puts **TrackDigger.app** (with the logo) on your Desktop. From then on, double-click it; it
opens Terminal and runs everything there:

- It checks GitHub for a newer version and installs it first (only when something changed).
- It starts TrackDigger, the Claude tools and the phone link, and turns the Tailscale Funnel
  for the secret `/mcp/<token>` path on. Needs Tailscale installed and signed in.
- To stop everything, press Ctrl+C or close the window. The Funnel is turned off again.

The first time, macOS may refuse to open it: right-click it and choose Open.
Turn the automatic Funnel off by setting `auto_funnel = false` in the settings file (`trackdigger config` prints where it is).
