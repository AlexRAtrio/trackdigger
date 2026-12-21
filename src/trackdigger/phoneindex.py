"""A small index of the library for the Android player, written into the library folder.

The phone gets the library through Syncthing. With this file next to the music it can show
artists, albums, genres and playlists at once, instead of reading the tags of every file.
It is rewritten only when something changed, so Syncthing doesn't copy it over and over.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from .library import UNKNOWN_ARTIST, canonical_album, is_unknown_artist
from .titles import normalize

if TYPE_CHECKING:
    from .pipeline import Engine

log = logging.getLogger(__name__)

INDEX_NAME = ".trackdigger-library.json"
FORMAT = 1


def build(engine: Engine, report_url: str | None = None) -> dict:
    """The index as a dict: songs with paths relative to the library, and playlists."""
    roots = [engine.library, engine.library.resolve()]
    genres = engine.state.artist_genres()
    songs: list[dict] = []
    known: set[str] = set()
    groups = engine._groups()
    for t in engine.state.tracks(status="written"):
        if not t.output_path:
            continue
        rel = _relative(Path(t.output_path), roots)
        if rel is None:
            continue  # outside the library folder: the phone can't see it
        if rel.parts and rel.parts[0] == ".trackdigger":
            continue
        duration = t.duration
        if t.segment:
            duration = max(0.0, t.segment[1] - t.segment[0])
        # an album with only one of its songs here is no album on the phone either: the song
        # sits with the artist's other loose songs, as it does in the folders on the computer
        own_folder = engine._placement(t, groups)[0]
        songs.append(
            {
                "id": t.video_id,
                "path": rel.as_posix(),
                "title": t.title or t.yt_title,
                "artist": UNKNOWN_ARTIST if is_unknown_artist(t.artist) else t.artist,
                "album": (canonical_album(t.album)[0] or t.album) if own_folder else None,
                "album_artist": (
                    UNKNOWN_ARTIST
                    if is_unknown_artist(t.album_artist or t.artist)
                    else (t.album_artist or t.artist)
                ),
                "year": t.year,
                "track": t.track_no,
                "genre": t.genre or genres.get(normalize(t.artist)) or "Other",  # always a genre
                "duration": round(duration, 1) if duration else None,
                "added": t.added_at,
            }
        )
        known.add(t.video_id)
    # the same artist written with different capitals is one artist on the phone
    for field in ("artist", "album_artist"):
        counts: dict[str, dict[str, int]] = {}
        for s in songs:
            if s[field]:
                spell = counts.setdefault(s[field].casefold(), {})
                spell[s[field]] = spell.get(s[field], 0) + 1
        best = {k: max(v, key=lambda n: (v[n], n != n.upper())) for k, v in counts.items()}
        for s in songs:
            if s[field]:
                s[field] = best[s[field].casefold()]
    songs.sort(key=lambda s: s["path"].lower())

    playlists = []
    for p in engine.state.playlists():
        ids: list[str] = []
        for vid in _ordered_items(engine, p.id):
            if vid in known:
                ids.append(vid)
            else:  # a mix that was split: its parts, in order
                ids.extend(sorted(k for k in known if k.startswith(vid + "~")))
        playlists.append({"id": f"yt:{p.id}", "title": p.title or p.url, "songs": ids})
    from . import artistpics

    data = {"format": FORMAT, "songs": songs, "playlists": playlists}
    data["artist_images"] = artistpics.existing(engine)
    if report_url:
        data["report_url"] = report_url
    return data


def _relative(path: Path, roots: list[Path]) -> Path | None:
    for root in roots:
        for p in (path, path.resolve()):
            try:
                return p.relative_to(root)
            except ValueError:
                continue
    return None


def _ordered_items(engine: Engine, playlist_id: int) -> list[str]:
    rows = engine.state._all(
        "SELECT video_id FROM playlist_items WHERE playlist_id = ? AND removed = 0 "
        "ORDER BY position IS NULL, position, rowid",
        (playlist_id,),
    )
    return [r["video_id"] for r in rows]


def write(engine: Engine, report_url: str | None = None) -> bool:
    """Write the index if it changed. True if the file was (re)written."""
    data = build(engine, report_url)
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    path = engine.library / INDEX_NAME
    digest = hashlib.sha256(body.encode()).hexdigest()
    try:
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
            return False
        engine.library.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, path)  # the phone never sees half a file
    except OSError:
        log.warning("Could not write the phone index", exc_info=True)
        return False
    return True


class Keeper:
    """Rewrites the index when the library changed. Call ``check()`` now and then: building
    it takes milliseconds even for a few thousand songs, and the file is only touched when
    its content differs."""

    def __init__(self, engine: Engine, report_url: str | None = None):
        self.engine = engine
        self.report_url = report_url

    def check(self) -> bool:
        try:
            return write(self.engine, self.report_url)
        except Exception:  # noqa: BLE001 - never break the app over the index
            log.debug("phone index failed", exc_info=True)
            return False
