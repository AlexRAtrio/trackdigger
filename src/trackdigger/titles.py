"""Turn messy video titles like 'Artist - Song (Official Video) [HD]' into an artist and a title."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Bracketed or trailing bits that describe the video, not the song.
_JUNK_WORDS = (
    r"official(?:\s+(?:music|lyrics?|hd|4k))?\s*(?:video|audio|visuali[sz]er|mv|clip)?",
    r"(?:music|lyrics?|lyric|audio|hd|hq|4k|360°?|live)\s+video",
    r"(?:with\s+)?lyrics?",
    r"audio(?:\s+only)?",
    r"visuali[sz]er",
    r"video\s*oficial|clip\s*officiel|videoclip",
    r"m/?v",
    r"hd|hq|4k|1080p|720p|full\s*hd",
    r"remaster(?:ed)?(?:\s+\d{4})?(?:\s+version)?|\d{4}\s+remaster(?:ed)?",
    r"explicit|clean(?:\s+version)?",
    r"free\s+download",
)
_JUNK_ANY = re.compile(r"\b(?:" + "|".join(_JUNK_WORDS) + r")(?!\w)", re.IGNORECASE)


class _Junk:
    """Bracket text is junk if nothing but junk words and punctuation remain once removed."""

    @staticmethod
    def match(text: str) -> bool:
        rest = _JUNK_ANY.sub(" ", text)
        return bool(text.strip()) and not re.sub(r"[\W_]+", "", rest)


_JUNK = _Junk()
_BRACKETS = re.compile(r"[\(\[【「『]([^\)\]】」』]*)[\)\]】」』]")
_SEPARATORS = re.compile(r"\s+[-–—~|]\s+|\s*[–—]\s*")
_FEAT = re.compile(
    r"\s*[\(\[]?\s*\b(?:feat\.?|ft\.?|featuring)\s+([^\)\]\-–—|]+?)\s*(?:[\)\]]|(?=\s[-–—|]\s)|$)",
    re.IGNORECASE,
)
_CHANNEL_SUFFIX = re.compile(r"\s*(?:-\s*topic|vevo|official|music|records)\s*$", re.IGNORECASE)
_QUOTED = re.compile(r'^(?P<artist>.+?)\s+["“](?P<title>[^"”]+)["”]')


@dataclass
class ParsedTitle:
    artist: str | None
    title: str
    featuring: str | None = None

    @property
    def query_artist(self) -> str | None:
        return self.artist


def _strip_junk(text: str) -> str:
    def repl(m: re.Match) -> str:
        inner = m.group(1)
        return "" if _JUNK.match(inner) or _FEAT.fullmatch(f"({inner})") else m.group(0)

    previous = None
    while previous != text:
        previous = text
        text = _BRACKETS.sub(repl, text)
    # Trailing junk without brackets: "Song - Official Video", "Song | Lyrics"
    parts = re.split(r"\s+[-|/]\s+", text)
    while len(parts) > 1 and _JUNK.match(parts[-1]):
        parts.pop()
    text = " - ".join(parts)
    return re.sub(r"\s{2,}", " ", text).strip(" -|")


def clean_channel(channel: str | None) -> str | None:
    if not channel:
        return None
    name = _CHANNEL_SUFFIX.sub("", channel).strip()
    return name or channel


def parse_title(video_title: str, channel: str | None = None) -> ParsedTitle:
    raw = video_title.strip()
    featuring = None
    feat = _FEAT.search(raw)
    if feat:
        featuring = feat.group(1).strip()
        raw = (raw[: feat.start()] + raw[feat.end() :]).strip()
    text = _strip_junk(raw)

    quoted = _QUOTED.match(text)
    if quoted:
        return ParsedTitle(quoted["artist"].strip(), quoted["title"].strip(), featuring)

    parts = _SEPARATORS.split(text, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        artist, title = parts[0].strip(), parts[1].strip()
        return ParsedTitle(artist, _strip_junk(title), featuring)

    return ParsedTitle(clean_channel(channel), text, featuring)


def normalize(text: str | None) -> str:
    """Lowercase, drop punctuation and accents-insensitive-ish spacing, for comparisons."""
    import unicodedata

    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", text.lower())
    text = re.sub(r"\b(the|a|an)\b", " ", text)
    text = re.sub(r"[^\w]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def similarity(a: str | None, b: str | None) -> float:
    from difflib import SequenceMatcher

    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    # "Beyonce" vs "Beyonce, Jay-Z": containment is a strong signal.
    if na in nb or nb in na:
        ratio = max(ratio, 0.9)
    return ratio
