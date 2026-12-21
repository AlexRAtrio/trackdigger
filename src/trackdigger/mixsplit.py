"""Find where a long mix should be cut into songs.

Sources, best first: the video's chapters, a tracklist with timestamps in the description, the
same in a comment, and finally the silences between songs. Nothing here cuts anything: it only
makes a proposal that you check, move and approve in Review.
"""

from __future__ import annotations

import re

from .titles import parse_title

MIN_PARTS = 3  # fewer timestamps than this is not a tracklist
MIN_PART_SECONDS = 20.0
# A stamp is m:ss, mm:ss or h:mm:ss, not glued to other digits (so "2:30:15" stays one stamp).
_STAMP = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?([0-5]?\d):([0-5]\d)(?![\d:])")
_LEAD_NUMBER = re.compile(r"^\s*\(?\d{1,3}\s*[\.\)\]:\-–]\s+")
_EDGE_PUNCT = " \t-–—:|·•>[]()\"'"


def looks_like_mix(duration: float | None, chapters: list | None, min_minutes: float) -> bool:
    """Long videos are mixes, and so is anything with a real list of chapters."""
    if duration and duration >= min_minutes * 60:
        return True
    return bool(chapters) and len(chapters) >= MIN_PARTS and bool(duration) and duration > 600


def split_label(label: str) -> tuple[str | None, str]:
    """ "03. Artist - Title" -> ("Artist", "Title"); a label with no artist gives (None, label)."""
    text = _LEAD_NUMBER.sub("", label.strip()).strip(_EDGE_PUNCT)
    if text.count("(") > text.count(")"):
        text += ")"  # "Song (original by X) - 1:02": the edge trim ate the bracket
    parsed = parse_title(text, None)
    artist = parsed.artist.strip() if parsed.artist else None
    return artist or None, (parsed.title or text).strip()


def _finish(starts: list[tuple[float, str]], duration: float) -> list[dict]:
    """[(start, label)] -> parts that run to the next start (the last to the end)."""
    parts = []
    for i, (start, label) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else duration
        if end - start < 1:
            continue
        artist, title = split_label(label) if label else (None, "")
        parts.append(
            {"start": round(start, 2), "end": round(end, 2), "artist": artist, "title": title}
        )
    return parts


def from_chapters(chapters: list[dict] | None, duration: float) -> list[dict]:
    items = [
        (float(c.get("start_time") or 0), str(c.get("title") or ""))
        for c in chapters or []
        if isinstance(c, dict)
    ]
    items = sorted(i for i in items if i[0] < duration)
    return _finish(items, duration) if len(items) >= MIN_PARTS else []


def parse_stamps(text: str, duration: float) -> list[tuple[float, str]]:
    """Lines with a timestamp -> [(seconds, label)], in order. Empty unless it reads as a list."""
    found: list[tuple[float, str]] = []
    for line in (text or "").splitlines():
        m = _STAMP.search(line)
        if not m:
            continue
        h, mi, s = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
        seconds = h * 3600 + mi * 60 + s
        label = (line[: m.start()] + " " + line[m.end() :]).strip(_EDGE_PUNCT)
        if seconds < duration:
            found.append((float(seconds), label))
    # Keep the longest run that only goes forward in time (drops stray "2:30" mentions).
    best: list[tuple[float, str]] = []
    run: list[tuple[float, str]] = []
    for item in found:
        if run and item[0] <= run[-1][0]:
            run = []
        run.append(item)
        if len(run) > len(best):
            best = list(run)
    return best if len(best) >= MIN_PARTS else []


def from_text(text: str, duration: float) -> list[dict]:
    items = parse_stamps(text, duration)
    if items and items[0][0] > 5:  # the first song starts after an intro: start at 0:00 anyway
        items = [(0.0, "")] + items
    return _finish(items, duration) if items else []


def from_silence(silences: list[list[float]], duration: float) -> list[dict]:
    """Cut in the silent gaps. The silence itself is dropped, so parts don't start with dead air."""
    parts = []
    start = 0.0
    for a, b in silences:
        if b < 0:
            b = duration
        if a - start >= MIN_PART_SECONDS:
            parts.append(
                {"start": round(start, 2), "end": round(a, 2), "artist": None, "title": ""}
            )
            start = b
    if duration - start >= MIN_PART_SECONDS:
        parts.append(
            {"start": round(start, 2), "end": round(duration, 2), "artist": None, "title": ""}
        )
    return parts if len(parts) >= 2 else []


def propose(
    info: dict, duration: float, comments: list[str] | None = None
) -> tuple[str, list[dict]]:
    """(source, parts) from chapters, then the description, then comments. ("", []) if none."""
    parts = from_chapters(info.get("chapters"), duration)
    if parts:
        return "chapters", parts
    parts = from_text(info.get("description") or "", duration)
    if parts:
        return "description", parts
    best: list[dict] = []
    for c in comments or []:
        got = from_text(c, duration)
        if len(got) > len(best):
            best = got
    return ("comments", best) if best else ("", [])


def close_brackets(text: str) -> str:
    """'Kimamani Reflection (New Version' -> '... (New Version)'."""
    for o, c in ("()", "[]", "（）"):
        if text.count(o) > text.count(c):
            text += c * (text.count(o) - text.count(c))
    return text


def fit(parts: list[dict], shift: float, duration: float) -> list[dict]:
    """Another upload's parts moved by `shift` seconds and trimmed to this copy's length.
    A song cut short at either edge is kept if most of it is there."""
    out = []
    for p in parts:
        start, end = p["start"] + shift, p["end"] + shift
        a, b = max(0.0, start), min(duration, end)
        if b - a < 1 or (b - a < (end - start) / 2 and b - a < MIN_PART_SECONDS):
            continue
        out.append({**p, "start": round(a, 2), "end": round(b, 2)})
    if out and out[0]["start"] > 5:
        out.insert(0, {"start": 0.0, "end": out[0]["start"], "artist": None, "title": ""})
    if out:
        out[-1]["end"] = round(duration, 2)
    return out if len(out) >= MIN_PARTS else []


def fill_artist(parts: list[dict], video_title: str) -> list[dict]:
    """A concert or album ("Scorpions - Acoustica") whose list gives only song titles: the
    songs are by the artist the video title names."""
    named = [p for p in parts if p.get("title")]
    if not named or any(p.get("artist") for p in named):
        return parts
    artist = parse_title(video_title, None).artist
    if not artist:
        return parts
    return [{**p, "artist": artist} if p.get("title") else p for p in parts]


def clean_parts(parts: list[dict], duration: float | None = None) -> list[dict]:
    """Validate parts coming from the review form: numbers in range, sorted, no overlaps."""
    out = []
    for p in parts:
        try:
            a, b = float(p["start"]), float(p["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if duration:
            b = min(b, duration)
        if a < 0 or b - a < 1:
            continue
        out.append(
            {
                "start": round(a, 2),
                "end": round(b, 2),
                "artist": " ".join(str(p.get("artist") or "").split()) or None,
                "title": " ".join(str(p.get("title") or "").split()),
                **({"genre": p["genre"]} if p.get("genre") else {}),
            }
        )
    out.sort(key=lambda p: p["start"])
    for prev, nxt in zip(out, out[1:], strict=False):
        prev["end"] = min(prev["end"], nxt["start"])
    return [p for p in out if p["end"] - p["start"] >= 1]
