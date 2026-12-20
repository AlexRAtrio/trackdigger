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

**Easiest: nothing extra to run.** Plain `trackdigger` (the web UI) also serves the tools, and
they share the web UI's jobs, so a sync started by Claude shows up in the UI.
`trackdigger --no-mcp` (or `mcp_in_ui = false` in the config) turns this off.

- **Claude Code on this computer:** `claude mcp add --transport http trackdigger http://127.0.0.1:8765/mcp`.
- **The Claude app (custom connector):** Claude connects from Anthropic's servers, so it needs a
  public https address. TrackDigger makes a secret link `/mcp/<token>` on first start (the token is
  in the config file as `mcp_token`; empty it and restart for a new one). Tailscale Funnel passes
  only that link on to your computer:

  1. Install Tailscale on this computer and sign in to the same tailnet. Funnel must be allowed
     for it (the `funnel` node attribute; the command below shows a link if it isn't).
  2. Copy the command from TrackDigger's Settings page, under Claude, and run it once:
     `tailscale funnel --bg --set-path /mcp/<token> http://127.0.0.1:8765/mcp/<token>`
  3. In Claude: Settings, Connectors, Add custom connector, with the https link from the same
     Settings box (`https://<computer>.<tailnet>.ts.net/mcp/<token>`).

  If TrackDigger prints "Claude tools are off" with a `cryptography` / `dlopen` error, uv built it
  on a conda Python. Reinstall it on uv's own Python:
  `uv tool install --reinstall --python-preference only-managed --python 3.12 git+https://github.com/AlexRAtrio/trackdigger`

  Anyone with the link can use the tools while TrackDigger is open, so keep it private. Anything
  else that comes through a tunnel (the web UI, `/mcp` without the token) gets "Not found".
  `tailscale funnel reset` closes it again.

**Tools without the web UI:** `trackdigger mcp --http` serves only the tools, at
`http://127.0.0.1:8766/mcp` (`--port` changes it, `--read-only` keeps to the reading tools).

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
3. With the stdio route, don't run a sync in the web app and through Claude at the same time
   (the built-in `/mcp` route doesn't have this problem).

## Tools

Reading (always available): `library_overview`, `search_songs`, `get_song`, `list_artists`,
`find_problems` (placeholder titles like "Pista 03", missing artists, similar artist spellings,
duplicates, "(Official Video)" leftovers, album-artist mismatches, no genre), `review_queue`,
`mixes_pending`, `playlists_status`, `job_status`, `phone_reports` (problems reported from the
Android app).

Planning (change nothing): `plan_edit_songs`, `plan_merge_artists`, `plan_delete_songs`. Each
returns the before and after of every song and a `plan_id`.

Changing (left out with `--read-only`): `apply_plan` (needs `confirm=true`; takes a database
backup first and writes an undo file), `undo`, `add_playlist`, `start_sync`, `control_job`,
`approve_song`, `skip_song`, `split_mix`, `keep_mix_whole`, `propose_mix_cuts` (replaces a mix's proposed cut points, for instance with a track list found on the web; nothing is cut until you approve it in Review).

## Safety

* Plans first. Claude is told to show you the plan and apply only after you agree.
* Every apply makes a database backup and an undo file (`.trackdigger/mcp-undo/`). Deleted songs
  move to `.trackdigger/trash/`, and `undo` brings them back.
* Songs still in a YouTube playlist can't be deleted (a sync would download them again).
* Only the fields artist, title, album, album artist, year, track number and genre can be edited.
* It never reads or exposes `.credentials`, `.env` or keys. Every call is logged to
  `.trackdigger/mcp.log`.
