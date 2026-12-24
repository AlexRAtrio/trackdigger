"""SQLite state kept inside the library folder, so reruns only process what is new.

A track moves through these statuses:

    new -> downloaded -> review | approved -> written
                     \\-> failed (retried on the next run)   skipped (by the user)
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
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
    origin TEXT NOT NULL DEFAULT 'playlist',
    genre TEXT,
    segment TEXT,
    pre_mix TEXT,
    added_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recommendations (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    album TEXT,
    year INTEGER,
    duration REAL,
    reason TEXT NOT NULL,
    playlist_id INTEGER,
    seed_id TEXT,
    status TEXT NOT NULL DEFAULT 'proposed',
    yt_video_id TEXT,
    yt_title TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mixes (
    video_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    parts TEXT NOT NULL,
    hint TEXT,
    status TEXT NOT NULL DEFAULT 'review',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_fixes (
    id INTEGER PRIMARY KEY,
    video_id TEXT NOT NULL,
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    reason TEXT,
    undone INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_proposals (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed',
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS phone_reports (
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE,
    text TEXT NOT NULL,
    context TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    reported_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artist_genres (
    artist_key TEXT PRIMARY KEY,
    artist TEXT NOT NULL,
    genre TEXT NOT NULL,
    tags TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seeds (
    video_id TEXT PRIMARY KEY,
    seeded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS yt_playlists (
    yt_id TEXT PRIMARY KEY,
    title TEXT,
    url TEXT NOT NULL,
    item_count INTEGER,
    decision TEXT,
    snooze_until TEXT,
    seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS replacements (
    video_id TEXT PRIMARY KEY,
    name TEXT,
    candidates TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    chosen TEXT,
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS new_batches (
    id INTEGER PRIMARY KEY,
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    video_ids TEXT NOT NULL,
    titles TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    snooze_until TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS unwatched_playlists (
    playlist_id INTEGER PRIMARY KEY REFERENCES playlists(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS playlist_items (
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    video_id TEXT NOT NULL REFERENCES tracks(video_id),
    position INTEGER,
    removed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (playlist_id, video_id)
);
"""

STATUSES = (
    "new",
    "downloaded",
    "review",
    "approved",
    "written",
    "failed",
    "skipped",
    "mix",
    "split",
)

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
    "origin",
    "genre",
    "segment",
    "pre_mix",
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
    # Where the song came from: "playlist" (what you added to a YouTube playlist) or
    # "recommendation" (something you approved in Recommendations). Never mixed up.
    origin: str = "playlist"
    # A genre chosen for this song by hand. Empty means: use the artist's genre.
    genre: str | None = None
    # A part of a long mix: [start, end] seconds in the mix's audio (source_path is shared).
    segment: list[float] | None = None
    # Filed in a genre mix because its artist has only a few songs: the album fields it had
    # before ({"album", "album_artist", "release_type", "track_no"}), to restore them later.
    pre_mix: dict | None = None
    added_at: str = field(default_factory=now)
    updated_at: str = field(default_factory=now)

    @property
    def length(self) -> float | None:
        """Seconds of the filed song: its part of a mix, without what was trimmed."""
        total = self.duration
        if self.segment:
            total = max(0.0, self.segment[1] - self.segment[0])
        if not total:
            return total
        return max(0.0, total - sum(min(b, total) - min(a, total) for a, b in self.cuts))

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
        data["segment"] = json.loads(data["segment"]) if data.get("segment") else None
        data["pre_mix"] = json.loads(data["pre_mix"]) if data.get("pre_mix") else None
        return cls(**data)

    def to_row(self) -> dict:
        data = {name: getattr(self, name) for name in TRACK_FIELDS}
        data["candidates"] = json.dumps(self.candidates)
        data["cuts"] = json.dumps(self.cuts)
        data["suggestions"] = json.dumps(self.suggestions)
        data["edited"] = int(self.edited)
        data["segment"] = json.dumps(self.segment) if self.segment else None
        data["pre_mix"] = json.dumps(self.pre_mix) if self.pre_mix else None
        return data


@dataclass
class Playlist:
    id: int
    url: str
    title: str | None
    added_at: str
    last_run_at: str | None
    rec_playlist_id: str | None = None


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
            if "origin" not in cols:
                self.conn.execute(
                    "ALTER TABLE tracks ADD COLUMN origin TEXT NOT NULL DEFAULT 'playlist'"
                )
            if "genre" not in cols:
                self.conn.execute("ALTER TABLE tracks ADD COLUMN genre TEXT")
            if "segment" not in cols:
                self.conn.execute("ALTER TABLE tracks ADD COLUMN segment TEXT")
            if "pre_mix" not in cols:
                self.conn.execute("ALTER TABLE tracks ADD COLUMN pre_mix TEXT")
            pl_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(playlists)")}
            if "rec_playlist_id" not in pl_cols:
                self.conn.execute("ALTER TABLE playlists ADD COLUMN rec_playlist_id TEXT")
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

    def backup(self, reason: str, min_age: float = 0, keep: int = 20) -> Path | None:
        """Copy the state database to ``backups/`` next to it (a consistent copy, safe while the
        app runs). Skipped if the newest backup is younger than ``min_age`` seconds. Only the
        newest ``keep`` are kept. Returns the new file, or None if skipped."""
        folder = self.path.parent / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        existing = sorted(folder.glob("state-*.sqlite"))
        if existing and time.time() - existing[-1].stat().st_mtime < min_age:
            return None
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe = "".join(c if c.isalnum() else "-" for c in reason)[:30]
        dest = folder / f"state-{stamp}-{safe}.sqlite"
        with self.lock:
            self.conn.commit()  # a half-finished transaction would stall the copy
            target = sqlite3.connect(dest)
            try:
                self.conn.backup(target)
            finally:
                target.close()
        for old in sorted(folder.glob("state-*.sqlite"))[:-keep]:
            old.unlink(missing_ok=True)
        return dest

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

    def recent_tracks(self, since: str, limit: int = 60) -> list[Track]:
        """Songs that changed since a time, newest first (for the "just added" list)."""
        rows = self._all(
            "SELECT * FROM tracks WHERE updated_at >= ? AND status NOT IN ('new', 'skipped') "
            "ORDER BY updated_at DESC LIMIT ?",
            (since, limit),
        )
        return [Track.from_row(r) for r in rows]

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
            "SELECT t.* FROM tracks t WHERE t.origin = 'playlist' AND NOT EXISTS "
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
            c.execute("DELETE FROM mixes WHERE video_id = ?", (video_id,))
            c.execute("DELETE FROM tracks WHERE video_id = ?", (video_id,))

    def add_track(self, track: Track) -> bool:
        """Insert a new track. False if that video is already known."""
        row = track.to_row()
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self.tx() as c:
            cur = c.execute(
                f"INSERT OR IGNORE INTO tracks ({cols}) VALUES ({marks})", tuple(row.values())
            )
            return bool(cur.rowcount)

    # recommendations -----------------------------------------------------------------------

    def add_recommendation(self, rec: dict) -> int | None:
        """Remember a suggestion. Returns its id, or None if that song was suggested before."""
        stamp = now()
        row = {
            "kind": rec["kind"],
            "key": rec["key"],
            "artist": rec["artist"],
            "title": rec["title"],
            "album": rec.get("album"),
            "year": rec.get("year"),
            "duration": rec.get("duration"),
            "reason": rec["reason"],
            "playlist_id": rec.get("playlist_id"),
            "seed_id": rec.get("seed_id"),
            "status": rec.get("status", "proposed"),
            "yt_video_id": rec.get("yt_video_id"),
            "yt_title": rec.get("yt_title"),
            "created_at": stamp,
            "updated_at": stamp,
        }
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self.tx() as c:
            cur = c.execute(
                f"INSERT OR IGNORE INTO recommendations ({cols}) VALUES ({marks})",
                tuple(row.values()),
            )
            return cur.lastrowid if cur.rowcount else None

    def recommendations(self, status=None, kind=None) -> list[dict]:
        sql, where, args = "SELECT * FROM recommendations", [], []
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            where.append(f"status IN ({', '.join('?' for _ in statuses)})")
            args += statuses
        if kind is not None:
            where.append("kind = ?")
            args.append(kind)
        if where:
            sql += " WHERE " + " AND ".join(where)
        return [
            dict(r) for r in self._all(sql + " ORDER BY artist COLLATE NOCASE, album, id", args)
        ]

    def get_recommendation(self, rec_id: int) -> dict:
        row = self._one("SELECT * FROM recommendations WHERE id = ?", (rec_id,))
        if row is None:
            raise KeyError(rec_id)
        return dict(row)

    def update_recommendation(self, rec_id: int, **fields) -> None:
        fields["updated_at"] = now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE recommendations SET {sets} WHERE id = ?", (*fields.values(), rec_id))

    def set_recommendations(self, ids: Iterable[int], status: str, only_from=None) -> None:
        for i in ids:
            rec = self.get_recommendation(i)
            if only_from is None or rec["status"] in only_from:
                self.update_recommendation(i, status=status)

    def owned_keys(self) -> set[str]:
        """Normalised "artist|title" of every song already in the library or on its way."""
        from .titles import normalize

        rows = self._all(
            "SELECT artist, title, yt_title FROM tracks WHERE status IN "
            "('written', 'approved', 'review', 'downloaded')"
        )
        return {f"{normalize(r['artist'])}|{normalize(r['title'] or r['yt_title'])}" for r in rows}

    def save_mix(self, video_id: str, source: str, parts: list[dict], hint: str | None = None):
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO mixes (video_id, source, parts, hint, status, created_at) "
                "VALUES (?, ?, ?, ?, 'review', ?)",
                (video_id, source, json.dumps(parts, ensure_ascii=False), hint, now()),
            )

    def get_mix(self, video_id: str) -> dict | None:
        row = self._one("SELECT * FROM mixes WHERE video_id = ?", (video_id,))
        return {**dict(row), "parts": json.loads(row["parts"])} if row else None

    def mixes(self, status: str | None = None) -> list[dict]:
        # only mixes whose video is still known (a forgotten video leaves nothing to split)
        sql = "SELECT m.* FROM mixes m JOIN tracks t ON t.video_id = m.video_id" + (
            " WHERE m.status = ?" if status else ""
        )
        rows = self._all(sql + " ORDER BY m.created_at", (status,) if status else ())
        return [{**dict(r), "parts": json.loads(r["parts"])} for r in rows]

    def set_mix_status(self, video_id: str, status: str) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE mixes SET status = ? WHERE video_id = ?", (status, video_id))

    def add_phone_report(self, key: str, text: str, context: dict, reported_at: str | None) -> bool:
        """A bug report sent by the Android app. The same report (key) is stored once."""
        with self.lock, self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO phone_reports (key, text, context, reported_at, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (key, text, json.dumps(context, ensure_ascii=False), reported_at, now()),
            )
        return cur.rowcount > 0

    def phone_reports(self, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM phone_reports" + (" WHERE status = ?" if status else "")
        rows = self._all(sql + " ORDER BY id DESC", (status,) if status else ())
        out = []
        for r in rows:
            d = dict(r)
            d["context"] = json.loads(d["context"] or "{}")
            out.append(d)
        return out

    def set_phone_report_status(self, report_id: int, status: str) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                "UPDATE phone_reports SET status = ? WHERE id = ?", (status, report_id)
            )

    def add_ai_fix(self, video_id: str, before: dict, after: dict, reason: str | None) -> None:
        """Log a change the AI check made by itself, so it can be shown and undone."""
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT INTO ai_fixes (video_id, before, after, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (video_id, json.dumps(before), json.dumps(after), reason, now()),
            )

    def recently_fixed(self, hours: float = 24) -> set[str]:
        """Songs the AI changed in the last `hours` (not undone)."""
        from datetime import UTC, datetime, timedelta

        since = (datetime.now(UTC) - timedelta(hours=hours)).isoformat(timespec="seconds")
        rows = self._all(
            "SELECT DISTINCT video_id FROM ai_fixes WHERE undone = 0 AND created_at >= ?", (since,)
        )
        return {r["video_id"] for r in rows}

    def ai_fixes(self, video_id: str | None = None, limit: int = 200) -> list[dict]:
        sql = "SELECT * FROM ai_fixes WHERE undone = 0" + (" AND video_id = ?" if video_id else "")
        rows = self._all(
            sql + " ORDER BY id DESC LIMIT ?", (video_id, limit) if video_id else (limit,)
        )
        return [
            {**dict(r), "before": json.loads(r["before"]), "after": json.loads(r["after"])}
            for r in rows
        ]

    def undo_ai_fix(self, fix_id: int) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE ai_fixes SET undone = 1 WHERE id = ?", (fix_id,))

    def add_ai_proposal(self, kind: str, payload: dict, reason: str) -> bool:
        """Store a proposal. The same proposal (even one you rejected) is never stored twice."""
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        with self.lock, self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO ai_proposals (key, kind, payload, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (f"{kind}:{body}", kind, body, reason, now()),
            )
        return cur.rowcount > 0

    def ai_proposals(self, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM ai_proposals" + (" WHERE status = ?" if status else "")
        rows = self._all(sql + " ORDER BY kind, id", (status,) if status else ())
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def set_ai_status(self, ids: Iterable[int], status: str, note: str | None = None) -> None:
        with self.lock, self.conn:
            for i in ids:
                self.conn.execute(
                    "UPDATE ai_proposals SET status = ?, note = ? WHERE id = ?", (status, note, i)
                )

    def set_artist_genre(self, artist: str, genre: str, tags: list[str] | None = None) -> None:
        from .titles import normalize

        with self.tx() as c:
            c.execute(
                "INSERT INTO artist_genres (artist_key, artist, genre, tags, updated_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(artist_key) DO UPDATE SET "
                "genre = excluded.genre, tags = excluded.tags, updated_at = excluded.updated_at",
                (normalize(artist), artist, genre, json.dumps(tags or []), now()),
            )

    def artist_tags(self) -> list[tuple[str, str, list[str]]]:
        """(artist, genre, raw tags) for every scanned artist."""
        return [
            (r["artist"], r["genre"], json.loads(r["tags"] or "[]"))
            for r in self._all("SELECT * FROM artist_genres")
        ]

    def artist_genres(self) -> dict[str, str]:
        """normalised artist -> genre, for every artist already scanned."""
        return {r["artist_key"]: r["genre"] for r in self._all("SELECT * FROM artist_genres")}

    def mark_seeded(self, video_id: str) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO seeds (video_id, seeded_at) VALUES (?, ?) "
                "ON CONFLICT(video_id) DO UPDATE SET seeded_at = excluded.seeded_at",
                (video_id, now()),
            )

    def least_recent_seeds(self, limit: int) -> list[Track]:
        rows = self._all(
            "SELECT t.* FROM tracks t LEFT JOIN seeds s ON s.video_id = t.video_id "
            "WHERE t.status = 'written' AND t.artist IS NOT NULL AND t.title IS NOT NULL "
            "ORDER BY s.seeded_at IS NOT NULL, s.seeded_at, t.added_at LIMIT ?",
            (limit,),
        )
        return [Track.from_row(r) for r in rows]

    def playlist_of(self, video_id: str) -> int | None:
        row = self._one(
            "SELECT playlist_id FROM playlist_items WHERE video_id = ? AND removed = 0 "
            "ORDER BY playlist_id LIMIT 1",
            (video_id,),
        )
        return row["playlist_id"] if row else None

    def set_rec_playlist(self, playlist_id: int, yt_playlist_id: str) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE playlists SET rec_playlist_id = ? WHERE id = ?",
                (yt_playlist_id, playlist_id),
            )

    def rec_playlist(self, playlist_id: int) -> str | None:
        row = self._one("SELECT rec_playlist_id FROM playlists WHERE id = ?", (playlist_id,))
        return row["rec_playlist_id"] if row else None

    def mark_trial_accepted(self, video_ids: Iterable[str]) -> int:
        """A song from a *_recommendations trial playlist was moved into a real playlist."""
        ids = list(video_ids)
        if not ids:
            return 0
        marks = ", ".join("?" for _ in ids)
        rows = self._all(
            "SELECT id FROM recommendations WHERE status = 'in_trial' "
            f"AND yt_video_id IN ({marks})",
            ids,
        )
        for r in rows:
            self.update_recommendation(r["id"], status="accepted")
        return len(rows)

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
