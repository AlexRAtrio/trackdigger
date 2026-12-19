# Splitting mixes

A video of 20 minutes or more (setting `mix_min_minutes`) is treated as a mix, and so is a shorter
one with a real list of chapters. During a sync it is downloaded but **not** filed as one song:
it waits under **Review → Mixes to split**.

## Where the cut points come from (first one that works)

1. The video's chapters.
2. A track list with timestamps in the description.
3. The same in the top comments.
4. Silences between the songs.

If most parts have no name and both keys are set (`ANTHROPIC_API_KEY` and `TAVILY_API_KEY` in your
`.env`), TrackDigger searches the web for the mix's track list. The names are filled in only when
the list has exactly as many songs as there are parts, otherwise the list is shown as a hint.

## Review

Open the mix: the waveform shows one coloured area per song. Drag an area's edge to move a cut,
press *Cut at playhead* to add one, ⇤ to join a song with the previous one, ✕ to drop a part
(talking, dead air). Fill in artists and titles, then *Split into songs*. Nothing is cut before
that. Songs with an artist and a title are looked up like any song (album, year, cover) and filed
as normal songs; the others wait in Review. *Keep as one song* turns a mix back into a single song.

The mix's audio stays in the cache so the parts can be re-written later.
