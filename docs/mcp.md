# MCP server: let Claude look after the library

`trackdigger mcp` runs a local [MCP](https://modelcontextprotocol.io) server. Claude Desktop or
Claude Code on your computer starts it when needed and talks to it over stdio. It is part of the
TrackDigger program (same install), not a separate service, and it does not live in the library
folder, so Syncthing never copies it. Nothing is exposed to the network.

## Why not just give Claude the folder?

Folder access shows file names and tags. The server also knows what only TrackDigger knows (which
playlist a song came from, review status, mixes), keeps files, tags and database consistent, and
puts every change behind a plan, a backup and an undo.

## Set up

**Easiest: as a custom connector** (like any other connector in Claude). Start the server and
leave it running:

```
trackdigger mcp --http            # add --read-only to start with reading tools only
```

Then in Claude: Settings, Connectors, Add custom connector, URL `http://127.0.0.1:8766/mcp`
(`--port` changes the port). It only listens on your own computer. It has to be running when
Claude uses it.

**Or let Claude start it itself (stdio):**

1. Install or update TrackDigger (`uv tool install --reinstall git+https://github.com/AlexRAtrio/trackdigger`)
   and find its full path with `which trackdigger` (usually `~/.local/bin/trackdigger`).
2. **Claude Desktop:** Settings, Developer, Edit config, and add

   ```json
   { "mcpServers": { "trackdigger": { "command": "/Users/you/.local/bin/trackdigger", "args": ["mcp"] } } }
   ```

   (Desktop apps don't see your shell's PATH, so use the full path.) Add `"--read-only"` to `args`
   to start with reading tools only. Restart Claude Desktop.
   **Claude Code:** `claude mcp add trackdigger -- trackdigger mcp`.
3. Don't run a sync in the web app and through Claude at the same time.

## Tools

Reading (always available): `library_overview`, `search_songs`, `get_song`, `list_artists`,
`find_problems` (placeholder titles like "Pista 03", missing artists, similar artist spellings,
duplicates, "(Official Video)" leftovers, album-artist mismatches, no genre), `review_queue`,
`mixes_pending`, `playlists_status`, `job_status`.

Planning (change nothing): `plan_edit_songs`, `plan_merge_artists`, `plan_delete_songs`. Each
returns the before and after of every song and a `plan_id`.

Changing (left out with `--read-only`): `apply_plan` (needs `confirm=true`; takes a database
backup first and writes an undo file), `undo`, `add_playlist`, `start_sync`, `control_job`,
`approve_song`, `skip_song`, `split_mix`, `keep_mix_whole`.

## Safety

* Plans first. Claude is told to show you the plan and apply only after you agree.
* Every apply makes a database backup and an undo file (`.trackdigger/mcp-undo/`). Deleted songs
  move to `.trackdigger/trash/`, and `undo` brings them back.
* Songs still in a YouTube playlist can't be deleted (a sync would download them again).
* Only the fields artist, title, album, album artist, year, track number and genre can be edited.
* It never reads or exposes `.credentials`, `.env` or keys. Every call is logged to
  `.trackdigger/mcp.log`.
