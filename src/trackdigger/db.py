"""SQLite state kept inside the library folder, so reruns only process what is new.

A track moves through these statuses:

    new -> downloaded -> review | approved -> written
                     \\-> failed (retried on the next run)   skipped (by the user)
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    title TEXT,
    added_at TEXT NOT NULL,
    last_run_at TEXT
);
CREATE TABLE IF NOT EXISTS tracks (
    video_id TEXT PRIMARY KEY,
    yt_title TEXT NOT NULL,
    yt_channel TEXT,
    duration REAL,
    status TEXT NOT NULL DEFAULT 'new',
    error TEXT,
    source_path TEXT,
    artist TEXT,
    title TEXT,
    album TEXT,
    album_artist TEXT,
    release_type TEXT,
    year INTEGER,
    track_no INTEGER,
    cover_url TEXT,
    match_source TEXT,
    confidence REAL,
    candidates TEXT NOT NULL DEFAULT '[]',
    cuts TEXT NOT NULL DEFAULT '[]',
    suggestions TEXT NOT NULL DEFAULT '[]',
    output_path TEXT,
    edited INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS playlist_items (
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    video_id TEXT NOT NULL REFERENCES tracks(video_id),
    position INTEGER,
    removed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (playlist_id, video_id)
);
"""

STATUSES = ("new", "downloaded", "review", "approved", "written", "failed", "skipped")

TRACK_FIELDS = (
    "video_id",
    "yt_title",
    "yt_channel",
    "duration",
    "status",
    "error",
    "source_path",
    "artist",
    "title",
    "album",
    "album_artist",
    "release_type",
    "year",
    "track_no",
    "cover_url",
    "match_source",
    "confidence",
    "candidates",
    "cuts",
    "suggestions",
    "output_path",
    "edited",
    "added_at",
    "updated_at",
)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Track:
    video_id: str
    yt_title: str
    yt_channel: str | None = None
    duration: float | None = None
    status: str = "new"
    error: str | None = None
    source_path: str | None = None
    artist: str | None = None
    title: str | None = None
    album: str | None = None
    album_artist: str | None = None
    release_type: str | None = None
    year: int | None = None
    track_no: int | None = None
    cover_url: str | None = None
    match_source: str | None = None
    confidence: float | None = None
    candidates: list[dict] = field(default_factory=list)
    # Cuts the user chose. TrackDigger never adds cuts on its own.
    cuts: list[list[float]] = field(default_factory=list)
    # Trims TrackDigger thinks are worth a look: {"start", "end", "reason"}. Shown, never applied.
    suggestions: list[dict] = field(default_factory=list)
    output_path: str | None = None
    # The user changed the name or album by hand: never re-name it automatically.
    edited: bool = False
    added_at: str = field(default_factory=now)
    updated_at: str = field(default_factory=now)

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Track:
        data = dict(row)
        data["candidates"] = json.loads(data["candidates"] or "[]")
        data["cuts"] = json.loads(data["cuts"] or "[]")
        data["suggestions"] = json.loads(data.get("suggestions") or "[]")
        data["edited"] = bool(data.get("edited"))
        return cls(**data)

    def to_row(self) -> dict:
        data = {name: getattr(self, name) for name in TRACK_FIELDS}
        data["candidates"] = json.dumps(self.candidates)
        data["cuts"] = json.dumps(self.cuts)
        data["suggestions"] = json.dumps(self.suggestions)
        data["edited"] = int(self.edited)
        return data


@dataclass
class Playlist:
    id: int
    url: str
    title: str | None
    added_at: str
    last_run_at: str | None


class State:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # One connection shared by the web UI and the background job: serialize access.
        self.lock = threading.RLock()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(tracks)")}
        with self.conn:
            if "suggestions" not in cols:
                self.conn.execute(
                    "ALTER TABLE tracks ADD COLUMN suggestions TEXT NOT NULL DEFAULT '[]'"
                )
            if "release_type" not in cols:
                self.conn.execute("ALTER TABLE tracks ADD COLUMN release_type TEXT")
            if version < 1:
                # 0.1.0 applied silence/SponsorBlock cuts automatically. Turn them back into
                # suggestions and queue those songs to be re-written uncut on the next sync.
                rows = self.conn.execute(
                    "SELECT video_id, cuts, status FROM tracks WHERE cuts != '[]'"
                ).fetchall()
                for r in rows:
                    old = json.loads(r["cuts"])
                    sugg = [{"start": a, "end": b, "reason": "Suggested earlier"} for a, b in old]
                    status = "approved" if r["status"] == "written" else r["status"]
                    self.conn.execute(
                        "UPDATE tracks SET cuts = '[]', suggestions = ?, status = ? "
                        "WHERE video_id = ?",
                        (json.dumps(sugg), status, r["video_id"]),
                    )
                self.conn.execute("PRAGMA user_version = 1")
            if "edited" not in cols:
                self.conn.execute("ALTER TABLE tracks ADD COLUMN edited INTEGER NOT NULL DEFAULT 0")
            if version < 2:
                self._rename_from_videos()
                self.conn.execute("PRAGMA user_version = 2")

    def _rename_from_videos(self) -> None:
        """0.3 and earlier took names from search results, which were sometimes wrong (a karaoke
        cover, another artist). Queue every song for a fresh match from its video title on the
        next sync. The audio is already downloaded, so this only re-names and re-files.

        Songs the user named by hand are kept, unless the name still reads like the raw video
        title (saved without changes)."""
        rows = self.conn.execute(
            "SELECT video_id, yt_title, yt_channel, artist, title, match_source FROM tracks "
            "WHERE status IN ('review', 'approved', 'written')"
        ).fetchall()
        for r in rows:
            if r["match_source"] == "manual":
                raw = r["yt_title"].casefold()
                untouched = (r["title"] or "").casefold() in raw and (
                    not r["artist"]
                    or r["artist"].casefold() in raw
                    or r["artist"].casefold() in (r["yt_channel"] or "").casefold()
                )
                if not untouched:
                    self.conn.execute(
                        "UPDATE tracks SET edited = 1 WHERE video_id = ?", (r["video_id"],)
                    )
                    continue
            # Trim suggestions are worked out again too, with the stricter 0.4 rules.
            self.conn.execute(
                "UPDATE tracks SET status = 'downloaded', suggestions = "
                "CASE WHEN cuts = '[]' THEN '[]' ELSE suggestions END WHERE video_id = ?",
                (r["video_id"],),
            )

    @classmethod
    def for_library(cls, library: Path) -> State:
        return cls(library / ".trackdigger" / "state.sqlite")

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.lock, self.conn:
            yield self.conn

    def _all(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, tuple(args)).fetchall()

    def _one(self, sql: str, args: Iterable = ()) -> sqlite3.Row | None:
        with self.lock:
            return self.conn.execute(sql, tuple(args)).fetchone()

    # playlists -----------------------------------------------------------------

    def add_playlist(self, url: str, title: str | None = None) -> Playlist:
        with self.tx() as c:
            c.execute(
                "INSERT INTO playlists (url, title, added_at) VALUES (?, ?, ?) "
                "ON CONFLICT(url) DO UPDATE SET title = COALESCE(excluded.title, title)",
                (url, title, now()),
            )
        return self.get_playlist_by_url(url)

    def get_playlist_by_url(self, url: str) -> Playlist:
        row = self._one("SELECT * FROM playlists WHERE url = ?", (url,))
        if row is None:
            raise KeyError(url)
        return Playlist(**dict(row))

    def get_playlist(self, playlist_id: int) -> Playlist:
        row = self._one("SELECT * FROM playlists WHERE id = ?", (playlist_id,))
        if row is None:
            raise KeyError(playlist_id)
        return Playlist(**dict(row))

    def playlists(self) -> list[Playlist]:
        rows = self._all("SELECT * FROM playlists ORDER BY id")
        return [Playlist(**dict(r)) for r in rows]

    def remove_playlist(self, playlist_id: int) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))

    def mark_run(self, playlist_id: int, title: str | None = None) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE playlists SET last_run_at = ?, title = COALESCE(?, title) WHERE id = ?",
                (now(), title, playlist_id),
            )

    def sync_items(self, playlist_id: int, entries: Iterable[dict]) -> tuple[list[str], list[str]]:
        """Record the playlist's current entries. Returns (new video ids, removed video ids).

        "New" means never seen in any playlist before: a song already in the library from
        another playlist is linked, not downloaded again.
        """
        entries = list(entries)
        seen_ids = {e["id"] for e in entries}
        new: list[str] = []
        with self.tx() as c:
            for pos, e in enumerate(entries):
                exists = c.execute("SELECT 1 FROM tracks WHERE video_id = ?", (e["id"],)).fetchone()
                if not exists:
                    t = Track(
                        video_id=e["id"],
                        yt_title=e.get("title") or e["id"],
                        yt_channel=e.get("channel"),
                        duration=e.get("duration"),
                    )
                    row = t.to_row()
                    cols = ", ".join(row)
                    marks = ", ".join("?" for _ in row)
                    c.execute(f"INSERT INTO tracks ({cols}) VALUES ({marks})", tuple(row.values()))
                    new.append(e["id"])
                c.execute(
                    "INSERT INTO playlist_items (playlist_id, video_id, position, removed) "
                    "VALUES (?, ?, ?, 0) ON CONFLICT(playlist_id, video_id) "
                    "DO UPDATE SET position = excluded.position, removed = 0",
                    (playlist_id, e["id"], pos),
                )
            removed = [
                r["video_id"]
                for r in c.execute(
                    "SELECT video_id FROM playlist_items WHERE playlist_id = ? AND removed = 0",
                    (playlist_id,),
                )
                if r["video_id"] not in seen_ids
            ]
            c.executemany(
                "UPDATE playlist_items SET removed = 1 WHERE playlist_id = ? AND video_id = ?",
                [(playlist_id, v) for v in removed],
            )
        return new, removed

    # tracks --------------------------------------------------------------------

    def get(self, video_id: str) -> Track:
        row = self._one("SELECT * FROM tracks WHERE video_id = ?", (video_id,))
        if row is None:
            raise KeyError(video_id)
        return Track.from_row(row)

    def save(self, track: Track) -> Track:
        track.updated_at = now()
        row = track.to_row()
        sets = ", ".join(f"{k} = ?" for k in row if k != "video_id")
        values = [v for k, v in row.items() if k != "video_id"]
        with self.tx() as c:
            c.execute(f"UPDATE tracks SET {sets} WHERE video_id = ?", (*values, track.video_id))
        return track

    def tracks(
        self, status: str | Iterable[str] | None = None, playlist_id: int | None = None
    ) -> list[Track]:
        sql = "SELECT t.* FROM tracks t"
        args: list = []
        where: list[str] = []
        if playlist_id is not None:
            sql += " JOIN playlist_items p ON p.video_id = t.video_id"
            where.append("p.playlist_id = ?")
            args.append(playlist_id)
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            where.append(f"t.status IN ({', '.join('?' for _ in statuses)})")
            args.extend(statuses)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY t.added_at, t.video_id"
        return [Track.from_row(r) for r in self._all(sql, args)]

    def removed_from_playlists(self) -> list[Track]:
        """Tracks no longer in any playlist they were in (files are kept until the user decides)."""
        rows = self._all(
            "SELECT t.* FROM tracks t WHERE EXISTS (SELECT 1 FROM playlist_items p "
            "WHERE p.video_id = t.video_id) AND NOT EXISTS (SELECT 1 FROM playlist_items p "
            "WHERE p.video_id = t.video_id AND p.removed = 0)"
        )
        return [Track.from_row(r) for r in rows]

    def orphans(self) -> list[Track]:
        """Tracks that belong to no playlist at all (e.g. after removing a playlist)."""
        rows = self._all(
            "SELECT t.* FROM tracks t WHERE NOT EXISTS "
            "(SELECT 1 FROM playlist_items p WHERE p.video_id = t.video_id)"
        )
        return [Track.from_row(r) for r in rows]

    def in_active_playlist(self, video_id: str) -> bool:
        return bool(
            self._one(
                "SELECT 1 FROM playlist_items WHERE video_id = ? AND removed = 0", (video_id,)
            )
        )

    def delete_track(self, video_id: str) -> None:
        """Forget a track entirely. Its library file, if any, is left alone."""
        with self.tx() as c:
            c.execute("DELETE FROM playlist_items WHERE video_id = ?", (video_id,))
            c.execute("DELETE FROM tracks WHERE video_id = ?", (video_id,))

    def with_suggestions(self) -> list[Track]:
        rows = self._all(
            "SELECT * FROM tracks WHERE suggestions != '[]' AND status != 'skipped' "
            "ORDER BY added_at, video_id"
        )
        return [Track.from_row(r) for r in rows]

    def counts(self) -> dict[str, int]:
        out = dict.fromkeys(STATUSES, 0)
        for r in self._all("SELECT status, COUNT(*) AS n FROM tracks GROUP BY status"):
            out[r["status"]] = r["n"]
        out["suggested"] = len(self.with_suggestions())
        return out
