"""Bring an existing folder of music into the library, tidied like everything else.

The folder you point at is only ever *read*: songs are copied (MP3 as they are, WMA and other
formats converted to MP3) into the library, so your old folder stays as an archive.

Each file gets a name from the best evidence it has, in this order: its own tags, a naming
pattern the whole folder follows ("Artist - Title", "Title  Artist"...), the artist folder it
sits in. Where that is clear it is filed under the artist. Where it isn't, a song from a mix
folder goes to ``Mixes/<mix name>`` and any other song waits in Review with a guess filled in.
A song is skipped as a duplicate only when it is certainly the same recording.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
from mutagen.id3 import ID3

from . import library
from .titles import _strip_junk, normalize

AUDIO = {".mp3", ".wma", ".m4a", ".flac", ".ogg", ".opus", ".wav", ".aac"}
CONFIDENT = 0.85
DUP_SECONDS = 3.0

_GENERIC_FOLDER = re.compile(
    r"\b(mp3|mp3s|music|musica|songs|pop|rock|jazz|ambient|citypop|city pop|misc|various|new|old|"
    r"temp|downloads?|favou?rites?|singles|samsung|playlist|mix|mixes|mixtape|compilation|hits)\b"
    r"|^\d{1,2}[-_.]\d{1,2}(?:[-_.]\d{2,4})?(\b|$)",
    re.IGNORECASE,
)
_MIXLIKE = re.compile(
    r"\b(mix|mixtape|vol(?:ume)?\.?\s*\d+|compilation|playlist|best of|hits|collection|ost|"
    r"soundtrack|sessions?)\b",
    re.IGNORECASE,
)
_DISC = re.compile(r"^(?:cd|disc|disk)\s*\d+$", re.IGNORECASE)
_ALBUM_FOLDER = re.compile(
    r"^(?:(?P<y1>\d{4})\s*[-–.]\s*)?(?P<name>.+?)(?:\s*[\(\[](?P<y2>\d{4})[\)\]])?$"
)
_JUNK_TAG = re.compile(
    r"^(?:unknown(?:\s+artist)?|untitled|track\s*\d+|audiotrack.*|artist|title|various.*|n/?a)$",
    re.IGNORECASE,
)
_COPY_SUFFIX = re.compile(r"\s*\(\d\)$")
_NUM_STRICT = re.compile(r"^\s*[-–]?\s*(\d{1,3})\s*[-.)_:]\s*(?=\S)")
_NUM_LOOSE = re.compile(r"^\s*(\d{1,3})\s+(?=\D)")
_VERSIONY = re.compile(
    r"\b(cover|covers|live|mashup|session|sessions|performs?|performance|karaoke)\b", re.IGNORECASE
)


# --- reading -----------------------------------------------------------------------------


@dataclass
class Entry:
    path: Path
    rel: tuple[str, ...]  # folders under the root, then the file name
    size: int = 0
    duration: float | None = None
    tags: dict = field(default_factory=dict)
    has_cover: bool = False
    # decided by plan():
    kind: str = "review"  # artist | mix | review | duplicate
    artist: str | None = None
    title: str = ""
    album: str | None = None
    album_artist: str | None = None
    year: int | None = None
    track_no: int | None = None
    confidence: float = 0.0
    reason: str = ""
    mix: str | None = None
    duplicate_of: Path | None = None

    @property
    def folder(self) -> tuple[str, ...]:
        return self.rel[:-1]

    @property
    def convert(self) -> bool:
        return self.path.suffix.lower() != ".mp3"


def _first(value) -> str:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    return str(value).strip()


def _number(text: str) -> int | None:
    m = re.match(r"\s*(\d{1,3})", text or "")
    return int(m.group(1)) if m else None


def _year(text: str) -> int | None:
    m = re.search(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", text or "")
    return int(m.group(1)) if m else None


def read_tags(path: Path) -> tuple[dict, float | None, bool]:
    """(tags, duration seconds, has an embedded cover). Never raises on a bad file."""
    tags = {"artist": "", "title": "", "album": "", "albumartist": "", "track": None, "year": None}
    try:
        f = mutagen.File(path, easy=path.suffix.lower() != ".wma")
    except Exception:  # noqa: BLE001 - a corrupt file must not stop the scan
        return tags, None, False
    if f is None:
        return tags, None, False
    duration = getattr(getattr(f, "info", None), "length", None)
    t = f.tags or {}
    try:
        if path.suffix.lower() == ".wma":
            tags["artist"] = _first(t.get("Author", ""))
            tags["title"] = _first(t.get("Title", ""))
            tags["album"] = _first(t.get("WM/AlbumTitle", ""))
            tags["albumartist"] = _first(t.get("WM/AlbumArtist", ""))
            tags["track"] = _number(_first(t.get("WM/TrackNumber", "")))
            tags["year"] = _year(_first(t.get("WM/Year", "")))
        else:
            tags["artist"] = _first(t.get("artist", ""))
            tags["title"] = _first(t.get("title", ""))
            tags["album"] = _first(t.get("album", ""))
            tags["albumartist"] = _first(t.get("albumartist", ""))
            tags["track"] = _number(_first(t.get("tracknumber", "")))
            tags["year"] = _year(_first(t.get("date", "")))
    except Exception:  # noqa: BLE001
        pass
    cover = False
    if path.suffix.lower() == ".mp3":
        try:
            cover = bool(ID3(path).getall("APIC"))
        except Exception:  # noqa: BLE001
            cover = False
    return tags, duration, cover


def scan(root: Path) -> list[Entry]:
    """Every audio file under root (read-only), with its tags."""
    out: list[Entry] = []
    for path in sorted(root.rglob("*")):
        if path.name.startswith(".") or path.suffix.lower() not in AUDIO or not path.is_file():
            continue
        tags, duration, cover = read_tags(path)
        rel = path.relative_to(root).parts
        out.append(Entry(path, rel, path.stat().st_size, duration, tags, cover))
    return out


def embedded_cover(path: Path) -> bytes | None:
    """The picture inside a file, or a cover/folder image next to it."""
    try:
        f = mutagen.File(path)
        if path.suffix.lower() == ".mp3":
            frames = ID3(path).getall("APIC")
            if frames:
                return frames[0].data
        elif f is not None and getattr(f, "tags", None) and "covr" in f.tags:
            return bytes(f.tags["covr"][0])
    except Exception:  # noqa: BLE001
        pass
    for name in ("cover.jpg", "folder.jpg", "cover.png", "folder.png", "front.jpg"):
        side = path.parent / name
        if side.is_file():
            return side.read_bytes()
    return None


def content_id(path: Path) -> str:
    """A stable id for a file, so a rerun recognises it. Size plus the start and end of the file."""
    size = path.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with path.open("rb") as f:
        h.update(f.read(65536))
        if size > 131072:
            f.seek(-65536, 2)
            h.update(f.read(65536))
    return "import:" + h.hexdigest()[:20]


# --- understanding names -----------------------------------------------------------------


def strict_key(text: str | None) -> str:
    """Normalised text that keeps bracketed words, so "Gaetano (Live)" differs from "Gaetano"."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return re.sub(r"[^\w]+", "", text)


def _tidy_case(name: str) -> str:
    """ "MARK KNOPFLER" -> "Mark Knopfler" when the name is all capitals or all lower case."""
    letters = [c for c in name if c.isalpha()]
    if letters and (all(c.isupper() for c in letters) or all(c.islower() for c in letters)):
        small = {"and", "of", "the", "de", "la", "el", "y", "e"}
        words = [
            w if (i and w.lower() in small) else w.capitalize() for i, w in enumerate(name.split())
        ]
        return " ".join(words)
    return name


def _split_number(stem: str, numbered_folder: bool) -> tuple[int | None, str]:
    stem = _COPY_SUFFIX.sub("", stem)
    m = _NUM_STRICT.match(stem)
    if m is None and numbered_folder:
        m = _NUM_LOOSE.match(stem)
    if m:
        return int(m.group(1)), stem[m.end() :].strip()
    return None, stem.strip()


def _patterns(rest: str) -> dict[str, tuple[str, str]]:
    """The ways a file name could split into (artist, title)."""
    found: dict[str, tuple[str, str]] = {}
    parts = re.split(r"\s+[-–—]\s+", rest, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        found["dash"] = (parts[0].strip(), _strip_junk(parts[1]))
    parts = re.split(r"\s{2,}", rest.strip(), maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        found["space2"] = (parts[1].strip(), _strip_junk(parts[0]))
    m = re.match(r"^(.+?)\s+by\s+(.+)$", rest, re.IGNORECASE)
    if m:
        found["by"] = (m.group(2).strip(), _strip_junk(m.group(1)))
    return found


def _album_from_folders(folders: tuple[str, ...]) -> tuple[str | None, int | None]:
    """An album name (and year) from the folder a song sits in, skipping "CD 1" and the like."""
    for name in reversed(folders[1:]):  # [0] is the top-level folder: the artist or a collection
        if _DISC.match(name.strip()) or _GENERIC_FOLDER.fullmatch(name.strip()):
            continue
        m = _ALBUM_FOLDER.match(name.strip())
        album = (m["name"] if m else name).strip(" -–")
        return album or None, _year(m["y1"] or m["y2"] or "") if m else None
    return None, None


def _artist_like(name: str) -> bool:
    """A top-level folder that is plausibly one artist's name rather than a collection."""
    return bool(name.strip()) and not _GENERIC_FOLDER.search(name) and not _MIXLIKE.search(name)


# --- planning ----------------------------------------------------------------------------


def plan(
    entries: list[Entry], owned: list[tuple[str, str, float | None]] | None = None
) -> list[Entry]:
    """Decide what every entry is and where it goes. Mutates and returns the entries."""
    # Known artists: every artist found in a tag, plus top-level folders confirmed by tags.
    tag_artists: Counter[str] = Counter()
    for e in entries:
        for a in (e.tags.get("artist"), e.tags.get("albumartist")):
            if a and not _JUNK_TAG.match(a):
                tag_artists[normalize(a)] += 1
    known = set(tag_artists)

    by_top: dict[str, list[Entry]] = defaultdict(list)
    by_dir: dict[tuple[str, ...], list[Entry]] = defaultdict(list)
    for e in entries:
        by_top[e.rel[0] if len(e.rel) > 1 else ""].append(e)
        by_dir[e.folder].append(e)

    # Which top-level folders are one artist's folder?
    artist_folder: dict[str, str] = {}
    for top, files in by_top.items():
        if not top:
            continue
        votes = Counter(
            normalize(e.tags["artist"])
            for e in files
            if e.tags.get("artist") and not _JUNK_TAG.match(e.tags["artist"])
        )
        top_norm = normalize(top)
        if (
            votes
            and votes.most_common(1)[0][0] == top_norm
            and votes[top_norm] >= 0.5 * sum(votes.values())
        ):
            artist_folder[top] = next(
                e.tags["artist"] for e in files if normalize(e.tags.get("artist")) == top_norm
            )
            known.add(top_norm)
        elif _artist_like(top):
            plain = sum(
                1 for e in files if not _patterns(_split_number(Path(e.rel[-1]).stem, True)[1])
            )
            if plain >= 0.7 * len(files):  # "NN Title" files: the folder names the artist
                artist_folder[top] = _tidy_case(top)

    # Does each folder number its files, and does it follow one naming pattern?
    numbered: dict[tuple[str, ...], bool] = {}
    convention: dict[tuple[str, ...], str] = {}
    for folder, files in by_dir.items():
        stems = [Path(e.rel[-1]).stem for e in files]
        numbered[folder] = sum(
            1 for s in stems if _NUM_STRICT.match(s) or _NUM_LOOSE.match(s)
        ) >= 0.6 * len(files)
        counts: Counter[str] = Counter()
        for s in stems:
            for name in _patterns(_split_number(s, numbered[folder])[1]):
                counts[name] += 1
        if counts and len(files) >= 3:
            name, n = counts.most_common(1)[0]
            if n >= 0.7 * len(files):
                convention[folder] = name

    for e in entries:
        _decide(e, known, artist_folder, numbered.get(e.folder, False), convention.get(e.folder))

    _mark_duplicates(entries, owned or [])
    return entries


def _decide(
    e: Entry, known: set[str], artist_folder: dict[str, str], numbered: bool, convention: str | None
) -> None:
    top = e.rel[0] if len(e.rel) > 1 else ""
    stem = Path(e.rel[-1]).stem
    number, rest = _split_number(stem, numbered)
    e.track_no = e.tags.get("track") or number
    folder_album, folder_year = _album_from_folders(e.folder)
    e.album = e.tags.get("album") or None
    e.album_artist = e.tags.get("albumartist") or None
    e.year = e.tags.get("year") or folder_year
    if not e.album and folder_album and top in artist_folder:
        e.album = folder_album

    t_artist, t_title = e.tags.get("artist", ""), e.tags.get("title", "")
    good_tags = (
        t_artist and t_title and not _JUNK_TAG.match(t_artist) and not _JUNK_TAG.match(t_title)
    )
    if good_tags:
        e.kind, e.artist, e.title, e.confidence = "artist", t_artist, t_title, 1.0
        e.reason = "from its tags"
        return

    patterns = _patterns(rest)
    clean_rest = _strip_junk(rest)
    artist = title = None
    conf, why = 0.0, ""
    pattern = convention if convention in patterns else ("dash" if "dash" in patterns else None)
    if pattern:
        artist, title = patterns[pattern]
        if pattern == "dash":
            left, right = patterns["dash"]
            right_known = normalize(right) in known or any(
                normalize(right).startswith(k + " ") for k in known if k
            )
            if right_known and normalize(left) not in known:
                artist, title = right, left  # "Title - Artist"
            conf, why = 0.85, 'from the file name ("Artist - Title")'
        else:
            conf, why = 0.85, "from the folder's naming pattern"
        if convention is None and normalize(artist) not in known and top in artist_folder:
            # an artist folder holding "Something - Something": the left part may be a title
            conf, why = 0.6, "file name is ambiguous"
    elif top in artist_folder and not patterns:
        artist, title = artist_folder[top], clean_rest
        conf, why = 0.85, f"from its folder ({top})"
    else:
        title = clean_rest

    if artist and ("(" in artist or _VERSIONY.search(stem)):
        conf = min(conf, 0.6)
        why = "looks like a cover, live take or credit in brackets"
    if (
        artist
        and top in artist_folder
        and normalize(artist) not in known
        and normalize(artist) != normalize(artist_folder[top])
        and conf >= CONFIDENT
        and convention is None
    ):
        conf = 0.6
    if tags_title := (t_title and not _JUNK_TAG.match(t_title)):
        title = title or t_title
    e.title = (title or clean_rest or stem).strip()
    e.artist = artist or (t_artist if t_artist and not _JUNK_TAG.match(t_artist) else None)
    e.confidence = conf if artist else 0.0
    e.reason = why or "no artist found"
    parent = e.folder[-1] if e.folder else ""
    if e.confidence >= CONFIDENT:
        e.kind = "artist"
    elif parent and (_MIXLIKE.search(parent) or (len(e.folder) >= 2 and top not in artist_folder)):
        e.kind, e.mix = "mix", parent
        e.album = parent
        e.album_artist = "Various Artists"
        e.year = None
        e.reason = f"no clear artist: filed under Mixes/{parent}"
    else:
        e.kind = "review"
        if not e.artist and top in artist_folder:
            e.artist = artist_folder[top]
        e.reason = (why or "no artist found") + ": check it in Review"
    _ = tags_title


def _mark_duplicates(entries: list[Entry], owned: list[tuple[str, str, float | None]]) -> None:
    """Skip a song only when it is certainly the same recording: same artist, same title
    including bracketed words (a "(Live)" is a different song), and the same length."""
    seen: dict[tuple[str, str], list[Entry]] = defaultdict(list)
    for e in sorted(entries, key=lambda e: (-e.size, str(e.path))):  # keep the biggest copy
        if e.kind == "mix" or not e.artist:
            continue
        key = (strict_key(e.artist), strict_key(e.title))
        for other in seen[key]:
            if _same_length(e.duration, other.duration):
                e.kind, e.duplicate_of = "duplicate", other.path
                e.reason = f"same song as {other.path.name}"
                break
        else:
            seen[key].append(e)
    for e in entries:
        if e.kind == "duplicate" or e.kind == "mix" or not e.artist:
            continue
        for a, t, d in owned:
            same = strict_key(a) == strict_key(e.artist) and strict_key(t) == strict_key(e.title)
            if same and _same_length(e.duration, d):
                e.kind, e.reason = "duplicate", "already in your library"
                break


def _same_length(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= DUP_SECONDS


def destination(e: Entry) -> str:
    """Where the song will be filed, for the preview."""
    if e.kind == "mix":
        return f"Mixes/{library.safe_name(e.mix)}"
    if e.kind == "duplicate":
        return "(skipped)"
    return f"{library.safe_name(e.artist, 'Unknown Artist')}/" + (
        library.safe_name(e.album) if e.album else "Singles"
    )


def folder_key(e: Entry) -> str:
    """Identifies the folder a mix song sits in, for the per-folder choices in the preview."""
    return "/".join(e.folder)


def apply_overrides(
    entries: list[Entry], keep: set[str] | None = None, artists: dict[str, str] | None = None
) -> None:
    """Apply the choices made in the preview.

    keep: relative paths ("a/b.mp3") of songs flagged as duplicates that should be imported anyway.
    artists: mix folder -> artist; every song of that folder is filed under the artist instead.
    """
    keep = keep or set()
    artists = {k: v.strip() for k, v in (artists or {}).items() if v and v.strip()}
    for e in entries:
        if e.kind == "duplicate" and "/".join(e.rel) in keep:
            e.kind = "artist" if e.artist else "review"
            e.reason = "you chose to keep this copy"
            e.duplicate_of = None
        if e.kind == "mix" and folder_key(e) in artists:
            e.kind, e.artist = "artist", artists[folder_key(e)]
            e.album = e.album_artist = e.mix = None
            e.confidence, e.reason = 1.0, "you chose this artist for the folder"
