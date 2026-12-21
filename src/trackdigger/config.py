"""User settings, stored as JSON in the platform's config folder (never in the library or repo)."""

from __future__ import annotations

import contextlib
import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from platformdirs import user_config_dir, user_music_dir

APP_NAME = "trackdigger"


def config_path() -> Path:
    return Path(user_config_dir(APP_NAME, appauthor=False)) / "config.json"


def default_library() -> Path:
    return Path(user_music_dir()) / "TrackDigger"


@dataclass
class Settings:
    library_dir: str = field(default_factory=lambda: str(default_library()))
    # Browser to read YouTube cookies from, for private playlists: "chrome", "firefox", "safari".
    # Empty means no cookies (public and unlisted playlists only).
    cookies_browser: str = ""
    # Optional browser profile name, so two Google accounts can live in two profiles.
    cookies_profile: str = ""
    # Matches at or above this confidence are written without review.
    auto_approve: float = 0.85
    # LAME VBR quality: 0 is best (~245 kbps), 2 is ~190 kbps.
    mp3_quality: int = 0
    # An album gets its own folder once you have this many of its songs; fewer sit directly
    # in the artist's folder.
    min_album_songs: int = 2
    # Artists with this many songs or fewer are filed in a shared "<Genre> Mix" folder
    # (album artist "Various Artists") instead of a folder of their own. 0 turns this off.
    small_artist_songs: int = 3
    # Set after the library has been re-filed by an update's new folder rules.
    library_refiled: int = 0
    small_fixed: int = 0  # one-song artists re-checked by Claude after an update
    mixes_rechecked: int = 0  # mixes cut only at silences, looked at again after an update
    # Videos at least this long are treated as mixes to split (you approve every cut).
    mix_min_minutes: float = 20.0
    # Suggest (never apply) trims for long silences and SponsorBlock's non-music parts.
    suggest_silence: bool = True
    suggest_sponsorblock: bool = True
    # Recommendations are parked until after the Android app: hidden unless this is true.
    show_recommendations: bool = False
    # Serve the MCP tools for Claude at /mcp on the web UI's port while TrackDigger runs.
    mcp_in_ui: bool = True
    # Turn the Tailscale Funnel for /mcp/<token> on at start and off at exit (needs Tailscale).
    auto_funnel: bool = True
    # Let the AI check every new song's artist, title and genre against its video title. A fix
    # it is sure of is applied (and can be undone on the song's page); unsure songs go to Review.
    ai_before_review: bool = True
    # How many songs download at the same time during a sync (1 = one after another).
    parallel_downloads: int = 4
    # Look at your YouTube account every 30 minutes for new playlists and songs (asks first).
    watch_youtube: bool = True
    # Secret part of the outside address (/mcp/<token>), made on first start. Only that path
    # answers requests that come through a tunnel such as Tailscale Funnel.
    mcp_token: str = ""
    # Recommendations. The keys live only in this settings file, never in the library or repo.
    lastfm_key: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""

    @property
    def library(self) -> Path:
        return Path(self.library_dir).expanduser()

    def cookies_spec(self) -> str | None:
        if not self.cookies_browser:
            return None
        if self.cookies_profile:
            return f"{self.cookies_browser}:{self.cookies_profile}"
        return self.cookies_browser


def load_settings(path: Path | None = None) -> Settings:
    path = path or config_path()
    if not path.exists():
        return Settings()
    data = json.loads(path.read_text(encoding="utf-8"))
    known = {f.name for f in fields(Settings)}
    return Settings(**{k: v for k, v in data.items() if k in known})


def save_settings(settings: Settings, path: Path | None = None) -> Path:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    with contextlib.suppress(OSError):  # it can hold API keys: readable by you only
        path.chmod(0o600)
    return path
