"""Thin wrappers around yt-dlp, which is installed as a separate dependency.

TrackDigger has no download or decryption logic of its own: everything that talks to a video
site goes through yt-dlp's public API.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
import yt_dlp

SPONSORBLOCK_API = "https://sponsor.ajay.app/api/skipSegments"


class DownloadError(RuntimeError):
    pass


class EnvironmentProblem(DownloadError):
    """A problem with the local setup (not with one video): stop the run instead of failing
    every song in turn."""


class Cancelled(DownloadError):
    pass


class _QuietLogger:
    """yt-dlp prints errors itself; we report them our own way instead."""

    def debug(self, msg: str) -> None:
        pass

    info = warning = error = debug


def cookies_option(spec: str | None) -> dict:
    """Turn "chrome" or "chrome:Profile 1" into yt-dlp's cookiesfrombrowser option."""
    if not spec:
        return {}
    browser, _, profile = spec.partition(":")
    return {"cookiesfrombrowser": (browser.strip().lower(), profile.strip() or None, None, None)}


def _base_opts(cookies: str | None) -> dict:
    return {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _QuietLogger(),
        "no_color": True,
        **cookies_option(cookies),
    }


@dataclass
class PlaylistListing:
    title: str | None
    entries: list[dict]


def list_playlist(url: str, cookies: str | None = None) -> PlaylistListing:
    """List a playlist's videos without downloading anything (a "flat" listing)."""
    opts = {**_base_opts(cookies), "extract_flat": "in_playlist", "skip_download": True}
    # With browser cookies, YouTube now and then answers "the playlist does not exist" for a
    # private playlist that is fine a moment later: try again before giving up.
    tries = 3 if cookies else 1
    for attempt in range(tries):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            break
        except yt_dlp.utils.DownloadError as e:  # private playlist without cookies, bad URL...
            flaky = "does not exist" in str(e) or "private" in str(e).lower()
            if attempt + 1 < tries and flaky:
                time.sleep(4 * (attempt + 1))
                continue
            raise DownloadError(_friendly(str(e))) from e
    entries = []
    for e in info.get("entries") or []:
        if not e or not e.get("id"):
            continue
        title = e.get("title") or ""
        if title in ("[Private video]", "[Deleted video]"):
            continue
        entries.append(
            {
                "id": e["id"],
                "title": title,
                "channel": e.get("channel") or e.get("uploader"),
                "duration": e.get("duration"),
            }
        )
    if info.get("_type") != "playlist":  # a single video URL works too
        entries = [
            {
                "id": info["id"],
                "title": info.get("title"),
                "channel": info.get("channel"),
                "duration": info.get("duration"),
            }
        ]
    return PlaylistListing(title=info.get("title"), entries=entries)


ACCOUNT_FEEDS = ("https://www.youtube.com/feed/playlists", "https://www.youtube.com/feed/library")
_NOT_PLAYLISTS = {"LL", "WL", "LM", "HL"}  # liked videos, watch later, liked music, history


def list_account_playlists(cookies: str | None = None) -> list[dict]:
    """Your own playlists (needs the browser login), as {id, title, url, count}."""
    if not cookies:
        raise DownloadError("Choose the browser you are signed into YouTube with (Settings).")
    opts = {**_base_opts(cookies), "extract_flat": "in_playlist", "skip_download": True}
    last: Exception | None = None
    for feed in ACCOUNT_FEEDS:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(feed, download=False)
        except yt_dlp.utils.DownloadError as e:
            last = e
            continue
        out, seen = [], set()
        for e in info.get("entries") or []:
            pid = (e or {}).get("id") or ""
            if not pid or pid in seen or pid in _NOT_PLAYLISTS or len(pid) < 12:
                continue  # videos have 11-character ids; playlist ids are longer
            seen.add(pid)
            out.append(
                {
                    "id": pid,
                    "title": e.get("title") or pid,
                    "url": f"https://www.youtube.com/playlist?list={pid}",
                    "count": e.get("playlist_count") or e.get("n_entries"),
                }
            )
        if out:
            return out
    raise DownloadError(_friendly(str(last)) if last else "No playlists found in your account.")


@dataclass
class Download:
    path: Path
    info: dict

    @property
    def hints(self) -> dict:
        """Metadata YouTube itself provides (mostly for official "Topic" uploads)."""
        i = self.info
        artists = i.get("artists") or ([i["artist"]] if i.get("artist") else [])
        return {
            "artist": ", ".join(artists) if artists else None,
            "title": i.get("track"),
            "album": i.get("album"),
            "year": i.get("release_year"),
            "thumbnail": i.get("thumbnail"),
        }


def download_audio(
    video_id: str,
    dest_dir: Path,
    cookies: str | None = None,
    progress: Callable[[dict], None] | None = None,
) -> Download:
    """Download the best audio stream as-is into dest_dir/<id>.<ext>. MP3 encoding happens later,
    once cuts are known, so the original can be re-rendered without downloading again."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        **_base_opts(cookies),
        "format": "bestaudio/best",
        "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
        "overwrites": False,
        "continuedl": True,
    }
    if progress:
        # The hook may block (pause) or raise DownloadCancelled (stop).
        opts["progress_hooks"] = [progress]
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = Path(ydl.prepare_filename(info))
    except yt_dlp.utils.DownloadCancelled as e:
        raise Cancelled("Stopped") from e
    except yt_dlp.utils.DownloadError as e:
        message = _friendly(str(e))
        if "Requested format is not available" in message:
            raise EnvironmentProblem(SOLVER_HINT) from e
        raise DownloadError(message) from e
    if not path.exists():
        raise DownloadError(f"yt-dlp reported success but {path.name} is missing")
    keep = (
        "id",
        "title",
        "channel",
        "uploader",
        "duration",
        "description",
        "thumbnail",
        "artist",
        "artists",
        "track",
        "album",
        "release_year",
        "chapters",
    )
    return Download(path=path, info={k: info.get(k) for k in keep})


def video_info(video_id: str, cookies: str | None = None) -> dict:
    """A video's chapters and description, without downloading it."""
    opts = {**_base_opts(cookies), "skip_download": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    except yt_dlp.utils.DownloadError as e:
        raise DownloadError(_friendly(str(e))) from e
    return {k: info.get(k) for k in ("chapters", "description", "duration")}


def fetch_comments(video_id: str, cookies: str | None = None, limit: int = 400) -> list[str]:
    """The top comments of a video and a few replies to each (people often post the track
    list there, sometimes as a reply, and not always among the first few dozen)."""
    opts = {
        **_base_opts(cookies),
        "skip_download": True,
        "getcomments": True,
        # max-comments, max-parents, max-replies, max-replies-per-thread
        "extractor_args": {
            "youtube": {"max_comments": [str(limit), "all", "100", "5"], "comment_sort": ["top"]}
        },
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    except yt_dlp.utils.DownloadError:
        return []
    return [str(c.get("text") or "") for c in info.get("comments") or []]


def search_first(query: str, cookies: str | None = None) -> dict | None:
    """Find the first YouTube result for a query (no API quota used)."""
    opts = {**_base_opts(cookies), "extract_flat": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch1:{query}", download=False)
    entries = info.get("entries") or []
    return entries[0] if entries else None


def search(query: str, cookies: str | None = None, n: int = 5) -> list[dict]:
    """The first n YouTube results for a query (no API quota used)."""
    opts = {**_base_opts(cookies), "extract_flat": True, "skip_download": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{n}:{query}", download=False)
    except yt_dlp.utils.DownloadError as e:
        raise DownloadError(_friendly(str(e))) from e
    return [e for e in (info.get("entries") or []) if e and e.get("id")]


def sponsorblock_segments(
    video_id: str,
    categories: tuple[str, ...] = ("music_offtopic",),
    client: httpx.Client | None = None,
) -> list[list[float]]:
    """Crowd-sourced non-music segments (intros, applause, talking) for a video, if any."""
    import json

    client = client or httpx.Client(timeout=10)
    try:
        r = client.get(
            SPONSORBLOCK_API,
            params={"videoID": video_id, "categories": json.dumps(list(categories))},
        )
    except httpx.HTTPError:
        return []
    if r.status_code != 200:  # 404 means "no segments"
        return []
    return [list(map(float, s["segment"])) for s in r.json() if s.get("segment")]


SOLVER_HINT = (
    "YouTube offered no audio formats. This almost always means yt-dlp can't solve YouTube's "
    "player challenge: it needs Deno (brew install deno / winget install DenoLand.Deno) and the "
    "yt-dlp-ejs package. Run `trackdigger doctor` to check, and reinstall TrackDigger with "
    "`uv tool install --reinstall git+https://github.com/AlexRAtrio/trackdigger` if yt-dlp-ejs "
    "is missing. If both are present, update yt-dlp: `uv tool upgrade trackdigger`."
)


_ANSI = re.compile(r"\x1b\[[0-9;]*m|\[[0-9;]*m(?=\S)")


def _friendly(message: str) -> str:
    m = _ANSI.sub("", message).strip().removeprefix("ERROR:").strip()
    if "Sign in to confirm" in m or "not a bot" in m:
        return (
            "YouTube asked to confirm you're not a bot. Open YouTube in the browser you use for "
            "cookies, sign in again, then retry. " + m
        )
    if "Private video" in m or "playlist does not exist" in m or "This playlist is private" in m:
        return (
            "This playlist or video is private. Set a browser for cookies in Settings, signed in "
            "to the account that owns it. " + m
        )
    return m


def audio_start(video_id: str, seconds: float, dest_dir: Path, cookies: str | None = None) -> Path:
    """Only the first `seconds` of a video's sound, at low quality (to line up two uploads)."""
    from yt_dlp.utils import download_range_func

    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        **_base_opts(cookies),
        "format": "worstaudio/bestaudio/worst",
        "outtmpl": str(dest_dir / "%(id)s-start.%(ext)s"),
        "download_ranges": download_range_func(None, [(0, seconds)]),
        "overwrites": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
            path = Path(ydl.prepare_filename(info))
    except yt_dlp.utils.DownloadError as e:
        raise DownloadError(_friendly(str(e))) from e
    if not path.exists():
        found = sorted(dest_dir.glob(f"{video_id}-start.*"))
        if not found:
            raise DownloadError("The start of the other upload could not be downloaded")
        path = found[0]
    return path
