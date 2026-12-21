# ruff: noqa: E501
"""Notice what you saved on YouTube, and ask before downloading any of it.

Every half hour (while TrackDigger runs) it looks at your YouTube account for
- playlists it has never heard of: "watch it?" (and download everything, or only what you add
  from now on),
- new songs in playlists it watches: "download these?".
Nothing is downloaded until you say yes. Answers come from the web page, or from the dialog the
menu-bar app shows.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from .db import Track, now

if TYPE_CHECKING:
    from .pipeline import Engine

SNOOZE = timedelta(hours=6)


def yt_id(url: str) -> str | None:
    m = re.search(r"[?&]list=([\w-]+)", url or "")
    return m.group(1) if m else None


def _later() -> str:
    return (datetime.now(UTC) + SNOOZE).isoformat(timespec="seconds")


def _awake(snooze_until: str | None) -> bool:
    return not snooze_until or snooze_until <= datetime.now(UTC).isoformat()


def scan(engine: Engine) -> dict:
    """Look for new playlists and new songs. Changes nothing but the questions list."""
    st = engine.state
    result = {"new_playlists": 0, "new_batches": 0, "error": None}
    lister = getattr(engine.backend, "list_account_playlists", None)
    followed = {yt_id(p.url): p for p in st.playlists()}
    if lister is not None:
        try:
            found = lister(engine.settings.cookies_spec())
        except Exception as e:  # noqa: BLE001 - shown on the Discover page
            result["error"] = str(e)
            found = []
        for pl in found:
            known = st._one("SELECT * FROM yt_playlists WHERE yt_id = ?", (pl["id"],))
            if known is None:
                decision = "watch" if pl["id"] in followed else None
                with st.tx() as c:
                    c.execute(
                        "INSERT INTO yt_playlists (yt_id, title, url, item_count, decision, seen_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (pl["id"], pl["title"], pl["url"], pl.get("count"), decision, now()),
                    )
                result["new_playlists"] += decision is None
            else:
                with st.tx() as c:
                    c.execute(
                        "UPDATE yt_playlists SET title = ?, item_count = ? WHERE yt_id = ?",
                        (pl["title"], pl.get("count"), pl["id"]),
                    )
    unwatched = {r["playlist_id"] for r in st._all("SELECT playlist_id FROM unwatched_playlists")}
    waiting = set(queued(engine))
    result["failed_playlists"] = {}
    for p in st.playlists():
        if p.id in unwatched:
            continue
        if p.id in waiting:  # you already said yes: it downloads as soon as it is its turn
            with st.tx() as c:
                c.execute(
                    "DELETE FROM new_batches WHERE playlist_id = ? AND status = 'pending'", (p.id,)
                )
            continue
        try:
            listing = engine.backend.list_playlist(p.url, engine.settings.cookies_spec())
        except Exception as e:  # noqa: BLE001 - YouTube sometimes fails once; see _scan_youtube
            result["failed_playlists"][p.title or p.url] = str(e)
            continue
        have = {
            r["video_id"]
            for r in st._all("SELECT video_id FROM playlist_items WHERE playlist_id = ?", (p.id,))
        }
        known = {r["video_id"] for r in st._all("SELECT video_id FROM tracks")}
        fresh = [e for e in listing.entries if e["id"] not in have and e["id"] not in known]
        batch = st._one(
            "SELECT * FROM new_batches WHERE playlist_id = ? AND status = 'pending'", (p.id,)
        )
        if not fresh:
            if batch:
                with st.tx() as c:
                    c.execute("DELETE FROM new_batches WHERE id = ?", (batch["id"],))
            continue
        ids = json.dumps([e["id"] for e in fresh])
        titles = json.dumps([e.get("title") or e["id"] for e in fresh], ensure_ascii=False)
        with st.tx() as c:
            if batch:
                c.execute(
                    "UPDATE new_batches SET video_ids = ?, titles = ? WHERE id = ?",
                    (ids, titles, batch["id"]),
                )
            else:
                c.execute(
                    "INSERT INTO new_batches (playlist_id, video_ids, titles, created_at) VALUES (?, ?, ?, ?)",
                    (p.id, ids, titles, now()),
                )
                result["new_batches"] += 1
    return result


def pending(engine: Engine) -> list[dict]:
    """The questions waiting for you, oldest first."""
    st = engine.state
    out = []
    for r in st._all("SELECT * FROM yt_playlists WHERE decision IS NULL ORDER BY seen_at, title"):
        if not _awake(r["snooze_until"]):
            continue
        n = r["item_count"]
        out.append(
            {
                "kind": "playlist",
                "id": r["yt_id"],
                "title": r["title"],
                "message": f"Playlist \u201c{r['title']}\u201d"
                + (f" ({n} songs)" if n else "")
                + " is in your YouTube account. Do you want TrackDigger to watch it?",
                "choices": [
                    ("all", "Download all and watch"),
                    ("new", "Watch, only new songs"),
                    ("ignore", "Don't watch"),
                ],
            }
        )
    for r in st._all("SELECT * FROM new_batches WHERE status = 'pending' ORDER BY id"):
        if not _awake(r["snooze_until"]):
            continue
        titles = json.loads(r["titles"])
        pl = st.get_playlist(r["playlist_id"])
        shown = "\n".join(f"\u2022 {t}" for t in titles[:6]) + (
            f"\n\u2026 and {len(titles) - 6} more" if len(titles) > 6 else ""
        )
        out.append(
            {
                "kind": "batch",
                "id": r["id"],
                "title": pl.title or pl.url,
                "titles": titles,
                "message": f"{len(titles)} newly available in \u201c{pl.title or pl.url}\u201d:\n{shown}\n"
                + (
                    f"Downloading also fetches {waiting} other songs of this playlist that are "
                    "still waiting.\n"
                    if (waiting := len(st.tracks(status="new", playlist_id=pl.id)))
                    else ""
                )
                + "Download them?",
                "choices": [
                    ("download", "Download"),
                    ("skip", "Skip these songs"),
                    ("later", "Not now"),
                    ("stop", "Stop watching"),
                ],
            }
        )
    return out


def answer(engine: Engine, kind: str, ident: str, choice: str) -> int | None:
    """Apply an answer. Returns a playlist id that should be synced now, if any."""
    st = engine.state
    if kind == "playlist":
        row = st._one("SELECT * FROM yt_playlists WHERE yt_id = ?", (ident,))
        if row is None:
            raise KeyError(ident)
        if choice == "later":
            with st.tx() as c:
                c.execute(
                    "UPDATE yt_playlists SET snooze_until = ? WHERE yt_id = ?", (_later(), ident)
                )
            return None
        if choice == "ignore":
            with st.tx() as c:
                c.execute("UPDATE yt_playlists SET decision = 'ignore' WHERE yt_id = ?", (ident,))
            return None
        if choice not in ("all", "new"):
            raise ValueError(choice)
        pl = st.add_playlist(row["url"], row["title"])
        with st.tx() as c:
            c.execute("UPDATE yt_playlists SET decision = 'watch' WHERE yt_id = ?", (ident,))
            c.execute("DELETE FROM unwatched_playlists WHERE playlist_id = ?", (pl.id,))
        if choice == "all":
            _queue(st, pl.id)
            return pl.id
        # only what you add from now on: record today's songs as known, without downloading
        listing = engine.backend.list_playlist(pl.url, engine.settings.cookies_spec())
        new, _ = st.sync_items(pl.id, listing.entries)
        for vid in new:
            engine.skip(vid)
        st.mark_run(pl.id, listing.title)
        return None
    if kind == "batch":
        row = st._one("SELECT * FROM new_batches WHERE id = ?", (int(ident),))
        if row is None:
            raise KeyError(ident)
        if choice == "later":
            with st.tx() as c:
                c.execute(
                    "UPDATE new_batches SET snooze_until = ? WHERE id = ?", (_later(), row["id"])
                )
            return None
        if choice == "stop":
            with st.tx() as c:
                c.execute(
                    "INSERT OR IGNORE INTO unwatched_playlists (playlist_id) VALUES (?)",
                    (row["playlist_id"],),
                )
                c.execute("DELETE FROM new_batches WHERE id = ?", (row["id"],))
            return None
        if choice == "skip":
            # remember the songs as seen and skipped: never asked about, never downloaded
            ids, titles = json.loads(row["video_ids"]), json.loads(row["titles"])
            with st.tx() as c:
                for pos, (vid, title) in enumerate(zip(ids, titles, strict=False)):
                    if not c.execute("SELECT 1 FROM tracks WHERE video_id = ?", (vid,)).fetchone():
                        t = Track(video_id=vid, yt_title=title or vid, status="skipped")
                        r = t.to_row()
                        c.execute(
                            f"INSERT INTO tracks ({', '.join(r)}) VALUES ({', '.join('?' for _ in r)})",
                            tuple(r.values()),
                        )
                    c.execute(
                        "INSERT OR IGNORE INTO playlist_items (playlist_id, video_id, position, "
                        "removed) VALUES (?, ?, ?, 0)",
                        (row["playlist_id"], vid, 100000 + pos),
                    )
                c.execute("DELETE FROM new_batches WHERE id = ?", (row["id"],))
            return None
        if choice == "download":
            _queue(st, row["playlist_id"])
            with st.tx() as c:
                c.execute("DELETE FROM new_batches WHERE id = ?", (row["id"],))
            return row["playlist_id"]
        raise ValueError(choice)
    raise ValueError(kind)


def _queue(st, playlist_id: int) -> None:
    """Remember a yes until that playlist has been downloaded (it survives restarts)."""
    with st.tx() as c:
        c.execute(
            "DELETE FROM new_batches WHERE playlist_id = ? AND status = 'approved'", (playlist_id,)
        )
        c.execute(
            "INSERT INTO new_batches (playlist_id, video_ids, titles, status, created_at) "
            "VALUES (?, '[]', '[]', 'approved', ?)",
            (playlist_id, now()),
        )


def queued(engine: Engine) -> list[int]:
    """Playlists you said yes to that have not been downloaded yet, oldest yes first."""
    rows = engine.state._all(
        "SELECT playlist_id, MIN(id) AS first FROM new_batches WHERE status = 'approved' "
        "GROUP BY playlist_id ORDER BY first"
    )
    return [r["playlist_id"] for r in rows]


def downloaded(engine: Engine, playlist_ids: list[int]) -> None:
    """Those playlists have been synced: their yes is used up. A playlist whose listing failed
    keeps its yes (its last successful sync is older than the yes), and is tried again."""
    with engine.state.tx() as c:
        c.executemany(
            "DELETE FROM new_batches WHERE playlist_id = ? AND status = 'approved' "
            "AND created_at <= COALESCE((SELECT last_run_at FROM playlists WHERE id = ?), '')",
            [(i, i) for i in playlist_ids],
        )
