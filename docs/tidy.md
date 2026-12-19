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
  don't keep are deleted from the library, unless they are still in a YouTube playlist (a sync would
  bring them back).

A proposal you reject is never proposed again.
