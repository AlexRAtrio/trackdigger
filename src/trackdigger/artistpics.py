"""One picture per artist, for the Android player, from Deezer's artist pages.

Pictures go to ``<library>/.artists/<name>.jpg`` so Syncthing brings them to the phone, and the
phone index lists them. Only an artist whose name matches (spelling, accents and "The" aside)
gets a picture; misses are remembered for a week so Deezer isn't asked again and again.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .library import safe_name
from .metadata.chain import same_artist
from .metadata.sources import DEEZER_API

if TYPE_CHECKING:
    from .pipeline import Engine

log = logging.getLogger(__name__)

FOLDER = ".artists"
SKIP = {"various artists", "unknown artist", "unknown", ""}
RETRY_AFTER = 7 * 24 * 3600


def folder(engine: Engine) -> Path:
    return engine.library / FOLDER


def file_for(engine: Engine, artist: str) -> Path:
    return folder(engine) / f"{safe_name(artist)}.jpg"


def artists(engine: Engine) -> list[str]:
    """The names the phone groups by: album artist, else artist."""
    names = {
        (t.album_artist or t.artist or "").strip() for t in engine.state.tracks(status="written")
    }
    return sorted(n for n in names if n.lower() not in SKIP)


def existing(engine: Engine) -> dict[str, str]:
    """artist -> picture path relative to the library, for the ones that have one."""
    out = {}
    for name in artists(engine):
        f = file_for(engine, name)
        if f.exists():
            out[name] = f"{FOLDER}/{f.name}"
    return out


def _misses_file(engine: Engine) -> Path:
    return engine.library / ".trackdigger" / "artist-pictures.json"


def fetch_missing(engine: Engine, limit: int = 200) -> int:
    """Look up pictures for artists that have none. Returns how many were saved."""
    misses_path = _misses_file(engine)
    try:
        misses = json.loads(misses_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        misses = {}
    saved = 0
    now = time.time()
    for name in artists(engine)[:limit]:
        dest = file_for(engine, name)
        if dest.exists() or now - misses.get(name, 0) < RETRY_AFTER:
            continue
        data = picture(engine, name)
        if data is None:
            misses[name] = now
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(dest)
        misses.pop(name, None)
        saved += 1
    try:
        misses_path.parent.mkdir(parents=True, exist_ok=True)
        misses_path.write_text(json.dumps(misses, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return saved


def _candidates(artist: str) -> list[str]:
    """The full name first, then its parts: "A y B" / "A & B" / "A feat. B" -> A, B."""
    out = [artist]
    for part in re.split(r"\s+(?:y|e|&|and|feat\.?|ft\.?|with|\+)\s+|,|;", artist, flags=re.I):
        part = part.strip()
        if part and part not in out and len(part) > 2:
            out.append(part)
    return out


def _jpeg(engine: Engine, url: str | None) -> bytes | None:
    if not url or "/artist//" in url:  # Deezer's "no photo" placeholder has an empty hash
        return None
    data = engine.http.get_bytes(url)
    return data if data and data[:3] == b"\xff\xd8\xff" else None


def picture(engine: Engine, artist: str) -> bytes | None:
    """Deezer first (full name, then each part of a combined name), then Wikipedia."""
    for name in _candidates(artist):
        found = engine.http.get_json(f"{DEEZER_API}/search/artist", {"q": name, "limit": 5})
        for a in (found or {}).get("data", []) if isinstance(found, dict) else []:
            if not same_artist(a.get("name", ""), name):
                continue
            data = _jpeg(engine, a.get("picture_xl") or a.get("picture_big"))
            if data:
                return data
            break
    for name in _candidates(artist)[:2]:
        data = _wikipedia(engine, name)
        if data:
            return data
    return None


MUSIC_WORDS = ("singer", "band", "musician", "rapper", "composer", "songwriter", "duo", "group")


def _wikipedia(engine: Engine, name: str) -> bytes | None:
    """The lead image of the English Wikipedia page with exactly this title, if the page is
    about a musician or group."""
    found = engine.http.get_json(
        "https://en.wikipedia.org/w/api.php",
        {
            "action": "query",
            "format": "json",
            "redirects": 1,
            "titles": name,
            "prop": "pageimages|extracts",
            "piprop": "thumbnail",
            "pithumbsize": 600,
            "exintro": 1,
            "explaintext": 1,
            "exchars": 400,
        },
    )
    pages = ((found or {}).get("query") or {}).get("pages", {}) if isinstance(found, dict) else {}
    for page in pages.values():
        text = (page.get("extract") or "").lower()
        thumb = (page.get("thumbnail") or {}).get("source")
        if thumb and any(w in text for w in MUSIC_WORDS):
            data = engine.http.get_bytes(thumb)
            if data and data[:3] == b"\xff\xd8\xff":
                return data
    return None
