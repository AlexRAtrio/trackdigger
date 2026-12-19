"""Recommendations: songs you might want, kept strictly apart from your playlists.

Nothing here downloads anything on its own.

* *From your library* (album and artist): the missing songs of albums you have, and an artist's
  best-known songs. They wait in the app until you approve them, and only approved ones are
  downloaded (on the next Sync).
* *Wider discovery*: songs by artists similar to yours (Deezer's "related artists", or Last.fm
  if you have a key) are found on YouTube and added to a private
  ``<playlist>_recommendations`` playlist on your YouTube account. You listen there and move the
  ones you like into the real playlist, and the next Sync downloads them like any other song.

Every suggestion is remembered, so nothing is proposed twice, and a song in your library is never
proposed.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from .db import Track
from .metadata import recs as sources
from .metadata.chain import VARIANT_WORDS, same_artist, same_title
from .titles import clean_channel, normalize, parse_title
from .ytapi import QuotaExceeded, YouTubeAPI, YouTubeError
from .ytauth import AuthError

if TYPE_CHECKING:
    from .pipeline import Engine, Job

log = logging.getLogger(__name__)

MIN_OWNED_FOR_ALBUM = 2  # suggest the rest of an album once you have this many of its songs
MIN_OWNED_FOR_ARTIST = 2
TOP_PER_ARTIST = 5
SEEDS_PER_RUN = 8
SEEDS_PER_GENRE_RUN = 12
SIMILAR_PER_SEED = 3
SIMILAR_MIN_MATCH = 0.3
TRIAL_ADDS_PER_RUN = 20
MAX_DURATION_GAP = 20


def key_of(artist: str, title: str) -> str:
    return f"{normalize(artist)}|{normalize(title)}"


def pick_video(
    results: list[dict], artist: str, title: str, seconds: float | None = None
) -> dict | None:
    """The YouTube result that really is this song: right artist, right title, not a cover,
    karaoke or live version, and about the right length. None if nothing qualifies."""
    best, best_rank = None, None
    wanted_variants = {m.lower() for m in VARIANT_WORDS.findall(title)}
    for order, r in enumerate(results):
        video_title = r.get("title") or ""
        parsed = parse_title(video_title, r.get("channel") or r.get("uploader"))
        channel = clean_channel(r.get("channel") or r.get("uploader")) or ""
        artist_ok = (parsed.artist and same_artist(parsed.artist, artist)) or same_artist(
            channel, artist
        )
        # "Artist - Song" titles, or a Topic/official channel whose video is named just "Song".
        title_ok = same_title(parsed.title, title) or same_title(video_title, title)
        if not (artist_ok and title_ok):
            continue
        extra = {m.lower() for m in VARIANT_WORDS.findall(video_title)} - wanted_variants
        if extra:
            continue
        length = r.get("duration")
        if seconds and length and abs(seconds - length) > MAX_DURATION_GAP:
            continue
        official = "topic" in (r.get("channel") or "").lower() or same_artist(channel, artist)
        rank = (not official, abs(seconds - length) if seconds and length else 0, order)
        if best_rank is None or rank < best_rank:
            best, best_rank = r, rank
    return best


class Recommender:
    def __init__(self, engine: Engine, api: YouTubeAPI | None = None):
        self.engine = engine
        self.api = api

    # helpers -----------------------------------------------------------------------------

    @property
    def state(self):
        return self.engine.state

    def _owned(self) -> list[tuple[str, str]]:
        rows = self.state.tracks(status=("written", "approved", "review", "downloaded"))
        return [(t.artist or "", t.title or t.yt_title) for t in rows]

    @staticmethod
    def _is_owned(owned: list[tuple[str, str]], artist: str, title: str) -> bool:
        return any(same_artist(a, artist) and same_title(t, title) for a, t in owned)

    def _add(self, kind: str, artist: str, title: str, reason: str, **extra) -> int | None:
        return self.state.add_recommendation(
            {"kind": kind, "key": key_of(artist, title), "artist": artist, "title": title,
             "reason": reason, **extra}
        )  # fmt: skip

    # genres ------------------------------------------------------------------------------

    def _library_artists(self) -> dict[str, list[Track]]:
        by_artist: dict[str, list[Track]] = {}
        for t in self.state.tracks(status="written"):
            if t.artist:
                by_artist.setdefault(t.artist, []).append(t)
        return by_artist

    def scan_genres(self, job: Job) -> int:
        """Work out a broad genre for every artist in the library (new artists only)."""
        known = self.state.artist_genres()
        todo = [a for a in self._library_artists() if normalize(a) not in known]
        job.total += len(todo)
        job.say(f"Looking up genres for {len(todo)} artists…")
        for artist in todo:
            job.checkpoint()
            try:
                tags = sources.artist_genres(self.engine.http, artist)
            except Exception:  # noqa: BLE001 - offline: try again on the next scan
                log.debug("Genre lookup failed for %s", artist, exc_info=True)
                job.done += 1
                continue
            self.state.set_artist_genre(artist, sources.genre_of_tags(tags), tags)
            job.done += 1
        # Earlier scans may hold genres from outside the list: fold them in from the saved tags.
        for artist, genre, tags in self.state.artist_tags():
            if genre not in sources.GENRES:
                self.state.set_artist_genre(artist, sources.genre_of_tags(tags), tags)
        tagged = self.tag_library(job)
        job.say(f"Genres done. {tagged} song file(s) got a genre tag.")
        return len(todo)

    def tag_library(self, job: Job | None = None) -> int:
        """Write each artist's genre into the MP3 tags of the songs in the library."""
        from . import library

        genres = self.state.artist_genres()
        changed = 0
        for t in self.state.tracks(status="written"):
            genre = t.genre or genres.get(normalize(t.artist))
            if genre and t.output_path and Path(t.output_path).exists():
                if job:
                    job.checkpoint()
                if library.set_genre(Path(t.output_path), genre):
                    changed += 1
        return changed

    def genre_summary(self) -> list[dict]:
        """[{"genre", "artists", "songs"}], biggest first, for the genre buttons."""
        genres = self.state.artist_genres()
        out: dict[str, dict] = {}
        for artist, songs in self._library_artists().items():
            g = genres.get(normalize(artist))
            if not g:
                continue
            row = out.setdefault(g, {"genre": g, "artists": 0, "songs": 0})
            row["artists"] += 1
            row["songs"] += len(songs)
        return sorted(out.values(), key=lambda r: (r["genre"] == sources.OTHER, -r["songs"]))

    # finding -----------------------------------------------------------------------------

    def find(self, job: Job, genre: str | None = None) -> int:
        """Look for new suggestions and, if YouTube is connected, fill the trial playlists.
        With a genre, only artists of that genre are considered."""
        found = 0
        owned = self._owned()
        self._only: set[str] | None = None
        if genre:
            genres = self.state.artist_genres()
            self._only = {k for k, g in genres.items() if g == genre}
            job.say(f"Genre: {genre} ({len(self._only)} artists)")
        job.say("Looking for the rest of your albums…")
        found += self._from_albums(job, owned)
        job.checkpoint()
        job.say("Looking for popular songs by your artists…")
        found += self._from_artists(job, owned)
        job.checkpoint()
        job.say("Looking for songs from similar artists…")
        found += self._from_similar(job, owned)
        self.add_to_trial(job)
        job.say(f"Found {found} new suggestion{'s' if found != 1 else ''}.")
        return found

    _only: set[str] | None = None  # the artists of the chosen genre; None means everyone

    def _wanted(self, artist: str | None) -> bool:
        return self._only is None or normalize(artist) in self._only

    def _from_albums(self, job: Job, owned: list[tuple[str, str]]) -> int:
        groups: dict[tuple[str, str], list[Track]] = {}
        for t in self.state.tracks(status="written"):
            if not self._wanted(t.album_artist or t.artist):
                continue
            if t.album and t.album != "Singles" and t.release_type != "compilation":
                groups.setdefault((t.album_artist or t.artist or "", t.album), []).append(t)
        added = 0
        for (artist, album), mine in groups.items():
            if len(mine) < MIN_OWNED_FOR_ALBUM or not artist:
                continue
            job.checkpoint()
            info = sources.album_tracks(self.engine.http, artist, album)
            if not info or not info["tracks"]:
                continue
            missing = [t for t in info["tracks"] if not self._is_owned(owned, artist, t["title"])]
            for t in missing:
                if self._add(
                    "album",
                    artist,
                    t["title"],
                    f"On “{album}”, which you have {len(mine)} of {len(info['tracks'])} songs from",
                    album=album,
                    year=info.get("year"),
                    duration=t.get("seconds"),
                    seed_id=mine[0].video_id,
                ):
                    added += 1
        return added

    def _from_artists(self, job: Job, owned: list[tuple[str, str]]) -> int:
        by_artist: dict[str, list[Track]] = {}
        for t in self.state.tracks(status="written"):
            if t.artist and self._wanted(t.artist):
                by_artist.setdefault(t.artist, []).append(t)
        added = 0
        for artist, mine in by_artist.items():
            if len(mine) < MIN_OWNED_FOR_ARTIST:
                continue
            job.checkpoint()
            top = sources.artist_top_tracks(self.engine.http, artist)
            n = 0
            for t in top:
                if n >= TOP_PER_ARTIST:
                    break
                if self._is_owned(owned, artist, t["title"]):
                    continue
                n += 1
                if self._add(
                    "artist",
                    artist,
                    t["title"],
                    f"One of {artist}’s most played songs",
                    album=t.get("album"),
                    duration=t.get("seconds"),
                    seed_id=mine[0].video_id,
                ):
                    added += 1
        return added

    def _from_similar(self, job: Job, owned: list[tuple[str, str]]) -> int:
        key = self.engine.settings.lastfm_key  # optional: Last.fm's API is paid now
        added = 0
        if self._only is None:
            seeds = self.state.least_recent_seeds(SEEDS_PER_RUN)
        else:
            pool = self.state.least_recent_seeds(100000)
            seeds = [s for s in pool if self._wanted(s.artist)][:SEEDS_PER_GENRE_RUN]
        fallback = next(iter(self.state.playlists()), None)
        for seed in seeds:
            job.checkpoint()
            n = 0
            if key:
                similar = sources.similar_tracks(self.engine.http, key, seed.artist, seed.title)
            else:
                similar = sources.related_artist_songs(self.engine.http, seed.artist)
            for s in similar:
                if n >= SIMILAR_PER_SEED:
                    break
                if s["match"] < SIMILAR_MIN_MATCH or self._is_owned(owned, s["artist"], s["title"]):
                    continue
                # Imported songs belong to no playlist: use your first one for the trial songs.
                playlist_id = self.state.playlist_of(seed.video_id) or (
                    fallback.id if fallback else None
                )
                if playlist_id is None:
                    continue
                if self._add(
                    "similar",
                    s["artist"],
                    s["title"],
                    f"Similar to {seed.artist} – {seed.title}"
                    if key
                    else f"By an artist similar to {seed.artist}",
                    playlist_id=playlist_id,
                    seed_id=seed.video_id,
                ):
                    n += 1
                    added += 1
            self.state.mark_seeded(seed.video_id)
        return added

    # YouTube -----------------------------------------------------------------------------

    def resolve(self, rec: dict) -> dict | None:
        """Find the song on YouTube and remember which video it is."""
        if rec.get("yt_video_id"):
            return {"id": rec["yt_video_id"], "title": rec.get("yt_title")}
        cookies = self.engine.settings.cookies_spec()
        results = self.engine.backend.search(f"{rec['artist']} {rec['title']}", cookies, 6)
        hit = pick_video(results, rec["artist"], rec["title"], rec.get("duration"))
        if hit is None:
            self.state.update_recommendation(
                rec["id"], status="not_found", note="No matching video on YouTube"
            )
            return None
        self.state.update_recommendation(
            rec["id"], yt_video_id=hit["id"], yt_title=hit.get("title")
        )
        rec["yt_video_id"], rec["yt_title"] = hit["id"], hit.get("title")
        return hit

    def add_to_trial(self, job: Job) -> int:
        """Put new "similar" suggestions into the <playlist>_recommendations YouTube playlists."""
        todo = self.state.recommendations(status="proposed", kind="similar")
        if not todo:
            return 0
        auth = self.engine.auth
        if not auth.connected:
            job.say(
                f"{len(todo)} similar songs are waiting. Connect YouTube (Recommendations page) "
                "to add them to your trial playlist."
            )
            return 0
        api = self.api or YouTubeAPI(auth)
        added = 0
        try:
            for rec in todo[:TRIAL_ADDS_PER_RUN]:
                job.checkpoint()
                hit = self.resolve(rec)
                if hit is None:
                    job.say(f"  No YouTube video found for {rec['artist']} - {rec['title']}")
                    continue
                twin = [
                    r
                    for r in self.state.recommendations(status=("in_trial", "accepted"))
                    if r["yt_video_id"] == hit["id"]
                ]
                if twin:
                    self.state.update_recommendation(rec["id"], status="rejected", note="Duplicate")
                    continue
                playlist = self.state.get_playlist(rec["playlist_id"])
                yt_playlist = self.state.rec_playlist(playlist.id)
                if not yt_playlist:
                    name = f"{playlist.title or 'playlist'}_recommendations"
                    yt_playlist = api.ensure_playlist(
                        name, "Trial songs suggested by TrackDigger. Move the ones you like."
                    )
                    self.state.set_rec_playlist(playlist.id, yt_playlist)
                api.add_video(yt_playlist, hit["id"])
                self.state.update_recommendation(rec["id"], status="in_trial")
                job.say(
                    f"  Added to {playlist.title}_recommendations: {rec['artist']} - {rec['title']}"
                )
                added += 1
        except QuotaExceeded as e:
            job.say(str(e))
        except (AuthError, YouTubeError) as e:
            job.say(f"YouTube: {e}")
        return added

    # downloading approved songs ----------------------------------------------------------

    def download_approved(self, job: Job) -> int:
        """Download the songs you approved. Only these, only now. Returns how many were added."""
        from .pipeline import PENDING

        todo = self.state.recommendations(status="approved")
        # Songs left over from an interrupted run are retried too.
        retry = [t for t in self.state.tracks(status=PENDING) if t.origin == "recommendation"]
        if not todo and not retry:
            return 0
        job.say(f"Downloading {len(todo) + len(retry)} song(s) you approved from Recommendations")
        job.total += len(todo) + len(retry)
        done = 0
        for rec in todo:
            job.checkpoint()
            try:
                hit = self.resolve(rec)
            except Exception as e:  # noqa: BLE001 - one bad search must not stop the rest
                job.say(f"  Search failed for {rec['artist']} - {rec['title']}: {e}")
                job.done += 1
                continue
            if hit is None:
                job.say(f"  Not found on YouTube: {rec['artist']} - {rec['title']}")
                job.done += 1
                continue
            track = Track(
                video_id=hit["id"],
                yt_title=hit.get("title") or rec["title"],
                yt_channel=hit.get("channel"),
                duration=hit.get("duration"),
                artist=rec["artist"],
                title=rec["title"],
                origin="recommendation",
            )
            if not self.state.add_track(track):
                self.state.update_recommendation(
                    rec["id"], status="downloaded", note="Already in your library"
                )
                job.done += 1
                continue
            self.state.update_recommendation(rec["id"], status="downloaded")
            retry.append(track)
            job.done += 1
        for track in retry:
            job.checkpoint()
            track = self.engine.process(track, job)
            if track.status == "approved":
                self.engine.write(track, job)
            done += 1
        return done


__all__ = ["Recommender", "key_of", "pick_video"]
