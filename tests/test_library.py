from pathlib import Path

from trackdigger import audio, library

from .conftest import COVER, make_tone


def test_safe_name_works_on_windows():
    assert library.safe_name('AC/DC: "Live?"') == "AC_DC_ _Live__"
    assert library.safe_name("CON") == "_CON"
    assert library.safe_name("  dots...  ") == "dots"
    assert library.safe_name("") == "Unknown"
    assert len(library.safe_name("x" * 500)) == 120


def test_track_paths():
    lib = Path("/lib")
    p = library.track_path(
        lib, artist="Mariya Takeuchi", title="Plastic Love", album="Variety", year=1984, track_no=1
    )
    assert p == lib / "Mariya Takeuchi" / "Variety (1984)" / "01 - Plastic Love.mp3"
    p = library.track_path(lib, artist="X", title="Y", album=None, year=None, track_no=None)
    assert p == lib / "X" / "Y.mp3"
    p = library.track_path(lib, artist=None, title="Y", album=None, year=None, track_no=None)
    assert p.parent.name == library.UNKNOWN_ARTIST


def test_tags_round_trip(tmp_path):
    from mutagen.id3 import ID3

    mp3 = audio.render_mp3(make_tone(tmp_path / "a.m4a", 2), tmp_path / "a.mp3")
    library.write_tags(
        mp3,
        artist="A",
        title="T",
        album="Al",
        album_artist="AA",
        year=1999,
        track_no=4,
        cover_jpeg=COVER,
        video_id="vid",
    )
    tags = ID3(mp3)
    assert tags.version[:2] == (2, 3)
    assert str(tags["TIT2"]) == "T" and str(tags["TPE2"]) == "AA" and str(tags["TRCK"]) == "4"
    assert tags.getall("APIC")[0].data == COVER
    assert library.read_video_id(mp3) == "vid"

    # Re-tagging replaces everything rather than piling up frames.
    library.write_tags(
        mp3,
        artist="B",
        title="T2",
        album=None,
        album_artist=None,
        year=None,
        track_no=None,
        cover_jpeg=None,
        video_id="vid",
    )
    tags = ID3(mp3)
    assert str(tags["TPE1"]) == "B" and "TALB" not in tags and not tags.getall("APIC")


def test_unique_path_never_overwrites_another_song(tmp_path):
    mp3 = audio.render_mp3(make_tone(tmp_path / "a.m4a", 1), tmp_path / "song.mp3")
    library.write_tags(
        mp3,
        artist=None,
        title="x",
        album=None,
        album_artist=None,
        year=None,
        track_no=None,
        cover_jpeg=None,
        video_id="first",
    )
    assert library.unique_path(mp3, "first") == mp3
    assert library.unique_path(mp3, "second").name == "song (2).mp3"


def test_canonical_album_names():
    assert library.canonical_album("Mainstream (Deluxe Edition)") == ("Mainstream", None)
    assert library.canonical_album("Mainstream +") == ("Mainstream", None)
    assert library.canonical_album("Oroscopo (feat. Takagi & Ketra) - Single") == (
        "Oroscopo",
        "single",
    )
    assert library.canonical_album("Abbey Road (Remastered 2009)") == ("Abbey Road", None)
    assert library.canonical_album("Help! - EP") == ("Help!", "ep")
    assert library.album_key("The Band", "X (Deluxe)") == library.album_key("Band", "x")


def test_discs_of_one_album_share_a_name():
    from trackdigger.library import canonical_album

    for raw in (
        "Alchemy - Disc Two",
        "Alchemy - Disc One",
        "Alchemy (CD 2)",
        "Alchemy [Disc 1]",
        "Alchemy Disc 2",
    ):
        assert canonical_album(raw)[0] == "Alchemy", raw
    assert canonical_album("Just One Night Disc 1")[0] == "Just One Night"
    assert canonical_album("Private Investigations (CD 1)")[0] == "Private Investigations"
    assert canonical_album("Discovery")[0] == "Discovery"
    assert canonical_album("Mainstream (Deluxe Edition)")[0] == "Mainstream"


def test_every_unknown_artist_is_one_artist_and_the_phone_always_has_a_genre(tmp_path):
    from trackdigger.library import UNKNOWN_ARTIST, clean_artist, is_unknown_artist, track_path

    for raw in ("Unknown", "<UNKNOWN>", "Intérprete desconocido", "none", "", " Unknown Artist "):
        assert is_unknown_artist(raw) and clean_artist(raw) == UNKNOWN_ARTIST
    assert not is_unknown_artist("Unknowns Band")
    a = track_path(tmp_path, artist="<UNKNOWN>", title="X", album=None, year=None, track_no=None)
    b = track_path(tmp_path, artist="Unknown", title="Y", album=None, year=None, track_no=None)
    assert a.parent == b.parent == tmp_path / UNKNOWN_ARTIST


def test_various_and_unknown_artists_are_one_entry_on_top():
    from trackdigger import library

    songs = [
        ("10cc", None),
        ("Beck", "Various Artists"),
        ("Unknown Artist", None),
        (None, None),
        ("Abba", "Abba"),
    ]
    names = {library.listed_artist(a, b) for a, b in songs}
    assert sorted(names, key=library.artist_order) == ["_Various Artists", "10cc", "Abba"]
