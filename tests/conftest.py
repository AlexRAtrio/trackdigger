"""Shared fixtures: generated audio (no real music), a fake yt-dlp backend, fake APIs."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from trackdigger.config import Settings
from trackdigger.metadata.http import Http
from trackdigger.pipeline import Engine
from trackdigger.youtube import Download, PlaylistListing


def _make_cover() -> bytes:
    """A small solid-colour JPEG made by ffmpeg, used as a fake album cover."""
    return subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0xec4899:s=64x64",
            "-frames:v",
            "1",
            "-f",
            "image2",
            "-vcodec",
            "mjpeg",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    ).stdout


COVER = _make_cover()


def make_tone(
    path: Path, seconds: float = 6.0, lead_silence: float = 0.0, tail_silence: float = 0.0
) -> Path:
    """A sine tone with optional silence around it, as an .m4a like yt-dlp would download."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flt = f"adelay={int(lead_silence * 1000)}:all=1,apad=pad_dur={tail_silence}"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={seconds}",
            "-af",
            flt,
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )
    return path


class FakeBackend:
    """Stands in for trackdigger.youtube: no network, generated audio."""

    DownloadError = RuntimeError

    def __init__(self, playlists: dict[str, list[dict]], lead_silence: float = 3.5):
        self.playlists = playlists
        self.lead_silence = lead_silence
        self.downloads: list[str] = []
        self.sponsor: dict[str, list[list[float]]] = {}
        self.search_results: dict[str, list[dict]] = {}
        self.searches: list[str] = []

    def list_playlist(self, url, cookies=None):
        return PlaylistListing(title=f"Playlist {url[-1]}", entries=list(self.playlists[url]))

    def download_audio(self, video_id, dest_dir, cookies=None, progress=None):
        if progress:
            import yt_dlp

            from trackdigger.youtube import Cancelled

            try:
                progress({"status": "downloading", "downloaded_bytes": 0})
            except yt_dlp.utils.DownloadCancelled as e:
                raise Cancelled("Stopped") from e
        self.downloads.append(video_id)
        path = make_tone(Path(dest_dir) / f"{video_id}.m4a", 6.0, lead_silence=self.lead_silence)
        entry = next(
            (e for es in self.playlists.values() for e in es if e["id"] == video_id),
            {"title": video_id},
        )
        return Download(path=path, info={"title": entry["title"], "duration": 7.5})

    def search(self, query, cookies=None, n=5):
        self.searches.append(query)
        return self.search_results.get(query, [])

    def sponsorblock_segments(self, video_id, *a, **k):
        return self.sponsor.get(video_id, [])


def fake_api(request: httpx.Request) -> httpx.Response:
    """Answer MusicBrainz, Deezer, iTunes and cover requests from canned data."""
    url = str(request.url)
    host = request.url.host
    if host == "musicbrainz.org":
        q = request.url.params.get("query", "")
        if "Plastic Love" in q:
            return httpx.Response(200, json=MB_PLASTIC_LOVE)
        return httpx.Response(200, json={"recordings": []})
    if host == "api.deezer.com":
        if "/track/" in url:
            return httpx.Response(
                200,
                json={
                    "track_position": 3,
                    "release_date": "2001-05-02",
                    "album": {"artist": {"name": "Some Band"}},
                },
            )
        q = request.url.params.get("q", "")
        if "Obscure Song" in q:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": 42,
                            "title": "Obscure Song",
                            "duration": 7,
                            "artist": {"name": "Some Band"},
                            "album": {
                                "title": "Deep Cuts",
                                "cover_xl": "https://covers.test/deep.jpg",
                            },
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"data": []})
    if host == "itunes.apple.com":
        return httpx.Response(200, json={"results": []})
    if host in ("coverartarchive.org", "covers.test"):
        return httpx.Response(200, content=COVER, headers={"content-type": "image/jpeg"})
    return httpx.Response(404)


MB_PLASTIC_LOVE = {
    "recordings": [
        {
            "id": "rec-1",
            "title": "Plastic Love",
            "length": 7400,
            "artist-credit": [{"name": "Mariya Takeuchi", "joinphrase": ""}],
            "first-release-date": "1984-04-25",
            "releases": [
                {
                    "id": "rel-comp",
                    "title": "Best Hits",
                    "status": "Official",
                    "date": "1994-01-01",
                    "release-group": {
                        "id": "rg-comp",
                        "primary-type": "Album",
                        "secondary-types": ["Compilation"],
                    },
                    "media": [{"track": [{"number": "9"}]}],
                },
                {
                    "id": "rel-1",
                    "title": "Variety",
                    "status": "Official",
                    "date": "1984-04-25",
                    "artist-credit": [{"name": "Mariya Takeuchi"}],
                    "release-group": {"id": "rg-1", "primary-type": "Album"},
                    "media": [{"track": [{"number": "1"}]}],
                },
            ],
        }
    ]
}


@pytest.fixture
def http(tmp_path) -> Http:
    client = httpx.Client(transport=httpx.MockTransport(fake_api), follow_redirects=True)
    return Http(cache_dir=tmp_path / "http-cache", client=client)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        library_dir=str(tmp_path / "Music"),
        suggest_sponsorblock=True,
        show_recommendations=True,
        small_artist_songs=0,  # tests of the folder layout; the small-artist tests turn it on
    )


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend(
        {
            "https://yt.test/list=A": [
                {
                    "id": "vid00000001",
                    "title": "Mariya Takeuchi - Plastic Love (Official Audio)",
                    "duration": 7.5,
                },
                {"id": "vid00000002", "title": "Some Band – Obscure Song [HD]", "duration": 7.5},
            ]
        }
    )


@pytest.fixture
def engine(settings, http, backend) -> Engine:
    # No real rate limiting in tests.
    from trackdigger.metadata import http as http_mod

    http_mod.RATE_LIMITS.clear()
    return Engine(settings, http=http, backend=backend)


def dump(obj) -> str:
    return json.dumps(obj, indent=2, default=str)


__all__ = ["COVER", "FakeBackend", "SimpleNamespace", "make_tone"]
