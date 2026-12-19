"""The few YouTube Data API calls needed for a trial playlist.

Quota: a playlist or playlist-item insert costs 50 units, the default daily quota is 10,000, so
about 190 additions a day. Searching for videos does not use the API (it goes through yt-dlp).
"""

from __future__ import annotations

import httpx

from .ytauth import AuthError, YouTubeAuth

API = "https://www.googleapis.com/youtube/v3"


class YouTubeError(Exception):
    pass


class QuotaExceeded(YouTubeError):
    pass


class YouTubeAPI:
    def __init__(self, auth: YouTubeAuth, transport: httpx.BaseTransport | None = None):
        self.auth = auth
        self.client = httpx.Client(timeout=20, transport=transport)

    def _req(self, method: str, path: str, **kw) -> dict:
        token = self.auth.access_token()
        try:
            r = self.client.request(
                method, f"{API}{path}", headers={"Authorization": f"Bearer {token}"}, **kw
            )
        except httpx.HTTPError as e:
            raise YouTubeError(f"Can't reach YouTube: {e}") from e
        if r.status_code == 401:
            raise AuthError("YouTube sign-in was rejected. Connect YouTube again.")
        if r.status_code >= 400:
            try:
                err = r.json()["error"]
                reasons = {e.get("reason") for e in err.get("errors", [])}
                message = err.get("message", "")
            except (ValueError, KeyError):
                reasons, message = set(), r.text[:200]
            if "quotaExceeded" in reasons or "rateLimitExceeded" in reasons:
                raise QuotaExceeded(
                    "YouTube's daily limit is used up. It resets at midnight Pacific."
                )
            raise YouTubeError(f"YouTube said {r.status_code}: {message}")
        return r.json() if r.content else {}

    def find_playlist(self, title: str) -> str | None:
        token = None
        while True:
            params = {"part": "snippet", "mine": "true", "maxResults": 50}
            if token:
                params["pageToken"] = token
            data = self._req("GET", "/playlists", params=params)
            for item in data.get("items", []):
                if item["snippet"]["title"] == title:
                    return item["id"]
            token = data.get("nextPageToken")
            if not token:
                return None

    def create_playlist(self, title: str, description: str) -> str:
        data = self._req(
            "POST",
            "/playlists",
            params={"part": "snippet,status"},
            json={
                "snippet": {"title": title, "description": description},
                "status": {"privacyStatus": "private"},
            },
        )
        return data["id"]

    def ensure_playlist(self, title: str, description: str = "") -> str:
        return self.find_playlist(title) or self.create_playlist(title, description)

    def add_video(self, playlist_id: str, video_id: str) -> None:
        self._req(
            "POST",
            "/playlistItems",
            params={"part": "snippet"},
            json={
                "snippet": {
                    "playlistId": playlist_id,
                    "resourceId": {"kind": "youtube#video", "videoId": video_id},
                }
            },
        )
