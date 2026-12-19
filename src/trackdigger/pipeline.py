"""The playlist-to-library pipeline.

    list playlist -> record new videos -> download -> match metadata -> pre-mark cuts
        -> auto-approve confident matches (others wait for review) -> render MP3 + tags + covers

Each step records its result in the state DB, so a run can stop at any point and the next run
continues where it left off, touching only new or unfinished songs.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

from . import audio, library
from . import youtube as yt
from .config import Settings
from .db import State, Track, now
from .metadata import Http, match
from .metadata.sources import Candidate
from .titles import ParsedTitle

log = logging.getLogger("trackdigger")

PENDING = ("new", "failed", "downloaded")


@dataclass
class Job:
    """Progress of a run, polled by the web UI."""

    label: str = ""
    running: bool = False
    done: int = 0
    total: int = 0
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
        self.state = state or State.for_library(self.library)
        self.http = http or Http(cache_dir=self.library / ".trackdigger" / "http-cache")
        self.backend = backend
        self.cache_dir = self.library / ".trackdigger" / "audio"
        self.job = Job()
        self._run_lock = threading.Lock()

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
                self._write_approved(job)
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

    def _sync_playlist(self, playlist_id: int, job: Job) -> None:
        pl = self.state.get_playlist(playlist_id)
        job.say(f"Listing {pl.title or pl.url}")
        try:
            listing = self.backend.list_playlist(pl.url, self.settings.cookies_spec())
        except yt.DownloadError as e:
            job.say(f"Could not list {pl.url}: {e}")
            return
        new, removed = self.state.sync_items(playlist_id, listing.entries)
        self.state.mark_run(playlist_id, listing.title)
        job.say(
            f"{listing.title or pl.url}: {len(listing.entries)} videos, {len(new)} new"
            + (f", {len(removed)} removed from the playlist (files kept)" if removed else "")
        )
        todo = self.state.tracks(status=PENDING, playlist_id=playlist_id)
        job.total += len(todo)
        for track in todo:
            job.checkpoint()
            track = self.process(track, job)
            if track.status == "approved":  # file it right away, so a stop keeps it
                self.write(track, job)
            job.done += 1

    def process(self, track: Track, job: Job | None = None) -> Track:
        """Download, match and pre-mark one track. Failures are recorded and retried next run."""
        job = job or Job()
        try:
            hints: dict = {}
            src = Path(track.source_path) if track.source_path else None
            if not src or not src.exists():
                job.say(f"Downloading {track.yt_title}")
                dl = self.backend.download_audio(
                    track.video_id,
                    self.cache_dir,
                    self.settings.cookies_spec(),
                    progress=job.download_hook,
                )
                track.source_path = str(dl.path)
                track.duration = dl.info.get("duration") or track.duration
                track.yt_channel = dl.info.get("channel") or track.yt_channel
                hints = dl.hints
                track.status = "downloaded"
                track.error = None
                self.state.save(track)
            self._match(track, hints)
            if not track.cuts:
                track.cuts = self.premark(track)
            ok = track.confidence is not None and track.confidence >= self.settings.auto_approve
            track.status = "approved" if ok else "review"
            job.say(
                f"  {track.artist or '?'} - {track.title or track.yt_title} "
                f"[{track.match_source or 'no match'}, {int((track.confidence or 0) * 100)}%"
                f"{'' if ok else ', needs review'}]"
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

    def _match(self, track: Track, hints: dict, query: ParsedTitle | None = None) -> None:
        result = match(
            self.http, track.yt_title, track.yt_channel, track.duration, hints, query=query
        )
        track.candidates = [c.to_dict() for c in result.candidates]
        best = result.best
        if best:
            self._apply_candidate(track, best)
        else:
            track.artist = result.parsed.artist
            track.title = result.parsed.title
            track.match_source = None
            track.confidence = 0.0
            track.cover_url = hints.get("thumbnail")

    @staticmethod
    def _apply_candidate(track: Track, c: Candidate) -> None:
        track.artist = c.artist or track.artist
        track.title = c.title or track.title
        track.album = c.album
        track.album_artist = c.album_artist
        track.year = c.year
        track.track_no = c.track_no
        track.cover_url = c.cover_url
        track.match_source = c.source
        track.confidence = c.score

    def premark(self, track: Track) -> list[list[float]]:
        """Suggested cuts: silence at the edges and SponsorBlock's non-music segments."""
        cuts: list[list[float]] = []
        src = Path(track.source_path or "")
        if self.settings.premark_silence and src.exists():
            total = track.duration or audio.duration(src)
            cuts += audio.edge_silence(audio.detect_silence(src), total)
        if self.settings.premark_sponsorblock:
            cuts += self.backend.sponsorblock_segments(track.video_id)
        return audio.merge_cuts(cuts, track.duration)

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
                raise FileNotFoundError("The downloaded audio is missing; it will be re-downloaded")
            title = track.title or track.yt_title
            dest = library.track_path(
                self.library,
                artist=track.artist,
                title=title,
                album=track.album,
                year=track.year,
                track_no=track.track_no,
                album_artist=track.album_artist,
            )
            dest = library.unique_path(dest, track.video_id)
            audio.render_mp3(src, dest, track.cuts, self.settings.mp3_quality)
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
            )
            if track.album:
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

    def _cover(self, track: Track) -> bytes | None:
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
        if candidate is not None:
            self._apply_candidate(track, Candidate.from_dict(track.candidates[candidate]))
        for key, value in (fields or {}).items():
            if key in {"artist", "title", "album", "album_artist", "cover_url"}:
                setattr(track, key, (value or "").strip() or None)
            elif key in {"year", "track_no"}:
                setattr(track, key, int(value) if str(value or "").strip().isdigit() else None)
        if cuts is not None:
            track.cuts = audio.merge_cuts(cuts, track.duration)
        if fields or candidate is not None:
            track.match_source = track.match_source or "manual"
        return self.state.save(track)

    def approve(self, video_id: str) -> Track:
        track = self.state.get(video_id)
        track.status = "approved"
        return self.write(track)

    def skip(self, video_id: str) -> Track:
        track = self.state.get(video_id)
        track.status = "skipped"
        return self.state.save(track)

    def rematch(self, video_id: str, artist: str | None, title: str) -> Track:
        """Search again with a corrected artist and title."""
        track = self.state.get(video_id)
        query = ParsedTitle((artist or "").strip() or None, title.strip())
        self._match(track, {}, query=query)
        return self.state.save(track)


def _prune_empty(folder: Path, stop: Path) -> None:
    """Remove folders left empty (or holding only cover.jpg) after a song moved."""
    while folder != stop and folder.is_dir():
        rest = [p for p in folder.iterdir() if p.name != "cover.jpg"]
        if rest:
            return
        (folder / "cover.jpg").unlink(missing_ok=True)
        folder.rmdir()
        folder = folder.parent
