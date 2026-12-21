# Tidy with AI

An optional step for the small, boring clean-ups: one artist spelled two ways, duplicate songs,
artist and title swapped, leftovers such as "(Official Video)" or a placeholder like "Pista 03".

It only **proposes**. Open **Tidy**, press *Look for clean-ups*, then tick what you agree with and
press *Apply*. Nothing in the library changes before that.

## Set-up

Create an Anthropic API key and save it as `ANTHROPIC_API_KEY=sk-ant-...` in a `.env` file in the
folder where you run `trackdigger`, or in the config folder next to `.credentials`
(`TRACKDIGGER_ENV` can point at another file). The environment variable works too. The key is never
read from the library folder, so Syncthing never copies it to your phone.

Model: Claude Haiku 5.5. A library of about 1,600 songs is about 35 small requests.

## What it sees

Text only: artist, title, album, year, genre and file name, about 50 songs per request. Never audio,
covers or your files. Tag text is passed as data, not as instructions.

## What it can propose

* **Same artist, different spelling:** applied to every song of those names, then the songs are
  re-filed.
* **Wrong name or title:** one song; skipped if you edited it since.
* **Duplicates:** only the same recording (a live, remix or cover is not a duplicate). The ones you
  don't keep are moved to `.trackdigger/trash/tidy-duplicates` (so you can restore them), unless they are still in a YouTube playlist (a sync would
  bring them back). TrackDigger only keeps a duplicate suggestion when the artist, title and version
  match and the two files are within 5 seconds of each other in length; anything else is dropped, and
  checked again when you apply it.
* Suggestions whose own reason says "not the same", "not a duplicate", "placeholder" and so on are
  dropped, and so are fixes that would hand a cover to the original artist, drop "cover" or "live"
  from a title, or contradict an artist-name suggestion. A request that times out is tried a second time.

A proposal you reject is never proposed again.

## Before Review: the AI reads the video title

When a newly downloaded song would go to Review because its name is unclear, TrackDigger first
asks the model for the artist and title in the video title (text only: video title, channel and
the automatic guess). The song is filed without Review only if the model says it is sure **and**
every word of its answer is written in the video title or channel, so it can tidy a name but
never invent one. Otherwise the song waits in Review as before. Such songs show "+ AI" as their
source. No key, or `ai_before_review = false` in the settings file: straight to Review.

## Every new song is checked too

With a key, each newly downloaded song is checked against its video title before it is filed:
artist and title (swapped names, leftovers, typos of an artist you already have, covers written
as "Song (Original Artist cover)") and a genre when the artist has none. A fix the model is sure
of is applied by itself and logged; the song's page shows what changed, with an Undo button.
Unsure songs go to Review as before. Turn it off with `ai_before_review = false`.

The Tidy page's "Look for clean-ups" runs the same check over the whole library, but there it
only proposes: you approve each change.

Paste the key on the Tidy or Settings page; it is saved in TrackDigger's settings folder. A
`.env` in the folder you run TrackDigger from, or in the library folder, works too.

## File all with Claude (Review)

The **File all with Claude** button on the Review page empties Review in one go. Claude
names every waiting song (artist, title, genre; covers, swapped names, missing brackets and
channel names such as "NPR" are fixed), TrackDigger looks up its album, year and cover online
(only for the same recording), and files it. Mixes whose cut points come from chapters, the
description or a comment track list are named the same way and split. Mixes cut only at
silences and suggested trims still wait for you, because audio is never cut without you. A
database backup is made first, and every name change can be undone on the song's page.
