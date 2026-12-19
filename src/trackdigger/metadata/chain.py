"""Name a song from its video, then look up its album.

The artist and the title always come from the video itself: its title ("Artist - Song"), or the
music metadata YouTube attaches to official uploads. Never from a search result. The free
sources (MusicBrainz, Deezer, iTunes) are only asked which album the song is on, its year,
track number and cover, and a result is used only if it is clearly the same recording: same
artist, same title, not a karaoke/live/remix version, and not a compilation.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

from ..titles import _FEAT, ParsedTitle, parse_title, similarity
from . import sources
from .http import Http
from .sources import Candidate

Source = Callable[[Http, str | None, str], list[Candidate]]
DEFAULT_SOURCES: tuple[Source, ...] = (sources.musicbrainz, sources.deezer, sources.itunes)

SAME = 0.85  # artist and title must each be at least this similar
MAX_DURATION_GAP = 20  # seconds: a longer gap means a different recording

# Words that mark a different version of a song. A candidate carrying one is rejected unless
# the video title says the same thing.
_VARIANTS = re.compile(
    r"\b(?:karaoke|instrumental|tribute|in\s+the\s+style\s+of|originally\s+performed|"
    r"made\s+famous|stilo|cover|covered|remix|rmx|bootleg|mashup|live|acoustic|"
    r"unplugged|demo|sped\s+up|slowed|reverb|nightcore|8d|piano\s+version|orchestral|"
    r"lullaby|re-?recorded|medley|backing\s+track)\b",
    re.IGNORECASE,
)
_VARIOUS = re.compile(
    r"^(?:various(?:\s+artists)?|artisti\s+vari|vari\s+artisti|varios(?:\s+artistas)?|"
    r"artistes\s+divers|verschiedene(?:\s+interpreten)?|v\.?a\.?)$",
    re.IGNORECASE,
)
# Album names that are usually compilations, when a source does not say so.
_COMPILATION_NAME = re.compile(
    r"\b(?:hits|compilation|collection|anthology|playlist|essentials|now\s+that'?s|"
    r"top\s+\d+|the\s+best|summer|estate|festival|sanremo\s+\d{4}|radio|vol\.?\s*\d+)\b",
    re.IGNORECASE,
)


@dataclass
class MatchResult:
    parsed: ParsedTitle
    artist: str | None
    title: str
    best: Candidate | None  # the release the album details came from, if any
    candidates: list[Candidate] = field(default_factory=list)
    confidence: float = 0.0


def match(
    http: Http,
    video_title: str,
    channel: str | None = None,
    duration: float | None = None,
    hints: dict | None = None,
    source_fns: tuple[Source, ...] = DEFAULT_SOURCES,
    query: ParsedTitle | None = None,
) -> MatchResult:
    hints = hints or {}
    if query is not None:  # the user typed the artist and title
        parsed = query
        parsed.how = "query"
    elif hints.get("artist") and hints.get("title"):
        # Official uploads carry YouTube Music's own artist and track fields.
        parsed = ParsedTitle(hints["artist"], hints["title"], how="hints")
    else:
        parsed = parse_title(video_title, channel)

    artist, title = parsed.artist, parsed.title
    confidence = parsed.confidence
    candidates: list[Candidate] = []
    accepted: list[Candidate] = []
    for fn in source_fns:
        found = fn(http, artist, title)
        for c in found:
            c.score = sources.score(c, artist, title, duration)
        candidates.extend(found)
        accepted.extend(c for c in found if same_recording(c, artist, title, duration, video_title))
        if any(c.album and c.cover_url and c.release_type != "compilation" for c in accepted):
            break

    best = _pick_release(http, accepted, artist)
    if best is not None:
        if parsed.how == "channel" or _swapped(best, artist, title):
            # A source confirmed the guess: e.g. the uploader really is the artist.
            artist, title = _oriented(best, artist, title)
        artist = _refine(artist, best.artist)
        title = _refine(title, best.title)
        confidence = 1.0
    elif hints.get("album") and artist:
        best = Candidate(
            source="youtube",
            artist=artist,
            title=title,
            album=hints["album"],
            year=hints.get("year"),
            cover_url=hints.get("thumbnail"),
            score=1.0,
        )
        if parsed.how == "channel" and confidence >= 0.75:
            confidence = 0.9  # YouTube lists it as a song on an album by this channel

    if parsed.featuring and not _FEAT.search(title or ""):
        title = f"{title} (feat. {parsed.featuring})"
    candidates.sort(key=lambda c: c.score, reverse=True)
    return MatchResult(parsed, artist, title, best, candidates[:12], confidence)


def same_recording(
    c: Candidate, artist: str | None, title: str, duration: float | None, video_title: str
) -> bool:
    """True if the candidate is the song in the video, not a cover, a live take or a mix-up."""
    if not artist or not c.artist or not c.title:
        return False
    straight = _same_artist(c.artist, artist) and _same_title(c.title, title)
    swapped = _same_artist(c.artist, title) and _same_title(c.title, artist)
    if not (straight or swapped):
        return False
    said = set(m.lower() for m in _VARIANTS.findall(video_title))
    extra = {m.lower() for m in _VARIANTS.findall(f"{c.title} {c.album or ''}")} - said
    if extra:
        return False
    if is_compilation(c):
        return False
    return not (duration and c.duration and abs(duration - c.duration) > MAX_DURATION_GAP)


def is_compilation(c: Candidate) -> bool:
    if c.release_type == "compilation":
        return True
    return bool(c.album_artist and _VARIOUS.match(c.album_artist.strip()))


def _pick_release(http: Http, accepted: list[Candidate], artist: str | None) -> Candidate | None:
    """The best album for the song: a real release by the artist, with album details."""

    def rank(c: Candidate) -> tuple:
        named_like_compilation = bool(c.album and _COMPILATION_NAME.search(c.album))
        other_artist = bool(c.album_artist and not _same_artist(c.album_artist, artist or ""))
        return (
            not c.album,
            named_like_compilation or other_artist,
            c.release_type not in ("album", "ep", "single"),
            -c.score,
            c.source != "musicbrainz",
        )

    for c in sorted(accepted, key=rank)[:4]:
        c = sources.deezer_details(http, c)  # learns the release type and track number
        if is_compilation(c):
            continue
        if c.album_artist and not _same_artist(c.album_artist, artist or c.artist):
            continue
        if not c.cover_url:
            c.cover_url = cover_fallback(c, accepted)
        return c
    return None


def _split_artists(name: str) -> list[str]:
    parts = re.split(r"\s*(?:,|&|\band\b|\be\b|\bx\b|\bfeat\.?|\bft\.?|\bwith\b|/)\s*", name)
    return [p for p in parts if p.strip()]


def _same_artist(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if _plain_ratio(a, b) >= SAME:
        return True
    # "Calcutta" vs "Calcutta, Takagi & Ketra": the main artist matches.
    first_a, first_b = _split_artists(a), _split_artists(b)
    return bool(first_a and first_b) and _plain_ratio(first_a[0], first_b[0]) >= SAME


def _same_title(a: str, b: str) -> bool:
    return _plain_ratio(_FEAT.sub("", a), _FEAT.sub("", b)) >= SAME


def _plain_ratio(a: str, b: str) -> float:
    """Similarity without the containment shortcut, ignoring bracketed extras."""
    from difflib import SequenceMatcher

    from ..titles import normalize

    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    return 1.0 if na == nb else SequenceMatcher(None, na, nb).ratio()


def _swapped(c: Candidate, artist: str | None, title: str) -> bool:
    return bool(artist) and _same_artist(c.artist, title) and not _same_artist(c.artist, artist)


def _oriented(c: Candidate, artist: str | None, title: str) -> tuple[str | None, str]:
    if _swapped(c, artist, title):
        return title, artist or ""
    return artist, title


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^\w]+", "", text.casefold())


def _refine(ours: str | None, theirs: str | None) -> str | None:
    """Take the source's spelling ("OROSCOPO" -> "Oroscopo") only when it is the same name."""
    if not ours or not theirs:
        return ours
    theirs_core = _FEAT.sub("", theirs).strip()
    if _fold(ours) == _fold(theirs_core) and theirs_core:
        return theirs_core
    return ours


def cover_fallback(best: Candidate, candidates: list[Candidate]) -> str | None:
    """Borrow a cover from another source that found the same album."""
    for c in candidates:
        if c is best or not c.cover_url:
            continue
        if best.album and c.album and similarity(best.album, c.album) >= 0.85:
            return c.cover_url
    return None


# Used by the recommendation code to judge YouTube search results the same way.
same_artist = _same_artist
same_title = _same_title
VARIANT_WORDS = _VARIANTS
