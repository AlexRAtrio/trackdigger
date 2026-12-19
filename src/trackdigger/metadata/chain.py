"""Find the best metadata for a video by asking the free sources in order."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ..titles import ParsedTitle, parse_title, similarity
from . import sources
from .http import Http
from .sources import Candidate

# Sources in the order they are asked. Later ones are skipped once a confident match is found,
# except that a cover is always looked for.
Source = Callable[[Http, str | None, str], list[Candidate]]
DEFAULT_SOURCES: tuple[Source, ...] = (sources.musicbrainz, sources.deezer, sources.itunes)
GOOD_ENOUGH = 0.9


@dataclass
class MatchResult:
    parsed: ParsedTitle
    best: Candidate | None
    candidates: list[Candidate] = field(default_factory=list)

    @property
    def confidence(self) -> float:
        return self.best.score if self.best else 0.0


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
    if query is not None:  # the user corrected the artist/title by hand
        parsed = query
    elif hints.get("artist") and hints.get("title"):
        # Official "Topic" uploads carry clean artist/track fields: trust them for the query.
        parsed = ParsedTitle(hints["artist"], hints["title"])
    else:
        parsed = parse_title(video_title, channel)

    candidates: list[Candidate] = []
    for fn in source_fns:
        found = fn(http, parsed.artist, parsed.title)
        for c in found:
            c.score = sources.score(c, parsed.artist, parsed.title, duration)
        candidates.extend(found)
        best_so_far = max(candidates, key=_rank, default=None)
        confident = best_so_far and best_so_far.score >= GOOD_ENOUGH and best_so_far.album
        if confident and best_so_far.cover_url:
            break

    if hints.get("album") and parsed.artist:
        candidates.append(
            Candidate(
                source="youtube",
                artist=parsed.artist,
                title=parsed.title,
                album=hints["album"],
                year=hints.get("year"),
                cover_url=hints.get("thumbnail"),
                score=0.88,
            )
        )

    candidates.sort(key=_rank, reverse=True)
    best = candidates[0] if candidates else None
    if best:
        best = sources.deezer_details(http, best)
        if not best.cover_url:
            best.cover_url = cover_fallback(best, candidates)
    return MatchResult(parsed=parsed, best=best, candidates=candidates[:12])


def _rank(c: Candidate) -> tuple:
    # Score first; among equals prefer candidates with an album, then MusicBrainz (CC0 data).
    return (c.score, bool(c.album), c.source == "musicbrainz")


def cover_fallback(best: Candidate, candidates: list[Candidate]) -> str | None:
    """Borrow a cover from another source that found the same album."""
    for c in candidates:
        if c is best or not c.cover_url:
            continue
        if best.album and c.album and similarity(best.album, c.album) >= 0.85:
            return c.cover_url
    return None
