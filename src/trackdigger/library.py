"""Where files go in the library: Artist/Album (Year)/NN - Title.mp3, with a cover.jpg per album."""

from __future__ import annotations

import contextlib
import re
import unicodedata
from pathlib import Path

from mutagen.id3 import (
    APIC,
    ID3,
    TALB,
    TCON,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TRCK,
    TXXX,
    WOAS,
    ID3NoHeaderError,
)

UNKNOWN_ARTIST = "Unknown Artist"
_UNKNOWN_NAMES = {
    "",
    "unknown",
    "unknown artist",
    "unknown artists",
    "no artist",
    "none",
    "null",
    "n/a",
    "?",
    "-",
    "desconocido",
    "artista desconocido",
    "interprete desconocido",
    "intérprete desconocido",
    "artiste inconnu",
    "sconosciuto",
    "unbekannt",
}


def is_unknown_artist(name: str | None) -> bool:
    """'Unknown', '<UNKNOWN>', 'Intérprete desconocido', 'None', blank...: all one artist."""
    return (name or "").strip().strip("<>[]() ").lower() in _UNKNOWN_NAMES


def clean_artist(name: str | None) -> str | None:
    """The artist, or the single 'Unknown Artist' when the name says nobody."""
    if name is None:
        return None
    return UNKNOWN_ARTIST if is_unknown_artist(name) else name


# Mixes, compilations and songs by nobody known are one entry in lists of artists, always on top.
VARIOUS_LISTED = "_Various Artists"


def listed_artist(artist: str | None, album_artist: str | None) -> str:
    """The name a song is listed under in the sidebar. (The phone app does the same.)"""
    name = album_artist or artist
    if is_unknown_artist(name) or name.strip().lower() == "various artists":
        return VARIOUS_LISTED
    return name


def artist_order(name: str) -> tuple[bool, str]:
    return name != VARIOUS_LISTED, name.lower()


_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_name(text: str | None, fallback: str = "Unknown", max_len: int = 120) -> str:
    """A file or folder name that works on macOS, Windows, Linux and Android storage."""
    text = unicodedata.normalize("NFC", (text or "").strip())
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        text = fallback
    if text.upper().split(".")[0] in _WINDOWS_RESERVED:
        text = f"_{text}"
    if len(text) > max_len:
        text = text[:max_len].rstrip(" .")
    return text


_EDITION = re.compile(
    r"\s*[\(\[][^\)\]]*\b(?:deluxe|expanded|remaster(?:ed)?|anniversary|special|bonus|"
    r"edition|version|reissue|collector'?s|super)\b[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
_ALBUM_FEAT = re.compile(
    r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring|with)\s[^\)\]]*[\)\]]", re.IGNORECASE
)
# "Alchemy - Disc Two", "Just One Night Disc 1", "Private Investigations (CD 1)": one album
_DISC_WORDS = r"(?:dis[ck]|cd)\s*(?:\d+|one|two|three|four|five|six|i{1,3}|iv)"
_DISC = re.compile(
    rf"(?:\s*[-–:,]\s*|\s+)(?:{_DISC_WORDS})\s*$|\s*[\(\[]\s*{_DISC_WORDS}\s*[\)\]]",
    re.IGNORECASE,
)
_KIND_SUFFIX = re.compile(r"\s+-\s+(single|ep)\s*$", re.IGNORECASE)


def canonical_album(name: str | None) -> tuple[str | None, str | None]:
    """'Mainstream (Deluxe Edition)' -> ('Mainstream', None); 'Oroscopo (feat. X) - Single' ->
    ('Oroscopo', 'single'). Editions of one album share a folder and a tag."""
    if not name:
        return None, None
    kind = None
    m = _KIND_SUFFIX.search(name)
    if m:
        kind = m.group(1).lower()
        name = name[: m.start()]
    name = _ALBUM_FEAT.sub("", name)
    previous = None
    while previous != name:
        previous = name
        name = _EDITION.sub("", name)
    name = _DISC.sub("", name)
    name = re.sub(r"\s*\+\s*$", "", name).strip(" -")
    return (name or None), kind


def album_key(artist: str | None, album: str | None) -> tuple[str, str]:
    from .titles import normalize

    return normalize(artist), normalize(canonical_album(album)[0])


def read_cover(path: Path) -> bytes | None:
    try:
        frames = ID3(path).getall("APIC")
    except Exception:
        return None
    return frames[0].data if frames else None


def album_dir(
    library: Path,
    artist: str | None,
    album: str | None,
    year: int | None,
    album_artist: str | None = None,
) -> Path:
    folder_artist = safe_name(clean_artist(album_artist or artist), UNKNOWN_ARTIST)
    if not album:
        return library / folder_artist
    name = f"{album} ({year})" if year else album
    return library / folder_artist / safe_name(name)


def track_path(
    library: Path,
    *,
    artist: str | None,
    title: str,
    album: str | None,
    year: int | None,
    track_no: int | None,
    album_artist: str | None = None,
    in_album_folder: bool = True,
    mix: bool = False,
) -> Path:
    """Where a song goes. Songs outside an album folder sit directly in the artist's folder;
    their album tag still names the album. Songs from an imported mix go to Mixes/<mix name>/."""
    if mix:
        stem = safe_name(f"{artist} - {title}" if artist else title)
        if track_no:
            stem = f"{track_no:02d} - {stem}"
        return library / "Mixes" / safe_name(album, "Mix") / f"{stem}.mp3"
    if not in_album_folder or not album:
        # Loose songs live under the song's own artist, even when the album is by someone else.
        return (
            library
            / safe_name(clean_artist(artist or album_artist), UNKNOWN_ARTIST)
            / f"{safe_name(title)}.mp3"
        )
    folder = album_dir(library, artist, album, year, album_artist)
    stem = safe_name(title)
    if album and track_no:
        stem = f"{track_no:02d} - {stem}"
    elif album_artist and artist and album_artist != artist:
        stem = f"{safe_name(artist)} - {stem}"
    return folder / f"{stem}.mp3"


def unique_path(path: Path, video_id: str) -> Path:
    """Avoid overwriting a different song that happens to have the same name."""
    if not path.exists() or read_video_id(path) == video_id:
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists() or read_video_id(candidate) == video_id:
            return candidate
        n += 1


def write_tags(
    path: Path,
    *,
    artist: str | None,
    title: str,
    album: str | None,
    album_artist: str | None,
    year: int | None,
    track_no: int | None,
    cover_jpeg: bytes | None,
    video_id: str,
    genre: str | None = None,
) -> None:
    """ID3v2.3 tags (the version phone and Windows players read most reliably)."""
    with contextlib.suppress(ID3NoHeaderError):
        ID3(path).delete(path)  # start clean, so a re-render never keeps stale frames
    tags = ID3()
    tags.add(TIT2(encoding=3, text=title))
    if artist:
        tags.add(TPE1(encoding=3, text=artist))
    if album:
        tags.add(TALB(encoding=3, text=album))
    if album_artist or artist:
        tags.add(TPE2(encoding=3, text=album_artist or artist))
    if genre:
        tags.add(TCON(encoding=3, text=genre))
    if year:
        tags.add(TDRC(encoding=3, text=str(year)))
    if track_no:
        tags.add(TRCK(encoding=3, text=str(track_no)))
    if cover_jpeg:
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover_jpeg))
    tags.add(TXXX(encoding=3, desc="TRACKDIGGER_VIDEO_ID", text=video_id))
    if not video_id.startswith("import:"):
        tags.add(WOAS(url=f"https://www.youtube.com/watch?v={video_id}"))
    tags.save(path, v2_version=3)


def read_video_id(path: Path) -> str | None:
    try:
        frames = ID3(path).getall("TXXX:TRACKDIGGER_VIDEO_ID")
    except Exception:
        return None
    return str(frames[0].text[0]) if frames else None


def write_folder_cover(folder: Path, cover_jpeg: bytes | None) -> None:
    """cover.jpg next to the songs, for file browsers and players that read folder art."""
    if not cover_jpeg:
        return
    target = folder / "cover.jpg"
    if not target.exists():
        folder.mkdir(parents=True, exist_ok=True)
        target.write_bytes(cover_jpeg)


def set_genre(path: Path, genre: str) -> bool:
    """Write the genre tag in place, touching nothing else. True if the file changed."""
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return False
    if [str(g) for g in tags.getall("TCON")] == [genre]:
        return False
    tags.setall("TCON", [TCON(encoding=3, text=genre)])
    tags.save(path, v2_version=3)
    return True
