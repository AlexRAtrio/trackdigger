"""HTTP helper for metadata services: one polite User-Agent, a per-host rate limit, and a
disk cache so reruns and retries don't hit the services again."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .. import __version__

USER_AGENT = f"TrackDigger/{__version__} ( https://github.com/AlexRAtrio/trackdigger )"

# Minimum seconds between requests to the same host.
RATE_LIMITS = {
    "musicbrainz.org": 1.1,  # MusicBrainz allows ~1 request/second per client
    "itunes.apple.com": 3.0,  # roughly 20 requests/minute
    "api.deezer.com": 0.2,
    "ws.audioscrobbler.com": 0.25,  # Last.fm asks for no more than ~5 requests/second
}


class Http:
    def __init__(
        self,
        cache_dir: Path | None = None,
        client: httpx.Client | None = None,
        cache_ttl: float = 30 * 24 * 3600,
    ):
        self.client = client or httpx.Client(
            timeout=20, follow_redirects=True, headers={"User-Agent": USER_AGENT}
        )
        self.cache_dir = cache_dir
        self.cache_ttl = cache_ttl
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _wait(self, host: str) -> None:
        gap = RATE_LIMITS.get(host, 0)
        if not gap:
            return
        with self._lock:
            elapsed = time.monotonic() - self._last.get(host, 0)
            if elapsed < gap:
                time.sleep(gap - elapsed)
            self._last[host] = time.monotonic()

    def _cache_file(self, url: str, params: dict | None) -> Path | None:
        if not self.cache_dir:
            return None
        key = hashlib.sha1(json.dumps([url, params], sort_keys=True).encode()).hexdigest()
        return self.cache_dir / key[:2] / f"{key}.json"

    def get_json(self, url: str, params: dict | None = None) -> dict | list | None:
        """GET JSON. Returns None on 404 and network errors: metadata is best effort."""
        cache = self._cache_file(url, params)
        if cache and cache.exists() and time.time() - cache.stat().st_mtime < self.cache_ttl:
            return json.loads(cache.read_text(encoding="utf-8"))
        self._wait(urlparse(url).hostname or "")
        try:
            r = self.client.get(url, params=params)
            if r.status_code == 503:  # MusicBrainz throttling: back off once
                time.sleep(2)
                r = self.client.get(url, params=params)
        except httpx.HTTPError:
            return None
        if r.status_code == 404:
            data = None
        elif r.status_code != 200:
            return None
        else:
            data = r.json()
        if cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(data), encoding="utf-8")
        return data

    def get_bytes(self, url: str) -> bytes | None:
        self._wait(urlparse(url).hostname or "")
        try:
            r = self.client.get(url)
        except httpx.HTTPError:
            return None
        if r.status_code != 200 or not r.content:
            return None
        return r.content
