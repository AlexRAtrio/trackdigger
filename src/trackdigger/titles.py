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
    # Italian, Spanish, French and German video labels
    r"(?:video|audio|videoclip|clip|lyric\s+video)\s+(?:ufficiale|oficial|officiel(?:le)?|offiziell)",
    r"(?:con\s+)?testo|letra|paroles|songtext",
    r"(?:official\s+)?(?:music\s+)?video\s+clip",
    r"visual(?:\s+video)?",
    r"prod\.?\s+(?:by\s+)?[^)\]]+",
)
_JUNK_ANY = re.compile(r"\b(?:" + "|".join(_JUNK_WORDS) + r")(?!\w)", re.IGNORECASE)


class _Junk:
    """Bracket text is junk if nothing but junk words and punctuation remain once removed."""

    @staticmethod
    def match(text: str) -> bool:
        rest = _JUNK_ANY.sub(" ", text)
        return bool(text.strip()) and not re.sub(r"[\W_]+", "", rest)


_JUNK = _Junk()
# Brackets that name a TV show, a date or a broadcast: "(Musikladen 11.03.1982)".
_DATED = re.compile(r"\b\d{1,2}[./-]\d{1,2}[./-](?:\d{2}|\d{4})\b")
# Channels that belong to a label or a TV station rather than to the artist.
_LABEL_CHANNEL = re.compile(
    r"\b(?:dischi|records?|recordings|music|musica|musique|vevo|label|edizioni|entertainment|"
    r"tv|channel|productions?|studios?|media|rai|radio|hits|official)\b",
    re.IGNORECASE,
)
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
    # How the artist was found: "separator" ("Artist - Song"), "quoted", "hints" (YouTube's own
    # music metadata), "query" (typed by the user) or "channel" (only the uploader's name).
    how: str = "separator"

    @property
    def confidence(self) -> float:
        """How sure we are of the artist and title from the video alone."""
        if self.how in ("hints", "query"):
            return 1.0
        if self.how in ("separator", "quoted"):
            return 0.9
        return 0.0 if not self.artist else 0.6 if looks_like_label(self.artist) else 0.75


def _strip_junk(text: str) -> str:
    def repl(m: re.Match) -> str:
        inner = m.group(1)
        junk = _JUNK.match(inner) or _FEAT.fullmatch(f"({inner})") or _DATED.search(inner)
        return "" if junk else m.group(0)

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


def looks_like_label(name: str | None) -> bool:
    return bool(name and _LABEL_CHANNEL.search(name))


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
        return ParsedTitle(quoted["artist"].strip(), quoted["title"].strip(), featuring, "quoted")

    parts = _SEPARATORS.split(text, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        artist, title = parts[0].strip(), parts[1].strip()
        return ParsedTitle(artist, _strip_junk(title), featuring)

    return ParsedTitle(clean_channel(channel), text, featuring, "channel")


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
