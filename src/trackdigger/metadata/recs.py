"""Where recommendations come from. All free: MusicBrainz and Deezer need no key, Last.fm needs a
free API key. Each function returns plain dicts and an empty list when a service is unreachable.
"""

from __future__ import annotations

from ..titles import similarity
from .chain import same_artist
from .http import Http
from .sources import CAA, DEEZER_API, MB_API, _lucene

LASTFM_API = "https://ws.audioscrobbler.com/2.0/"


def album_tracks(http: Http, artist: str, album: str) -> dict | None:
    """An official album: {"title", "year", "cover", "tracks": [{"title", "no", "seconds"}]}."""
    query = f'release:"{_lucene(album)}" AND artist:"{_lucene(artist)}" AND status:official'
    found = http.get_json(f"{MB_API}/release", {"query": query, "fmt": "json", "limit": 8})
    releases = [
        r
        for r in (found or {}).get("releases", [])
        if similarity(r.get("title"), album) >= 0.9
        and (r.get("release-group") or {}).get("primary-type", "Album") in ("Album", "EP")
        and "Compilation" not in ((r.get("release-group") or {}).get("secondary-types") or [])
    ]
    if not releases:
        return None
    # The earliest official release is the original album, not a reissue.
    releases.sort(key=lambda r: r.get("date") or "9999")
    rel = releases[0]
    full = http.get_json(f"{MB_API}/release/{rel['id']}", {"inc": "recordings", "fmt": "json"})
    if not full:
        return None
    tracks = []
    for medium in full.get("media", []):
        for t in medium.get("tracks", []):
            tracks.append(
                {
                    "title": t.get("title", ""),
                    "no": t.get("position"),
                    "seconds": (t["length"] / 1000) if t.get("length") else None,
                }
            )
    year = (rel.get("date") or "")[:4]
    rg = (rel.get("release-group") or {}).get("id")
    return {
        "title": rel.get("title", album),
        "year": int(year) if year.isdigit() else None,
        "tracks": tracks,
        "cover": f"{CAA}/release-group/{rg}/front-500" if rg else None,
    }


def artist_top_tracks(http: Http, artist: str, limit: int = 10) -> list[dict]:
    """An artist's most played songs on Deezer: [{"title", "album", "seconds"}]."""
    found = http.get_json(f"{DEEZER_API}/search/artist", {"q": artist, "limit": 5})
    match = next(
        (a for a in (found or {}).get("data", []) if same_artist(a.get("name", ""), artist)), None
    )
    if not match:
        return []
    top = http.get_json(f"{DEEZER_API}/artist/{match['id']}/top", {"limit": limit})
    return [
        {
            "title": t.get("title_short") or t.get("title", ""),
            "album": (t.get("album") or {}).get("title"),
            "seconds": t.get("duration"),
            "artist": (t.get("artist") or {}).get("name") or artist,
        }
        for t in (top or {}).get("data", [])
    ]


def similar_tracks(http: Http, key: str, artist: str, title: str, limit: int = 8) -> list[dict]:
    """Last.fm's "similar songs": [{"artist", "title", "match"}], best first."""
    data = http.get_json(
        LASTFM_API,
        {
            "method": "track.getSimilar",
            "artist": artist,
            "track": title,
            "api_key": key,
            "format": "json",
            "limit": limit,
            "autocorrect": 1,
        },
    )
    out = []
    for t in ((data or {}).get("similartracks") or {}).get("track", []):
        name, who = t.get("name"), (t.get("artist") or {}).get("name")
        if name and who:
            out.append({"artist": who, "title": name, "match": float(t.get("match") or 0)})
    return out


def related_artist_songs(
    http: Http, artist: str, artists: int = 3, per_artist: int = 2
) -> list[dict]:
    """Popular songs by artists Deezer lists as related to this one (no key needed).

    Returns [{"artist", "title", "match"}]; "match" falls from 0.9 for the closest artist.
    """
    found = http.get_json(f"{DEEZER_API}/search/artist", {"q": artist, "limit": 5})
    me = next(
        (a for a in (found or {}).get("data", []) if same_artist(a.get("name", ""), artist)), None
    )
    if not me:
        return []
    related = http.get_json(f"{DEEZER_API}/artist/{me['id']}/related", {"limit": artists})
    out = []
    for rank, other in enumerate(((related or {}).get("data") or [])[:artists]):
        top = http.get_json(f"{DEEZER_API}/artist/{other['id']}/top", {"limit": per_artist})
        for t in (top or {}).get("data", [])[:per_artist]:
            out.append(
                {
                    "artist": other.get("name", ""),
                    "title": t.get("title_short") or t.get("title", ""),
                    "match": round(0.9 - 0.1 * rank, 2),
                }
            )
    return out


# Broad genres, most specific first. A tag such as "japanese city pop" lands in "city pop".
BASE_GENRES = (
    "city pop", "bossa nova", "k-pop", "j-pop", "hip hop", "hip-hop", "rap", "heavy metal",
    "metal", "punk", "indie", "alternative", "rock", "pop", "folk", "country", "jazz", "blues",
    "soul", "r&b", "funk", "reggae", "electronic", "house", "techno", "ambient", "classical",
    "soundtrack", "latin", "disco", "singer-songwriter", "cantautore", "world",
)  # fmt: skip
_NOT_GENRES = {
    "seen live", "american", "british", "italian", "french", "japanese", "german", "spanish",
    "english", "male vocalists", "female vocalists", "favorites", "favourite", "all",
    "usa", "uk", "united states", "male", "female", "00s", "90s", "80s", "70s", "60s", "50s",
}  # fmt: skip


def broad_genre(tag: str) -> str | None:
    """Map a free-form tag to one broad genre, or None if it isn't a genre."""
    t = tag.lower().strip()
    if not t or t in _NOT_GENRES:
        return None
    for base in BASE_GENRES:
        if base in t:
            return {"hip-hop": "hip hop", "rap": "hip hop"}.get(base, base)
    return t


def artist_genres(http: Http, artist: str) -> list[str]:
    """The genre tags people gave this artist, most popular first (MusicBrainz, then Deezer)."""
    found = http.get_json(
        f"{MB_API}/artist", {"query": f'artist:"{_lucene(artist)}"', "fmt": "json", "limit": 3}
    )
    for a in (found or {}).get("artists", []):
        if not same_artist(a.get("name", ""), artist):
            continue
        tags = sorted(a.get("tags") or [], key=lambda t: -(t.get("count") or 0))
        names = [t["name"] for t in tags if t.get("name")]
        if names:
            return names[:6]
    # Fallback: the genre Deezer files this artist's first album under.
    d = http.get_json(f"{DEEZER_API}/search/artist", {"q": artist, "limit": 5})
    me = next(
        (x for x in (d or {}).get("data", []) if same_artist(x.get("name", ""), artist)), None
    )
    if not me:
        return []
    albums = http.get_json(f"{DEEZER_API}/artist/{me['id']}/albums", {"limit": 1})
    first = ((albums or {}).get("data") or [None])[0]
    if not first:
        return []
    full = http.get_json(f"{DEEZER_API}/album/{first['id']}")
    return [g["name"] for g in ((full or {}).get("genres") or {}).get("data", []) if g.get("name")]
