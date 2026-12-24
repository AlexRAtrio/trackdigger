"""The playlist-to-library pipeline.

    list playlist -> record new videos -> download -> match metadata -> suggest trims
        -> auto-approve confident matches (others wait for review) -> render MP3 + tags + covers

Each step records its result in the state DB, so a run can stop at any point and the next run
continues where it left off, touching only new or unfinished songs.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

from . import ai, audio, importer, library, mixsplit, replace, tidy
from . import youtube as yt
from .ai import AIClient, WebSearch, tracklist_prompt
from .config import Settings
from .db import State, Track, now
from .metadata import Http, match
from .metadata.sources import Candidate
from .recommend import Recommender
from .titles import ParsedTitle
from .ytauth import YouTubeAuth

log = logging.getLogger("trackdigger")
NO_ARTIST = {"unknown", "unknown artist", "various", "various artists", "n/a", "?", "none", "-"}

PENDING = ("new", "failed", "downloaded")
MIN_SILENCE_SUGGESTION = 3.0  # seconds; shorter gaps are normal song intros and outros


@dataclass
class Job:
    """Progress of a run, polled by the web UI."""

    label: str = ""
    running: bool = False
    done: int = 0
    total: int = 0
    finished_ok: bool = False  # a run that got to its end (not stopped)
    unit: str = "songs"  # what done/total count, shown next to the progress
    lines: list[str] = field(default_factory=list)
    started_at: str | None = None
    finished_at: str | None = None
    stop_requested: bool = False
    # Set while the job may run; cleared to pause. Checked between songs and during downloads.
    _go: threading.Event = field(default_factory=threading.Event, repr=False)

    def __post_init__(self) -> None:
        self._go.set()

    @property
    def paused(self) -> bool:
        return self.running and not self._go.is_set()

    def say(self, msg: str) -> None:
        log.info(msg)
        self.lines.append(msg)
        del self.lines[:-200]

    def pause(self) -> None:
        if self.running and self._go.is_set():
            self._go.clear()
            self.say("Paused. The current download is on hold until you resume.")

    def resume(self) -> None:
        if not self._go.is_set():
            self._go.set()
            self.say("Resumed.")

    def stop(self) -> None:
        if self.running and not self.stop_requested:
            self.stop_requested = True
            self._go.set()
            self.say("Stopping… Everything finished so far is kept; the next sync continues.")

    def checkpoint(self) -> None:
        """Block while paused; raise Stopped if a stop was requested."""
        self._go.wait()
        if self.stop_requested:
            raise Stopped()

    def download_hook(self, status: dict) -> None:
        """yt-dlp progress hook: hold a download while paused, abort it on stop."""
        import yt_dlp

        while not self._go.wait(0.5):
            pass
        if self.stop_requested:
            raise yt_dlp.utils.DownloadCancelled("Stopped by user")


class Stopped(Exception):
    pass


class Engine:
    def __init__(
        self,
        settings: Settings,
        state: State | None = None,
        http: Http | None = None,
        backend: ModuleType | object = yt,
    ):
        self.settings = settings
        self.library = settings.library
        if self.library not in ai.EXTRA_DIRS:
            ai.EXTRA_DIRS.append(self.library)  # a .env in the library folder is found too
        self.state = state or State.for_library(self.library)
        self.http = http or Http(cache_dir=self.library / ".trackdigger" / "http-cache")
        self.backend = backend
        self.cache_dir = self.library / ".trackdigger" / "audio"
        self.job = Job()
        self._run_lock = threading.Lock()
        self.auth = YouTubeAuth(settings)
        self.recs = Recommender(self)
        self.state.backup("start", min_age=6 * 3600)  # at most one every 6 hours
        self.ai = AIClient()
        self.web = WebSearch()

    # runs ------------------------------------------------------------------------------

    def add_playlist(self, url: str) -> int:
        return self.state.add_playlist(url.strip()).id

    def run(
        self,
        playlist_ids: list[int] | None = None,
        on_line: Callable[[str], None] | None = None,
        job: Job | None = None,
    ) -> Job:
        """Sync playlists (all by default). Only one run at a time."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("A run is already in progress")
        job = self.job = job or Job()
        self.state.backup("before-sync", min_age=3600)
        job.label, job.running, job.started_at = "Sync", True, now()
        if on_line:
            original = job.say

            def say(msg: str) -> None:
                original(msg)
                on_line(msg)

            job.say = say  # type: ignore[method-assign]
        try:
            ids = playlist_ids or [p.id for p in self.state.playlists()]
            if not ids:
                job.say("No playlists yet. Add one first.")
            try:
                for pid in ids:
                    self._sync_playlist(pid, job)
                self._replace_lost(job)
                # Only songs you approved under Recommendations, never anything else.
                self.recs.download_approved(job)
                self._write_approved(job)
                if self.regroup(job):
                    job.say("Re-organised album folders.")
            except Stopped:
                job.say("Stopped.")
            except yt.EnvironmentProblem as e:
                job.say(f"Run stopped: {e}")
            c = self.state.counts()
            job.say(
                f"Done. {c['written']} in library, {c['review']} waiting for review, "
                f"{c['failed']} failed."
            )
        finally:
            job.running = False
            job.finished_at = now()
            self._run_lock.release()
        return job

    def refile(self, job: Job | None = None) -> Job:
        """Move filed songs to where the folder rules put them now, as a run of its own."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("A run is already in progress")
        job = self.job = job or Job()
        job.label, job.running, job.started_at = "Re-file", True, now()
        try:
            moved = self.regroup(job)
            job.say(f"Re-filed the library: {moved} songs moved.")
        except Exception as e:  # noqa: BLE001
            log.debug("Re-file failed", exc_info=True)
            job.say(f"Re-filing stopped: {e}")
        finally:
            job.running = False
            job.finished_at = now()
            self._run_lock.release()
        return job

    def fix_small_artists(self, job: Job | None = None) -> Job:
        """Claude looks again at every filed song whose artist has only a few songs, or that
        has no genre: it fixes clear naming mistakes (a title used as the artist, a track
        number, a section name) and gives each a genre. Then the library is re-filed, so
        artists with only a few songs go into their genre's mix. Every change is logged and can
        be undone on the song's page."""
        from .metadata.recs import GENRES
        from .titles import normalize

        if not self.ai.configured:
            raise RuntimeError("No Anthropic API key: add it in Settings")
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("A run is already in progress")
        job = self.job = job or Job()
        job.label, job.running, job.started_at = "Fix small artists", True, now()
        try:
            self.state.backup("before-fix-small", min_age=0)
            limit = max(self.settings.small_artist_songs, 1)
            counts = self._artist_counts()
            artist_genres = self.state.artist_genres()
            self._undo_guessed_artists(job)
            recent = self.state.recently_fixed(hours=24)  # a run that was stopped: go on
            todo = [
                t
                for t in self.state.tracks(status="written")
                if t.video_id not in recent
                and t.artist != tidy.VARIOUS
                and (
                    counts.get(normalize(t.artist or ""), 0) <= limit
                    or (t.genre or artist_genres.get(normalize(t.artist or "")))
                    in (None, "", "Other")
                )
            ]
            job.total, job.unit = len(todo), "songs"
            changed: set[str] = set()
            for i in range(0, len(todo), 20):
                job.checkpoint()
                batch = todo[i : i + 20]
                rows = []
                for t in batch:
                    parent = self.state.get(t.video_id.split("~")[0]) if "~" in t.video_id else None
                    video = parent.yt_title if parent else t.yt_title
                    rows.append((video, t.yt_channel, t.artist, t.title))
                try:
                    answers = self._ai_names(rows)
                except ai.AIError as e:
                    job.say(f"  AI unavailable: {e}")
                    break
                for t, a in zip(batch, answers, strict=True):
                    job.done += 1
                    if not a:
                        continue
                    before = {"artist": t.artist, "title": t.title, "genre": t.genre}
                    t.artist, t.title = a["artist"], a["title"]
                    if t.genre in (None, "", "Other") and a["genre"] in GENRES:
                        t.genre = a["genre"]
                    after = {"artist": t.artist, "title": t.title, "genre": t.genre}
                    if after != before:
                        why = a["reason"] or "Re-checked"
                        self.state.add_ai_fix(t.video_id, before, after, why)
                        self.state.save(t)
                        changed.add(t.video_id)
                        job.say(
                            f"  {before['artist']} - {before['title']} -> "
                            f"{t.artist} - {t.title} · genre {t.genre or 'none'}"
                        )
            job.say(f"Fixed {len(changed)} songs. Re-filing the library…")
            moved = self.regroup(job, only=changed) if changed else 0  # new names in the tags
            moved += self.regroup(job)  # and every song whose artist count changed
            job.say(f"Done: {len(changed)} songs fixed, {moved} moved.")
            job.finished_ok = True
        except Stopped:
            job.say("Stopped. Re-filing what was fixed so far…")
            self.regroup(Job())
        except Exception as e:  # noqa: BLE001
            log.debug("Fix small artists failed", exc_info=True)
            job.say(f"Stopped: {e}")
        finally:
            job.running = False
            job.finished_at = now()
            self._run_lock.release()
        return job

    def scan_genres(self, job: Job | None = None) -> Job:
        """Work out each artist's genre, so recommendations can be asked for by genre."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("A run is already in progress")
        job = self.job = job or Job()
        job.label, job.running, job.started_at = "Genres", True, now()
        try:
            self.recs.scan_genres(job)
        except Stopped:
            job.say("Stopped.")
        except Exception as e:  # noqa: BLE001
            log.debug("Genre scan failed", exc_info=True)
            job.say(f"Genre scan stopped: {e}")
        finally:
            job.running = False
            job.finished_at = now()
            self._run_lock.release()
        return job

    def ai_tidy(self, job: Job | None = None) -> Job:
        """Ask the LLM for clean-up proposals. Changes nothing."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("A run is already in progress")
        job = self.job = job or Job()
        job.label, job.running, job.started_at = "AI tidy", True, now()
        try:
            tidy.find(self, job)
        except Stopped:
            job.say("Stopped.")
        except Exception as e:  # noqa: BLE001
            log.debug("AI tidy failed", exc_info=True)
            job.say(f"AI tidy stopped: {e}")
        finally:
            job.running = False
            job.finished_at = now()
            self._run_lock.release()
        return job

    def file_all(self, job: Job | None = None) -> Job:
        """Review, done by Claude: each waiting song is named by the AI (artist, title, genre),
        looked up online for its album, year and cover, and filed. Mixes whose cut points came
        from a track list (not only from silences) are named the same way and split. Trims
        are left alone: audio is never cut without you. Every change can be undone on the
        song's page."""
        if not self.ai.configured:
            raise RuntimeError("No Anthropic API key: add it in Settings")
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("A run is already in progress")
        job = self.job = job or Job()
        job.label, job.running, job.started_at = "File all with Claude", True, now()
        try:
            self.state.backup("before-file-all", min_age=0)
            mixes = [m for m in self.state.mixes(status="review") if m["source"] != "silence"]
            songs = self.state.tracks(status="review")
            job.total = len(mixes) + len(songs)
            for m in mixes:
                job.checkpoint()
                self._file_mix(m, job)
                job.done += 1
            # parts just split with no name come back to Review: name them too
            songs = self.state.tracks(status="review")
            job.total = job.done + len(songs)
            for i in range(0, len(songs), 20):
                job.checkpoint()
                self._file_songs(songs[i : i + 20], job)
            job.say(f"Done: {job.done} filed. Mixes cut only at silences and trims wait for you.")
        except Stopped:
            job.say("Stopped.")
        except Exception as e:  # noqa: BLE001
            log.debug("File all failed", exc_info=True)
            job.say(f"Stopped: {e}")
        finally:
            job.running = False
            job.finished_at = now()
            self._run_lock.release()
        return job

    def _undo_guessed_artists(self, job: Job) -> None:
        """AI fixes of the last day that put an artist written nowhere in the song's source
        (a guess, a translation, a cover's original artist): put the old name back."""
        undone = 0
        for f in self.state.ai_fixes(limit=100_000):
            b, a = f["before"], f["after"]
            artist = a.get("artist") or ""
            if not artist or artist == b.get("artist"):
                continue
            try:
                t = self.state.get(f["video_id"])
            except KeyError:
                continue
            parent = self.state.get(t.video_id.split("~")[0]) if "~" in t.video_id else None
            text = " ".join(
                x or ""
                for x in (
                    parent.yt_title if parent else t.yt_title,
                    t.yt_channel,
                    b.get("artist"),
                    b.get("title"),
                )
            )
            bad = artist.lower().strip("<>[]() ") in NO_ARTIST
            if bad or not set(_words(artist)) <= set(_words(text)):
                t.artist = b.get("artist") or None  # blank before: blank again, for Review
                if b.get("title"):
                    t.title = b["title"]
                self.state.save(t)
                self.state.undo_ai_fix(f["id"])
                undone += 1
        if undone:
            job.say(f"Put back {undone} artist names that were guesses")

    def _ai_names(self, rows: list[tuple[str, str, str, str]]) -> list[dict | None]:
        """rows: (video title, channel, artist, title) -> the AI's answer for each, in order."""
        from .metadata.recs import GENRES

        prompt = ai.file_prompt(
            [(n, v, c or "", a or "", t or "") for n, (v, c, a, t) in enumerate(rows, 1)], GENRES
        )
        from .titles import normalize

        got = {s["n"]: s for s in ai.check_songs(self.ai, prompt)}
        known = set(self.artist_names())
        out: list[dict | None] = []
        for n in range(1, len(rows) + 1):
            s = got.get(n)
            artist = " ".join(str((s or {}).get("artist") or "").split())
            if artist.lower().strip("<>[]() ") in NO_ARTIST:
                artist = ""  # not a name: better left for you in Review
            video, channel, old_artist, old_title = rows[n - 1]
            source = set(_words(" ".join(x or "" for x in rows[n - 1])))
            if artist and not (set(_words(artist)) <= source or normalize(artist) in known):
                # a name that is written nowhere (a guess, a translation, the original artist
                # of a cover): keep the one the song had
                artist = old_artist or ""
            title = mixsplit.close_brackets(" ".join(str((s or {}).get("title") or "").split()))
            genre = (s or {}).get("genre")
            out.append(
                {
                    "artist": artist,
                    "title": title,
                    "genre": genre if genre in GENRES else None,
                    "reason": " ".join(str((s or {}).get("reason") or "").split())[:300],
                }
                if artist and title
                else None
            )
        return out

    def _file_mix(self, m: dict, job: Job) -> None:
        mix = self.state.get(m["video_id"])
        parts = [dict(p) for p in m["parts"]]
        for p in parts:
            p["title"] = mixsplit.close_brackets(p.get("title") or "")
        named = [p for p in parts if p.get("title")]
        changes = []
        try:
            if named:
                ok, why = ai.judge_list(self.ai, mix.yt_title, [p["title"] for p in named])
                if not ok:
                    job.say(f"  Left in Review (not a real track list: {why}): {mix.yt_title}")
                    return
                rows = [(mix.yt_title, mix.yt_channel, p.get("artist"), p["title"]) for p in named]
                answers = self._ai_names(rows)
            else:
                answers = []
        except ai.AIError as e:
            job.say(f"  Left in Review (AI unavailable): {mix.yt_title}: {e}")
            return
        for p, s in zip(named, answers, strict=True):
            if not s:
                continue
            p["genre"] = s["genre"]
            if (s["artist"], s["title"]) != (p.get("artist"), p["title"]):
                before = {"artist": p.get("artist"), "title": p["title"]}
                p["artist"], p["title"] = s["artist"], s["title"]
                changes.append((p, before, s["reason"]))
        # a few seconds of intro with no name, and songs you already have, are not filed
        have = self._have()
        keep = []
        for p in parts:
            if not p.get("title") and p["end"] - p["start"] < 30:
                continue
            if p.get("artist") and p.get("title") and self._key(p["artist"], p["title"]) in have:
                job.say(f"  Already in your library, not filed again: {p['artist']} - {p['title']}")
                continue
            keep.append(p)
        if not keep:
            job.say(f"  Nothing new in {mix.yt_title}: kept as one recording in Review")
            return
        job.say(f"Splitting {mix.yt_title} into {len(keep)} songs")
        made = self.split_mix(m["video_id"], keep, job)
        # log the renamed parts, so each can be undone on its song's page
        by_start = {round(t.segment[0], 2): t for t in made if t.segment}
        for p, before, reason in changes:
            t = by_start.get(round(p["start"], 2))
            if t:
                after = {"artist": p["artist"], "title": p["title"]}
                self.state.add_ai_fix(t.video_id, before, after, reason or "Named from Review")

    @staticmethod
    def _key(artist: str, title: str) -> tuple[str, str]:
        from .titles import normalize

        return normalize(artist), normalize(title)

    def _have(self) -> set[tuple[str, str]]:
        return {
            self._key(t.artist, t.title)
            for t in self.state.tracks(status="written")
            if t.artist and t.title
        }

    def _file_songs(self, songs: list[Track], job: Job) -> None:
        rows = []
        for t in songs:
            parent = self.state.get(t.video_id.split("~")[0]) if "~" in t.video_id else None
            video = parent.yt_title if parent else t.yt_title
            rows.append((video, t.yt_channel, t.artist, t.title or t.yt_title))
        try:
            answers = self._ai_names(rows)
        except ai.AIError as e:
            job.say(f"  AI unavailable: {e}")
            return
        for t, s in zip(songs, answers, strict=True):
            job.checkpoint()
            if not s:
                if t.title:
                    t.title = mixsplit.close_brackets(t.title)
                    self.state.save(t)
                job.say(f"  Left in Review (no name): {t.yt_title}")
                continue
            before = {"artist": t.artist, "title": t.title, "genre": t.genre}
            try:
                # online: album, year and cover for this same recording (the name stays)
                self._match(t, {}, query=ParsedTitle(s["artist"], s["title"], how="query"))
            except Exception:  # noqa: BLE001 - offline: file it with the name only
                log.debug("Lookup failed for %s", t.video_id, exc_info=True)
            t.artist, t.title = s["artist"], s["title"]
            t.genre = t.genre or s["genre"]
            t.edited = True
            t.match_source = f"{t.match_source or 'video title'} + AI"
            after = {"artist": t.artist, "title": t.title, "genre": t.genre}
            if after != before:
                self.state.add_ai_fix(t.video_id, before, after, s["reason"] or "Filed from Review")
            t.status = "approved"
            self.state.save(t)
            try:
                self.write(t, job)
                job.done += 1
                job.say(f"  Filed {t.artist} - {t.title}")
            except Exception as e:  # noqa: BLE001
                job.say(f"  Could not file {t.yt_title}: {e}")

    def recommend(self, job: Job | None = None, genre: str | None = None) -> Job:
        """Look for new recommendations. Downloads nothing."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("A run is already in progress")
        job = self.job = job or Job()
        job.label, job.running, job.started_at = "Recommendations", True, now()
        try:
            self.recs.find(job, genre)
        except Stopped:
            job.say("Stopped.")
        except Exception as e:  # noqa: BLE001
            log.debug("Recommendations failed", exc_info=True)
            job.say(f"Recommendations stopped: {e}")
        finally:
            job.running = False
            job.finished_at = now()
            self._run_lock.release()
        return job

    def _replace_lost(self, job: Job) -> None:
        """Songs whose video is gone: try another upload of the same recording."""
        try:
            ready = replace.run(self, job)
        except Stopped:
            raise
        except Exception:  # noqa: BLE001 - never spoil the sync for this
            log.debug("Looking for other uploads failed", exc_info=True)
            return
        self.fetch(ready, job)

    def fetch(self, tracks: list[Track], job: Job) -> None:
        """Download and file these songs now, in order. Downloads run a few at a time
        (settings.parallel_downloads) ahead of the song being named and filed; everything
        else (names, tags, files, the database) stays one song at a time."""
        from concurrent.futures import ThreadPoolExecutor

        job.total += len(tracks)
        n = max(1, min(int(self.settings.parallel_downloads or 1), 8))
        pool = ThreadPoolExecutor(n, thread_name_prefix="download") if n > 1 else None
        ahead: dict[str, Future] = {}
        busy: set[str] = set()

        def start(t: Track) -> None:
            src = Path(t.source_path) if t.source_path else None
            if pool is None or t.segment or (src and src.exists()):
                return
            source = replace.source_id(self, t)
            if source in busy:  # the same upload twice: let process() handle the second
                return
            busy.add(source)
            ahead[t.video_id] = pool.submit(self._download, source, job)

        window = 2 * n
        try:
            for t in tracks[:window]:
                start(t)
            for i, track in enumerate(tracks):
                job.checkpoint()
                if i + window < len(tracks):
                    start(tracks[i + window])
                track = self.process(track, job, prefetched=ahead.pop(track.video_id, None))
                if track.status == "approved":  # file it right away, so a stop keeps it
                    self.write(track, job)
                job.done += 1
        finally:
            if pool is not None:
                for f in ahead.values():
                    f.cancel()
                pool.shutdown(wait=True, cancel_futures=True)

    def _download(self, source: str, job: Job):
        return self.backend.download_audio(
            source, self.cache_dir, self.settings.cookies_spec(), progress=job.download_hook
        )

    def _sync_playlist(self, playlist_id: int, job: Job) -> None:
        pl = self.state.get_playlist(playlist_id)
        job.say(f"Listing {pl.title or pl.url}")
        try:
            listing = self.backend.list_playlist(pl.url, self.settings.cookies_spec())
        except yt.DownloadError as e:
            job.say(f"Could not list {pl.url}: {e}")
            return
        accepted = self.state.mark_trial_accepted(e["id"] for e in listing.entries)
        if accepted:
            job.say(f"{accepted} song(s) you moved here from a _recommendations playlist")
        new, removed = self.state.sync_items(playlist_id, listing.entries)
        self.state.mark_run(playlist_id, listing.title)
        job.say(
            f"{listing.title or pl.url}: {len(listing.entries)} videos, {len(new)} new"
            + (f", {len(removed)} removed from the playlist (files kept)" if removed else "")
        )
        self.fetch(self.state.tracks(status=PENDING, playlist_id=playlist_id), job)

    def process(
        self, track: Track, job: Job | None = None, prefetched: Future | None = None
    ) -> Track:
        """Download, match and pre-mark one track. Failures are recorded and retried next run."""
        job = job or Job()
        try:
            hints: dict = {}
            src = Path(track.source_path) if track.source_path else None
            if prefetched is not None or not src or not src.exists():
                job.say(f"Downloading {track.yt_title}")
                source = replace.source_id(self, track)
                dl = (
                    prefetched.result()  # downloaded in the background (raises its error)
                    if prefetched is not None
                    else self._download(source, job)
                )
                track.source_path = str(dl.path)
                track.duration = dl.info.get("duration") or track.duration
                if source == track.video_id:
                    track.yt_channel = dl.info.get("channel") or track.yt_channel
                    hints = dl.hints
                else:  # another upload: the name still comes from the lost video only
                    hints = {k: dl.hints.get(k) for k in ("album", "year", "thumbnail")}
                track.status = "downloaded"
                track.error = None
                self.state.save(track)
                if self._detect_mix(track, dl.info, job):
                    return self.state.save(track)
            if not track.edited:  # a name the user typed is never replaced
                named = None
                if track.origin == "recommendation" and track.artist and track.title:
                    named = ParsedTitle(track.artist, track.title)  # the name you approved
                self._match(track, hints, query=named)
            if not track.cuts and not track.suggestions:
                track.suggestions = self.suggest(track)
            ok = track.edited or (track.confidence or 0) >= self.settings.auto_approve
            if self._ai_check(track, hints, job):
                ok = True
            track.status = "approved" if ok else "review"
            job.say(
                f"  {track.artist or '?'} - {track.title or track.yt_title} "
                f"[{track.match_source or 'no match'}, {int((track.confidence or 0) * 100)}%"
                f"{'' if ok else ', needs review'}"
                f"{', trim suggested' if track.suggestions else ''}]"
            )
        except yt.Cancelled:
            # Stopped mid-download: leave the song as it was, the next run picks it up.
            raise Stopped() from None
        except yt.EnvironmentProblem as e:
            # A setup problem would fail every song: record it once and stop the run.
            track.status = "failed"
            track.error = str(e)
            self.state.save(track)
            raise
        except Exception as e:  # keep going: one bad video must not stop the run
            log.debug("Failed on %s", track.video_id, exc_info=True)
            track.status = "failed"
            track.error = str(e)
            job.say(f"  Failed: {track.yt_title}: {e}")
        return self.state.save(track)

    def artist_names(self) -> dict[str, str]:
        from .titles import normalize

        names: dict[str, str] = {}
        for t in self.state.tracks(status=("written", "approved")):
            if t.artist and t.artist != tidy.VARIOUS:
                names.setdefault(normalize(t.artist), t.artist)
        return names

    def _similar_artists(
        self, track: Track, n: int = 15, names: dict[str, str] | None = None
    ) -> list[str]:
        """Artists already in the library whose names look like this video's (for spellings)."""
        from .titles import similarity

        names = names if names is not None else self.artist_names()
        hay = set(_words(f"{track.yt_title} {track.yt_channel or ''}"))
        scored = []
        for name in names.values():
            words = set(_words(name))
            overlap = len(words & hay) / len(words) if words else 0
            score = max(overlap, similarity(name, track.artist or ""))
            if score >= 0.6:
                scored.append((score, name))
        return [name for _, name in sorted(scored, reverse=True)[:n]]

    def _ai_check(self, track: Track, hints: dict, job: Job) -> bool:
        """Every new song: the AI checks the artist, title and genre against the video title.
        When it is sure, its fix is applied (and logged, so it can be undone on the song's page)
        and the song needs no review. It may only use words of the video title or channel, the
        spelling of an artist already in the library, and the original artist of a cover."""
        from .metadata.recs import GENRES
        from .titles import normalize

        if track.edited or not self.settings.ai_before_review or not self.ai.configured:
            return False
        known = self._similar_artists(track)
        try:
            got = ai.check_songs(self.ai, ai.check_prompt([(1, track)], GENRES, known))
        except ai.AIError as e:
            job.say(f"  (AI check skipped: {e})")
            return False
        s = next((x for x in got if x.get("n") == 1), None)
        if not s:
            return False
        before = {"artist": track.artist, "title": track.title, "genre": track.genre}
        artist = " ".join(str(s.get("artist") or "").split())
        title = " ".join(str(s.get("title") or "").split())
        sure = (
            bool(s.get("sure")) and artist and title and self._allowed(track, artist, title, known)
        )
        if sure and (artist, title) != (track.artist, track.title):
            self._match(track, hints, query=ParsedTitle(artist, title, how="query"))
            track.artist, track.title = artist, title
            track.match_source = f"{track.match_source or 'video title'} + AI"
        genre = s.get("genre")
        if (
            genre in GENRES
            and not track.genre
            and not self.state.artist_genres().get(normalize(track.artist))
        ):
            track.genre = genre
        after = {"artist": track.artist, "title": track.title, "genre": track.genre}
        if after != before:
            reason = " ".join(str(s.get("reason") or "").split())[:300] or None
            self.state.add_ai_fix(track.video_id, before, after, reason)
            job.say(f"  AI check: {track.artist} - {track.title} ({track.genre or 'no genre'})")
        return bool(sure)

    @staticmethod
    def _allowed(track: Track, artist: str, title: str, known: list[str]) -> bool:
        """Every word of the name is in the video title or channel, except an artist spelled as
        one already in the library, and the original artist inside "(... cover)"."""
        from .titles import normalize

        source = set(_words(f"{track.yt_title} {track.yt_channel or ''}"))
        spelled_as_known = normalize(artist) in {normalize(k) for k in known}
        if not spelled_as_known and not set(_words(artist)) <= source:
            return False
        core = re.sub(r"\s*\([^()]*\bcover\)\s*$", "", title, flags=re.I)
        return bool(core) and set(_words(core)) <= source

    # mixes -----------------------------------------------------------------------------

    def _detect_mix(self, track: Track, info: dict, job: Job) -> bool:
        """A long video is proposed as a mix to split. Nothing is cut: it waits in Review."""
        if track.origin != "playlist" or not mixsplit.looks_like_mix(
            track.duration, info.get("chapters"), self.settings.mix_min_minutes
        ):
            return False
        existing = self.state.get_mix(track.video_id)
        if existing and existing["status"] == "dismissed":
            return False  # you chose to keep it as one song
        source, parts, hint = self._propose_mix(track, info)
        if not parts:
            return False  # no way to tell: it stays one long song
        self.state.save_mix(track.video_id, source, parts, hint)
        track.status = "mix"
        job.say(
            f"  {track.yt_title}: looks like a mix, {len(parts)} songs proposed from "
            f"{source}. Check the cut points in Review."
        )
        return True

    def _propose_mix(self, track: Track, info: dict) -> tuple[str, list[dict], str | None]:
        """(source, parts, note) from chapters, description, comments, then silence."""
        src = Path(track.source_path or "")
        duration = track.duration or audio.duration(src)
        source, parts = mixsplit.propose(info, duration)
        notes = []
        if not parts:
            fetch = getattr(self.backend, "fetch_comments", None)
            comments: list[str] = []
            if fetch:
                try:
                    comments = fetch(track.video_id, self.settings.cookies_spec())
                except Exception:  # noqa: BLE001 - comments are a bonus
                    log.debug("Fetching comments failed", exc_info=True)
                source, parts = mixsplit.propose(info, duration, comments)
                if not parts:
                    source, parts, other = self._other_upload(track, duration)
                    if parts:
                        notes.append(
                            "This video has no track list, so the times come from another "
                            f"upload of the same concert: youtube.com/watch?v={other}. "
                            "Check a cut or two."
                        )
                if not parts:
                    notes.append(
                        f"No chapters or timestamps in the description, and {len(comments)} "
                        "comments checked had no track list."
                    )
        if parts:
            from .titles import normalize

            parts = mixsplit.fill_artist(parts, track.yt_title)
            known = self.artist_names()  # "SCORPIONS" -> "Scorpions", as in your library
            for p in parts:
                if p.get("artist"):
                    p["artist"] = known.get(normalize(p["artist"]), p["artist"])
        if not parts:
            silences = audio.detect_silence(src, noise_db=-40, min_len=1.0)
            parts, source = mixsplit.from_silence(silences, duration), "silence"
        if not parts:
            return source, [], None
        hint = self._name_from_web(track, parts)
        return source, parts, " ".join([*notes, hint] if hint else notes) or None

    def _other_upload(self, track: Track, duration: float) -> tuple[str, list[dict], str | None]:
        """No track list on the video itself: look at other uploads of the same video (same
        title, about the same length) for chapters, a description or a comment. When the other
        upload is longer or shorter (an extra intro, say), the two are lined up by their sound
        so the times fit this copy."""
        search = getattr(self.backend, "search", None)
        info_of = getattr(self.backend, "video_info", None)
        comments_of = getattr(self.backend, "fetch_comments", None)
        if not search or not info_of:
            return "", [], None
        cookies = None  # other people's public uploads: no need for your browser's sign-in
        try:
            results = search(track.yt_title, cookies, n=8)
        except Exception:  # noqa: BLE001 - a bonus
            log.info("Mix %s: searching for other uploads failed", track.video_id, exc_info=True)
            return "", [], None
        close = max(5.0, duration * 0.002)
        for r in results:
            other, length = r.get("id"), r.get("duration")
            if not other or other == track.video_id or not length:
                continue
            length = float(length)
            gap = abs(length - duration)
            if gap > max(300.0, duration * 0.1):
                continue
            try:
                info = info_of(other, cookies)
                comments = comments_of(other, cookies) if comments_of else []
            except Exception:  # noqa: BLE001
                continue
            source, parts = mixsplit.propose(info, length, comments)
            if not parts:
                continue
            if gap <= close:
                return f"another upload's {source}", mixsplit.fit(parts, 0.0, duration), other
            lag = self._line_up(track, other, gap)
            log.info(
                "Mix %s: other upload %s, %.0f s apart, lag %s", track.video_id, other, gap, lag
            )
            if lag is not None:
                return f"another upload's {source}", mixsplit.fit(parts, lag, duration), other
        return "", [], None

    def _line_up(self, track: Track, other: str, gap: float) -> float | None:
        """Seconds to add to the other upload's times so they fit this copy, found by
        comparing the loudness of the first minutes of both. None when unsure."""
        grab = getattr(self.backend, "audio_start", None)
        src = Path(track.source_path or "")
        if not grab or not src.exists():
            return None
        rate, span = 5, 600.0
        reach = gap + 30.0
        tmp = self.library / ".trackdigger" / "tmp"
        try:
            theirs_file = grab(other, span + reach, tmp, None)
            ours = audio.envelope(src, span + reach, rate=rate)
            theirs = audio.envelope(theirs_file, span + reach, rate=rate)
        except Exception:  # noqa: BLE001 - a bonus
            log.info("Mix %s: lining up with %s failed", track.video_id, other, exc_info=True)
            return None
        finally:
            for f in tmp.glob(f"{other}-start.*"):
                f.unlink(missing_ok=True)
        lag, score, runner_up = audio.best_lag(ours, theirs, int(reach * rate))
        log.info("Mix %s: line-up score %.2f (next best %.2f)", track.video_id, score, runner_up)
        if score < 0.5 or score - runner_up < 0.15:
            return None
        return lag / rate

    def redetect_mix(self, video_id: str) -> dict:
        """Look for cut points again, asking YouTube for the chapters, description and
        comments afresh (a mix found before comments could be read, for instance)."""
        track = self.state.get(video_id)
        info: dict = {}
        fetch = getattr(self.backend, "video_info", None)
        if fetch:
            info = fetch(video_id, self.settings.cookies_spec())
        source, parts, hint = self._propose_mix(track, info)
        if not parts:
            raise ValueError("Still no cut points found")
        self.state.save_mix(video_id, source, parts, hint)
        return self.state.get_mix(video_id)

    def _name_from_web(self, track: Track, parts: list[dict]) -> str | None:
        """Parts with no names: look for the mix's track list on the web (Tavily + Haiku).
        Names are filled in only when the list has exactly as many songs as there are parts."""
        unnamed = sum(1 for p in parts if not p["artist"] or not p["title"])
        if unnamed < len(parts) / 2 or not (self.web.configured and self.ai.configured):
            return None
        try:
            results = self.web.search(f"{track.yt_title} tracklist", 5)
            songs = (
                self.ai.tracklist(tracklist_prompt(track.yt_title, track.yt_channel, results))
                if results
                else []
            )
        except Exception:  # noqa: BLE001 - a lookup that fails just leaves the names empty
            return None
        if not songs:
            return None
        if len(songs) == len(parts):
            for p, song in zip(parts, songs, strict=True):
                p["artist"] = str(song.get("artist") or "").strip() or p["artist"]
                p["title"] = str(song["title"]).strip()
            return "Names filled in from a track list found on the web: check them."
        listing = "; ".join(f"{s.get('artist') or '?'} - {s['title']}" for s in songs)
        return (
            f"A web track list has {len(songs)} songs but there are {len(parts)} parts: {listing}"
        )

    def split_mix(self, video_id: str, parts: list[dict], job: Job | None = None) -> list[Track]:
        """Cut an approved mix into songs and file them. Each part is looked up like any song."""
        job = job or Job()
        mix = self.state.get(video_id)
        parts = mixsplit.clean_parts(parts, mix.duration)
        if not parts:
            raise ValueError("No parts to split")
        self.state.backup("before-split", min_age=60)
        made = []
        for i, p in enumerate(parts, 1):
            t = Track(
                video_id=f"{video_id}~{i:02d}",
                yt_title=f"{mix.yt_title} (part {i})",
                yt_channel=mix.yt_channel,
                duration=p["end"] - p["start"],
                source_path=mix.source_path,
                origin="mix",
                artist=p["artist"],
                title=p["title"] or None,
                segment=[p["start"], p["end"]],
                status="downloaded",
                genre=p.get("genre"),
            )
            if t.artist and t.title:
                self._match(t, {}, query=ParsedTitle(t.artist, t.title))
                t.status = "approved"
            else:
                t.status = "review"  # a part with no name can't be filed: name it in Review
            t.edited = True  # the name you approved is never replaced
            self.state.delete_track(t.video_id)
            self.state.add_track(t)
            if t.status == "approved":
                t = self.write(t, job)
            made.append(t)
        mix.status = "split"
        self.state.save(mix)
        self.state.set_mix_status(video_id, "done")
        job.say(f"Split {mix.yt_title} into {len(made)} songs")
        return made

    def unsplit_mix(self, video_id: str) -> Track:
        """Undo a split: the parts' files go to the trash folder (.trackdigger/trash), the parts
        are forgotten, and the whole recording is filed as one song."""
        self.state.backup("before-unsplit", min_age=0)
        trash = self.library / ".trackdigger" / "trash" / f"unsplit-{video_id}"
        prefix = f"{video_id}~"
        for t in self.state.tracks():
            if not t.video_id.startswith(prefix):
                continue
            out = Path(t.output_path) if t.output_path else None
            if out and out.exists():
                try:
                    dest = trash / out.relative_to(self.library)
                except ValueError:
                    dest = trash / out.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(out, dest)
                _prune_empty(out.parent, self.library)
            self.state.delete_track(t.video_id)
        track = self.keep_mix_whole(video_id)
        if track.status == "approved":
            track = self.write(track)
        return track

    def keep_mix_whole(self, video_id: str) -> Track:
        """Not a mix after all: treat it as one song."""
        self.state.set_mix_status(video_id, "dismissed")
        track = self.state.get(video_id)
        track.status = "downloaded"
        self.state.save(track)
        return self.process(track)

    def _match(self, track: Track, hints: dict, query: ParsedTitle | None = None) -> None:
        result = match(
            self.http, track.yt_title, track.yt_channel, track.duration, hints, query=query
        )
        track.candidates = [c.to_dict() for c in result.candidates]
        # The name always comes from the video (or from the user), never from a search result.
        track.artist = result.artist
        track.title = result.title
        track.confidence = result.confidence
        self._apply_album(track, result.best)
        if not result.best:
            track.cover_url = hints.get("thumbnail")

    @staticmethod
    def _apply_album(track: Track, c: Candidate | None) -> None:
        """Take album details from a matched release. Never the artist or title."""
        if c is None:
            track.album = track.album_artist = track.release_type = None
            track.year = track.track_no = None
            track.cover_url = None
            track.match_source = None
            return
        album, kind = library.canonical_album(c.album)
        track.album = album
        track.release_type = c.release_type or kind
        track.album_artist = c.album_artist
        track.year = c.year
        track.track_no = c.track_no
        track.cover_url = c.cover_url
        track.match_source = c.source

    @staticmethod
    def _apply_candidate(track: Track, c: Candidate) -> None:
        """The user picked a search result by hand: take all of it."""
        track.artist = c.artist or track.artist
        track.title = c.title or track.title
        Engine._apply_album(track, c)
        track.confidence = 1.0

    def suggest(self, track: Track) -> list[dict]:
        """Trims worth suggesting. They are only shown to the user, never applied."""
        out: list[dict] = []
        src = Path(track.source_path or "")
        if self.settings.suggest_silence and src.exists():
            total = track.duration or audio.duration(src)
            for a, b in audio.edge_silence(audio.detect_silence(src), total):
                if b - a < MIN_SILENCE_SUGGESTION:  # a short gap is normal, not worth asking
                    continue
                where = "start" if a <= 0.25 else "end"
                reason = f"{b - a:.1f} s of silence at the {where}"
                out.append({"start": a, "end": b, "reason": reason})
        if self.settings.suggest_sponsorblock:
            for a, b in self.backend.sponsorblock_segments(replace.source_id(self, track)):
                out.append(
                    {"start": a, "end": b, "reason": "Non-music part reported to SponsorBlock"}
                )
        return sorted(out, key=lambda s: s["start"])

    def apply_suggestions(self, video_id: str) -> Track:
        """Turn the suggestions into cuts and re-write the file if it is already filed."""
        track = self.state.get(video_id)
        cuts = track.cuts + [[s["start"], s["end"]] for s in track.suggestions]
        track.cuts = audio.merge_cuts(cuts, track.duration)
        track.suggestions = []
        self.state.save(track)
        return self.write(track) if track.status == "written" else track

    def dismiss_suggestions(self, video_id: str) -> Track:
        track = self.state.get(video_id)
        track.suggestions = []
        return self.state.save(track)

    # clean-up ----------------------------------------------------------------------------

    def trash_song(self, video_id: str, folder: str) -> None:
        """Remove a song but keep its file in .trackdigger/trash/<folder>, so it can be restored."""
        self.state.backup(f"before-{folder}", min_age=60)
        track = self.state.get(video_id)
        out = Path(track.output_path) if track.output_path else None
        if out and out.exists():
            trash = self.library / ".trackdigger" / "trash" / folder
            try:
                dest = trash / out.relative_to(self.library)
            except ValueError:
                dest = trash / out.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(out, dest)
            _prune_empty(out.parent, self.library)
        self.state.delete_track(video_id)

    def forget(self, video_id: str, delete_file: bool = False) -> None:
        """Remove a song from TrackDigger's history and its cached audio. The library file is
        kept unless delete_file is set."""
        track = self.state.get(video_id)
        shared = any(
            t.video_id != video_id and t.source_path == track.source_path
            for t in self.state.tracks()
        )
        if track.source_path and not shared:  # parts of a mix share the mix's audio
            Path(track.source_path).unlink(missing_ok=True)
        if delete_file and track.output_path:
            out = Path(track.output_path)
            if out.exists() and library.read_video_id(out) == video_id:
                out.unlink()
                _prune_empty(out.parent, self.library)
        self.state.delete_track(video_id)

    def clear_failed(self) -> int:
        """Failed songs still in a playlist are skipped (so syncs stop retrying them); failed
        songs no longer in any playlist are forgotten."""
        n = 0
        for t in self.state.tracks(status="failed"):
            if self.state.in_active_playlist(t.video_id):
                self.skip(t.video_id)
            else:
                self.forget(t.video_id)
            n += 1
        return n

    def remove_playlist(self, playlist_id: int) -> int:
        """Stop syncing a playlist and forget its songs that never made it into the library.
        Songs already in the library are kept."""
        self.state.remove_playlist(playlist_id)
        return self.clean_orphans()

    def clean_orphans(self) -> int:
        n = 0
        for t in self.state.orphans():
            if t.status != "written":
                self.forget(t.video_id)
                n += 1
        return n

    # writing ---------------------------------------------------------------------------

    def _write_approved(self, job: Job) -> None:
        for track in self.state.tracks(status="approved"):
            job.checkpoint()
            self.write(track, job)

    def write(self, track: Track, job: Job | None = None) -> Track:
        """Render the MP3 with cuts, tag it, and file it in the library."""
        job = job or Job()
        try:
            src = Path(track.source_path or "")
            if not src.exists():
                raise FileNotFoundError(
                    "The original file is missing"
                    if track.origin == "import"
                    else "The downloaded audio is missing; it will be re-downloaded"
                )
            title = track.title or track.yt_title
            self._file_small_artist(track, self._artist_counts(extra=track))
            in_folder, track.album, track.year = self._placement(track)
            dest = self._dest(track, in_folder, track.album, track.year)
            dest = library.unique_path(dest, track.video_id)
            copy = track.origin == "import" and src.suffix.lower() == ".mp3" and not track.cuts
            if copy and audio.is_mp3(src):
                dest.parent.mkdir(parents=True, exist_ok=True)
                part = dest.with_name(dest.stem + ".part.mp3")
                shutil.copy2(src, part)  # an MP3 is copied as it is, never re-encoded
                os.replace(part, dest)
            else:
                audio.render_mp3(
                    src,
                    dest,
                    track.cuts,
                    self.settings.mp3_quality,
                    segment=tuple(track.segment) if track.segment else None,
                )
            cover = self._cover(track)
            library.write_tags(
                dest,
                artist=track.artist,
                title=title,
                album=track.album,
                album_artist=track.album_artist,
                year=track.year,
                track_no=track.track_no,
                cover_jpeg=cover,
                video_id=track.video_id,
                genre=self._genre(track),
            )
            if in_folder:
                library.write_folder_cover(dest.parent, cover)
            old = Path(track.output_path) if track.output_path else None
            moved = old and old != dest and old.exists()
            if moved and library.read_video_id(old) == track.video_id:
                old.unlink()
                _prune_empty(old.parent, self.library)
            track.output_path = str(dest)
            track.status = "written"
            track.error = None
            job.say(f"  Wrote {dest.relative_to(self.library)}")
        except FileNotFoundError as e:
            track.source_path = None
            track.status = "failed"
            track.error = str(e)
        except Exception as e:
            log.debug("Could not write %s", track.video_id, exc_info=True)
            track.status = "failed"
            track.error = str(e)
            job.say(f"  Could not write {track.yt_title}: {e}")
        return self.state.save(track)

    def _genre(self, t: Track) -> str | None:
        from .titles import normalize

        return t.genre or self.state.artist_genres().get(normalize(t.artist))

    def _dest(self, t: Track, in_folder: bool, album: str | None, year: int | None) -> Path:
        return library.track_path(
            self.library,
            artist=t.artist,
            title=t.title or t.yt_title,
            album=album,
            year=year,
            track_no=t.track_no,
            album_artist=t.album_artist,
            in_album_folder=in_folder,
            mix=t.release_type == "mix",
        )

    # importing songs you already have ---------------------------------------------------

    def import_preview(self, folder: Path) -> list[importer.Entry]:
        """Read a folder (never changed) and decide where each song would go."""
        owned = [
            (t.artist or "", t.title or t.yt_title, t.duration)
            for t in self.state.tracks(status="written")
        ]
        return importer.plan(importer.scan(folder), owned)

    def import_folder(
        self,
        folder: Path,
        job: Job | None = None,
        keep: set[str] | None = None,
        artists: dict[str, str] | None = None,
    ) -> Job:
        """Copy songs from an existing folder into the library. The folder itself is never
        changed. Songs already imported are skipped, so reruns only handle new files."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("A run is already in progress")
        job = self.job = job or Job()
        job.label, job.running, job.started_at = "Import", True, now()
        try:
            job.say(f"Reading {folder}")
            entries = self.import_preview(folder)
            importer.apply_overrides(entries, keep, artists)
            todo = [e for e in entries if e.kind != "duplicate"]
            skipped = len(entries) - len(todo)
            job.total += len(todo)
            job.say(f"{len(entries)} files, {skipped} skipped as duplicates")
            for e in todo:
                job.checkpoint()
                self._import_one(e, job)
                job.done += 1
            self._write_approved(job)
            if self.regroup(job):
                job.say("Re-organised album folders.")
            c = self.state.counts()
            job.say(f"Done. {c['written']} in library, {c['review']} waiting for review.")
        except Stopped:
            job.say("Stopped.")
        except Exception as e:  # noqa: BLE001
            log.debug("Import failed", exc_info=True)
            job.say(f"Import stopped: {e}")
        finally:
            job.running = False
            job.finished_at = now()
            self._run_lock.release()
        return job

    def _import_one(self, e: importer.Entry, job: Job) -> None:
        vid = importer.content_id(e.path)
        try:
            known = self.state.get(vid)
        except KeyError:
            known = None
        if known is not None:
            if known.status == "failed":  # try again
                known.status, known.error = "approved", None
                self.state.save(known)
            return
        mix = e.kind == "mix"
        track = Track(
            video_id=vid,
            yt_title=e.path.stem,
            duration=e.duration,
            source_path=str(e.path),
            artist=e.artist,
            title=e.title,
            album=e.album,
            album_artist=e.album_artist,
            release_type="mix" if mix else None,
            year=e.year,
            track_no=e.track_no,
            match_source="import",
            confidence=e.confidence,
            origin="import",
            status="review" if e.kind == "review" else "approved",
        )
        if not mix:
            self._import_lookup(track)
        job.say(f"  {track.artist or '?'} - {track.title} [{e.reason}]")
        self.state.add_track(track)

    def _import_lookup(self, track: Track) -> None:
        """Fill in what the file lacks (album, year, cover). A name or album the file already
        has is never replaced, and only the same recording counts."""
        if track.album and track.year:
            return
        try:
            result = match(
                self.http,
                track.yt_title,
                None,
                track.duration,
                query=ParsedTitle(track.artist or "", track.title or ""),
            )
        except Exception:  # noqa: BLE001 - offline: the song is still imported
            log.debug("Lookup failed for %s", track.yt_title, exc_info=True)
            return
        c = result.best
        if c is None:
            return
        if not track.album:
            album, kind = library.canonical_album(c.album)
            track.album, track.release_type = album, c.release_type or kind
            track.album_artist = track.album_artist or c.album_artist
            track.track_no = track.track_no or c.track_no
            track.cover_url = c.cover_url
        if not track.year:
            track.year = c.year
        track.match_source = f"import+{c.source}"

    # album grouping ---------------------------------------------------------------------

    @classmethod
    def _is_single(cls, t: Track) -> bool:
        if library.canonical_album(t.album)[1] == "single":
            return True
        if t.release_type != "single":
            return False
        # A song cut from a longer video can be known as a single elsewhere, but here it belongs
        # to the concert it was cut from.
        return not (t.segment and t.album and not cls._named_like_its_album(t))

    @staticmethod
    def _named_like_its_album(t: Track) -> bool:
        """Either a single (Deezer and iTunes name its album after the song) or the title track
        of a real album: only the album's other songs can tell."""
        from .titles import normalize

        return bool(t.album) and normalize(t.album) == normalize(t.title or t.yt_title)

    def _groups(self, extra: Track | None = None) -> dict[tuple[str, str], list[Track]]:
        """Songs in (or about to enter) the library, grouped by album artist + album."""
        tracks = {t.video_id: t for t in self.state.tracks(status=("written", "approved"))}
        if extra is not None:
            tracks[extra.video_id] = extra
        groups: dict[tuple[str, str], list[Track]] = {}
        for t in tracks.values():
            if t.album and t.release_type != "mix" and not self._is_single(t):
                key = library.album_key(t.album_artist or t.artist, t.album)
                groups.setdefault(key, []).append(t)
        return groups

    def _placement(
        self, track: Track, groups: dict | None = None
    ) -> tuple[bool, str | None, int | None]:
        """(own album folder?, shared album name, shared year) for a track.

        Editions of an album share one name and the earliest year. An album gets a folder once
        min_album_songs of its songs are in the library; until then its songs sit directly in the
        artist's folder.
        """
        if track.release_type == "mix":
            return True, track.album, track.year
        if not track.album or self._is_single(track):
            return False, track.album, track.year
        groups = groups if groups is not None else self._groups(extra=track)
        key = library.album_key(track.album_artist or track.artist, track.album)
        members = sorted(groups.get(key, [track]), key=lambda t: (t.added_at, t.video_id))
        if all(self._named_like_its_album(m) for m in members):
            return False, track.album, track.year  # a single, maybe in several versions
        name = library.canonical_album(members[0].album)[0] or track.album
        year = min((m.year for m in members if m.year), default=track.year)
        return len(members) >= self.settings.min_album_songs, name, year

    def _artist_counts(self, extra: Track | None = None) -> dict[str, int]:
        from .titles import normalize

        tracks = {t.video_id: t for t in self.state.tracks(status=("written", "approved"))}
        if extra is not None:
            tracks[extra.video_id] = extra
        counts: dict[str, int] = {}
        for t in tracks.values():
            if t.release_type == "mix" and not t.pre_mix:
                continue  # songs of a real mix (Citypop Mix...) don't make an artist "big"
            if t.artist:
                key = normalize(t.artist)
                counts[key] = counts.get(key, 0) + 1
        return counts

    @staticmethod
    def _mix_genre(album: str | None) -> str | None:
        """The genre a mix is named after ("Citypop Mix" -> "City Pop"), if it is."""
        from .metadata.recs import GENRES, broad_genre

        if not album or not album.endswith(" Mix"):
            return None
        name = album.removesuffix(" Mix")
        return name if name in GENRES else broad_genre(name)

    def _mix_names(self) -> dict[str, str]:
        """genre -> the name of the genre mix already in the library ("Citypop Mix"), so new
        songs join it instead of starting a second folder. A mix named after something else
        ("Spanish & Catalan Mix") never becomes a genre's mix, whatever songs it holds."""
        seen: dict[str, dict[str, int]] = {}
        for t in self.state.tracks(status="written"):
            if t.release_type == "mix" and t.album_artist == tidy.VARIOUS and t.album:
                g = self._genre(t)
                if g and self._mix_genre(t.album) == g:
                    seen.setdefault(g, {}).setdefault(t.album, 0)
                    seen[g][t.album] += 1
        return {g: max(names, key=names.get) for g, names in seen.items()}

    def _file_small_artist(
        self, t: Track, counts: dict[str, int], mix_names: dict[str, str] | None = None
    ) -> bool:
        """An artist with only a few songs goes into its genre's mix; once it has more, its
        songs get their own album details back. True when the track's filing changed."""
        from .titles import normalize

        limit = self.settings.small_artist_songs
        if t.release_type == "mix" and not t.pre_mix:
            return False  # a real mix, or one you filed by hand: never moved
        genre = self._genre(t) or "Other"  # every song has a genre: an unknown one is "Other"
        small = (
            limit > 0
            and t.artist
            and t.artist != tidy.VARIOUS
            and counts.get(normalize(t.artist), 0) <= limit
            and genre
        )
        if small:
            names = mix_names if mix_names is not None else self._mix_names()
            mix = names.get(genre) or f"{genre} Mix"
            if t.pre_mix and (t.album == mix or not self._mix_genre(t.album)):
                return False  # there already, or in a mix of your own ("Spanish & Catalan Mix")
            if not t.pre_mix:
                t.pre_mix = {
                    "album": t.album,
                    "album_artist": t.album_artist,
                    "release_type": t.release_type,
                    "track_no": t.track_no,
                }
            t.album, t.album_artist, t.release_type, t.track_no = mix, tidy.VARIOUS, "mix", None
            return True
        if t.pre_mix:
            old, t.pre_mix = t.pre_mix, None
            if t.album and t.album_artist != tidy.VARIOUS:
                t.release_type = None  # you gave it a real album meanwhile: keep that
                return True
            t.album, t.album_artist = old.get("album"), old.get("album_artist")
            t.release_type, t.track_no = old.get("release_type"), old.get("track_no")
            return True
        return False

    def _settle(self) -> set[str]:
        """The rules that always hold: every kind of "no artist" is the one "Unknown Artist" (a
        song never has "Various Artists" as its own artist: that is for albums), and every
        song has a genre: its own, its artist's, its mix's, else "Other". Returns the ids that
        changed (their tags are re-written)."""
        from collections import Counter

        from .titles import normalize

        artist_genres = self.state.artist_genres()
        tracks = self.state.tracks(status="written")
        by_album: dict[str, Counter] = {}
        for t in tracks:
            g = t.genre or artist_genres.get(normalize(t.artist))
            if t.album and g and g != "Other":
                by_album.setdefault(t.album, Counter())[g] += 1
        changed: set[str] = set()
        for t in tracks:
            before = (t.artist, t.album_artist, t.genre)
            if t.artist is not None and (
                library.is_unknown_artist(t.artist) or t.artist == tidy.VARIOUS
            ):
                t.artist = library.UNKNOWN_ARTIST
            if t.album_artist is not None and library.is_unknown_artist(t.album_artist):
                t.album_artist = library.UNKNOWN_ARTIST
            if not self._genre(t):
                seen = by_album.get(t.album or "")
                t.genre = seen.most_common(1)[0][0] if seen else "Other"
            if (t.artist, t.album_artist, t.genre) != before:
                self.state.save(t)
                changed.add(t.video_id)
        return changed

    def regroup(self, job: Job | None = None, only: set[str] | None = None) -> int:
        """Move filed songs to where the grouping rules now put them (e.g. a second song from an
        album arrived, so both move from the artist's folder into the album's folder). Re-tags
        only what changed and never re-encodes audio."""
        job = job or Job()
        self.state.backup("before-regroup", min_age=60)
        settled = self._settle()
        groups = self._groups()
        counts = self._artist_counts()
        mix_names = self._mix_names()
        moved = 0
        for t in self.state.tracks(status="written"):
            if only is not None and t.video_id not in only and t.video_id not in settled:
                continue
            old = Path(t.output_path) if t.output_path else None
            if not old or not old.exists():
                continue
            refiled = self._file_small_artist(t, counts, mix_names) or t.video_id in settled
            in_folder, album, year = self._placement(t, groups)
            dest = self._dest(t, in_folder, album, year)
            same = dest == old and album == t.album and year == t.year and not refiled
            if only is None and same:
                continue  # with `only`, the tags are always re-written (a name just changed)
            cover = library.read_cover(old)
            if dest != old:
                dest = library.unique_path(dest, t.video_id)
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(old, dest)
            t.album, t.year = album, year
            library.write_tags(
                dest,
                artist=t.artist,
                title=t.title or t.yt_title,
                album=t.album,
                album_artist=t.album_artist,
                year=t.year,
                track_no=t.track_no,
                cover_jpeg=cover,
                video_id=t.video_id,
                genre=self._genre(t),
            )
            if in_folder:
                library.write_folder_cover(dest.parent, cover)
            if dest != old:
                _prune_empty(old.parent, self.library)
                job.say(
                    f"  Moved {old.relative_to(self.library)} -> {dest.relative_to(self.library)}"
                )
                moved += 1
            t.output_path = str(dest)
            self.state.save(t)
        return moved

    def _cover(self, track: Track) -> bytes | None:
        if track.origin == "import" and track.source_path:
            own = importer.embedded_cover(Path(track.source_path))
            if own:
                try:
                    return audio.to_jpeg(own)
                except RuntimeError:
                    pass
        urls = [track.cover_url] if track.cover_url else []
        for c in track.candidates:  # fall back to another source's art for the same album
            same_album = (
                track.album
                and c.get("album")
                and (
                    library.safe_name(c["album"]).lower() == library.safe_name(track.album).lower()
                )
            )
            if c.get("cover_url") and same_album and c["cover_url"] not in urls:
                urls.append(c["cover_url"])
        for url in urls:
            data = self.http.get_bytes(url)
            if data:
                try:
                    return audio.to_jpeg(data)
                except RuntimeError:
                    continue
        return None

    # review ----------------------------------------------------------------------------

    def update(
        self,
        video_id: str,
        *,
        fields: dict | None = None,
        cuts: list[list[float]] | None = None,
        candidate: int | None = None,
    ) -> Track:
        track = self.state.get(video_id)
        album = track.album
        if candidate is not None:
            self._apply_candidate(track, Candidate.from_dict(track.candidates[candidate]))
        for key, value in (fields or {}).items():
            if key in {"artist", "title", "album", "album_artist", "cover_url"}:
                setattr(track, key, (value or "").strip() or None)
                name = getattr(track, key)
                nobody = key in {"artist", "album_artist"} and library.is_unknown_artist(name)
                if nobody and (name is not None or key == "artist"):
                    setattr(track, key, library.UNKNOWN_ARTIST)
            elif key == "genre":
                from .metadata.recs import GENRES

                track.genre = value if value in GENRES else None
            elif key in {"year", "track_no"}:
                setattr(track, key, int(value) if str(value or "").strip().isdigit() else None)
        if candidate is None and track.album != album and track.release_type == "single":
            track.release_type = None  # the lookup's "single" was about the album it had then
        if cuts is not None:
            track.cuts = audio.merge_cuts(cuts, track.duration)
        if fields or candidate is not None:
            track.match_source = track.match_source or "manual"
            track.edited = True
        return self.state.save(track)

    def approve(self, video_id: str) -> Track:
        track = self.state.get(video_id)
        track.status = "approved"
        return self.write(track)

    def send_to_review(self, video_id: str) -> Track:
        """Put a filed song back in the Review list. Its file stays where it is until you
        approve it again, which re-writes it."""
        track = self.state.get(video_id)
        track.status = "review"
        return self.state.save(track)

    def unskip(self, video_id: str) -> Track:
        track = self.state.get(video_id)
        track.status = "new" if not track.source_path else "review"
        return self.state.save(track)

    def skip(self, video_id: str) -> Track:
        track = self.state.get(video_id)
        track.status = "skipped"
        return self.state.save(track)

    def rematch(self, video_id: str, artist: str | None, title: str) -> Track:
        """Search again with a corrected artist and title."""
        track = self.state.get(video_id)
        query = ParsedTitle((artist or "").strip() or None, title.strip())
        self._match(track, {}, query=query)
        track.edited = True
        return self.state.save(track)


def _words(text: str) -> list[str]:
    """Lowercase words without accents or punctuation; brackets are kept (unlike normalize)."""
    import unicodedata

    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.findall(r"\w+", text)


def _prune_empty(folder: Path, stop: Path) -> None:
    """Remove folders left empty (or holding only cover.jpg) after a song moved."""
    while folder != stop and folder.is_dir():
        rest = [p for p in folder.iterdir() if p.name != "cover.jpg"]
        if rest:
            return
        (folder / "cover.jpg").unlink(missing_ok=True)
        folder.rmdir()
        folder = folder.parent
