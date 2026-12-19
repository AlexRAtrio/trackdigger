"""Free metadata sources: MusicBrainz + Cover Art Archive, Deezer and the iTunes Search API.

Each source turns (artist, title) into a list of Candidates. None of them needs an API key.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from ..titles import similarity
from .http import Http

MB_API = "https://musicbrainz.org/ws/2"
CAA = "https://coverartarchive.org"
DEEZER_API = "https://api.deezer.com"
ITUNES_API = "https://itunes.apple.com/search"


@dataclass
class Candidate:
    source: str
    artist: str
    title: str
    album: str | None = None
    album_artist: str | None = None
    year: int | None = None
    track_no: int | None = None
    cover_url: str | None = None
    duration: float | None = None
    score: float = 0.0
    ref: str | None = None  # id in the source, e.g. a MusicBrainz recording id
    release_type: str | None = None  # "album", "single", "ep" or "compilation"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Candidate:
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def score(c: Candidate, artist: str | None, title: str, duration: float | None) -> float:
    title_s = similarity(c.title, title)
    if artist:
        artist_s = similarity(c.artist, artist)
        # Titles like "Artist - Song" are sometimes parsed backwards.
        swapped = (similarity(c.title, artist) + similarity(c.artist, title)) / 2
        base = max((artist_s + title_s) / 2, swapped * 0.95)
    else:
        base = title_s * 0.8  # no artist to confirm the match
    if duration and c.duration:
        diff = abs(duration - c.duration)
        dur_s = 1.0 if diff <= 3 else 0.6 if diff <= 10 else 0.0
        return round(0.85 * base + 0.15 * dur_s, 3)
    return round(base, 3)


def _year(date: str | None) -> int | None:
    if date and len(date) >= 4 and date[:4].isdigit():
        return int(date[:4])
    return None


# MusicBrainz -------------------------------------------------------------------------------


def _mb_credit(credits: list[dict] | None) -> str:
    return "".join(c.get("name", "") + c.get("joinphrase", "") for c in credits or []).strip()


def _mb_release_rank(rel: dict) -> tuple:
    """Prefer official studio albums, then EPs and singles; compilations and live albums last."""
    rg = rel.get("release-group") or {}
    primary = rg.get("primary-type") or ""
    secondary = rg.get("secondary-types") or []
    type_rank = {"Album": 0, "EP": 1, "Single": 2}.get(primary, 3)
    return (
        rel.get("status") != "Official",
        bool(secondary),
        type_rank,
        rel.get("date") or "9999",
    )


def _mb_type(rg: dict) -> str | None:
    if "Compilation" in (rg.get("secondary-types") or []):
        return "compilation"
    primary = (rg.get("primary-type") or "").lower()
    return primary if primary in ("album", "single", "ep") else None


def _lucene(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def musicbrainz(http: Http, artist: str | None, title: str, limit: int = 8) -> list[Candidate]:
    query = f'recording:"{_lucene(title)}"'
    if artist:
        query += f' AND artist:"{_lucene(artist)}"'
    data = http.get_json(f"{MB_API}/recording", {"query": query, "fmt": "json", "limit": limit})
    out: list[Candidate] = []
    for rec in (data or {}).get("recordings", []):
        releases = sorted(rec.get("releases") or [], key=_mb_release_rank)
        rel = releases[0] if releases else {}
        rg = rel.get("release-group") or {}
        track_no = None
        media = rel.get("media") or []
        if media and media[0].get("track"):
            num = media[0]["track"][0].get("number")
            track_no = int(num) if num and str(num).isdigit() else None
        out.append(
            Candidate(
                source="musicbrainz",
                artist=_mb_credit(rec.get("artist-credit")),
                title=rec.get("title", ""),
                album=rel.get("title"),
                album_artist=_mb_credit(rel.get("artist-credit")) or None,
                year=_year(rel.get("date") or rec.get("first-release-date")),
                track_no=track_no,
                cover_url=f"{CAA}/release-group/{rg['id']}/front-500" if rg.get("id") else None,
                duration=(rec["length"] / 1000) if rec.get("length") else None,
                ref=rec.get("id"),
                release_type=_mb_type(rg),
            )
        )
    return out


# Deezer ------------------------------------------------------------------------------------


def deezer(http: Http, artist: str | None, title: str, limit: int = 8) -> list[Candidate]:
    q = f'artist:"{artist}" track:"{title}"' if artist else title
    data = http.get_json(f"{DEEZER_API}/search", {"q": q, "limit": limit})
    out: list[Candidate] = []
    for t in (data or {}).get("data", []):
        album = t.get("album") or {}
        out.append(
            Candidate(
                source="deezer",
                artist=(t.get("artist") or {}).get("name", ""),
                title=t.get("title", ""),
                album=album.get("title"),
                cover_url=album.get("cover_xl") or album.get("cover_big"),
                duration=t.get("duration"),
                ref=str(t.get("id")) if t.get("id") else None,
            )
        )
    return out


def deezer_details(http: Http, c: Candidate) -> Candidate:
    """Search results lack the track number and date; fetch them for the chosen candidate."""
    if c.source != "deezer" or not c.ref:
        return c
    t = http.get_json(f"{DEEZER_API}/track/{c.ref}") or {}
    c.track_no = t.get("track_position") or c.track_no
    c.year = _year(t.get("release_date")) or c.year
    album = t.get("album") or {}
    c.album_artist = (album.get("artist") or {}).get("name") or c.album_artist
    if album.get("id"):
        a = http.get_json(f"{DEEZER_API}/album/{album['id']}") or {}
        kind = {"compile": "compilation"}.get(a.get("record_type"), a.get("record_type"))
        c.release_type = kind if kind in ("album", "single", "ep", "compilation") else None
        c.album_artist = (a.get("artist") or {}).get("name") or c.album_artist
    return c


# iTunes ------------------------------------------------------------------------------------


def itunes(http: Http, artist: str | None, title: str, limit: int = 8) -> list[Candidate]:
    term = f"{artist} {title}" if artist else title
    data = http.get_json(ITUNES_API, {"term": term, "entity": "song", "limit": limit})
    out: list[Candidate] = []
    for t in (data or {}).get("results", []):
        art = t.get("artworkUrl100")
        collection = t.get("collectionName") or ""
        kind = None
        for suffix, k in ((" - Single", "single"), (" - EP", "ep")):
            if collection.endswith(suffix):
                collection, kind = collection[: -len(suffix)], k
        out.append(
            Candidate(
                source="itunes",
                artist=t.get("artistName", ""),
                title=t.get("trackName", ""),
                album=collection or None,
                album_artist=t.get("collectionArtistName"),
                release_type=kind or ("album" if (t.get("trackCount") or 0) > 3 else None),
                year=_year(t.get("releaseDate")),
                track_no=t.get("trackNumber"),
                cover_url=art.replace("100x100bb", "600x600bb") if art else None,
                duration=(t["trackTimeMillis"] / 1000) if t.get("trackTimeMillis") else None,
                ref=str(t.get("trackId")) if t.get("trackId") else None,
            )
        )
    return out
