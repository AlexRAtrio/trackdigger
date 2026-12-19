import pytest

from trackdigger.titles import clean_channel, normalize, parse_title, similarity


@pytest.mark.parametrize(
    ("raw", "artist", "title"),
    [
        ("Mariya Takeuchi - Plastic Love (Official Audio)", "Mariya Takeuchi", "Plastic Love"),
        ("Daft Punk – Something About Us [HD]", "Daft Punk", "Something About Us"),
        ("Queen - Bohemian Rhapsody (Official Video Remastered)", "Queen", "Bohemian Rhapsody"),
        ("Lucio Battisti - Emozioni (Remastered 2019)", "Lucio Battisti", "Emozioni"),
        ("ABBA — Dancing Queen | Lyrics", "ABBA", "Dancing Queen"),
        ('Mina "Se telefonando"', "Mina", "Se telefonando"),
        (
            "Tatsuro Yamashita - Ride on Time (Lyric Video) [4K]",
            "Tatsuro Yamashita",
            "Ride on Time",
        ),
        ("Hiroshi Sato - Say Goodbye 【Official Audio】", "Hiroshi Sato", "Say Goodbye"),
    ],
)
def test_parse_artist_and_title(raw, artist, title):
    p = parse_title(raw)
    assert (p.artist, p.title) == (artist, title)


def test_featuring_is_split_out():
    p = parse_title("Calvin Harris - Feels (feat. Pharrell Williams) [Official Video]")
    assert p.artist == "Calvin Harris"
    assert p.title == "Feels"
    assert p.featuring == "Pharrell Williams"


def test_no_separator_falls_back_to_channel():
    p = parse_title("Plastic Love", channel="Mariya Takeuchi - Topic")
    assert p.artist == "Mariya Takeuchi"
    assert p.title == "Plastic Love"


def test_hyphenated_names_are_kept():
    p = parse_title("Jay-Z - 99 Problems")
    assert p.artist == "Jay-Z"


def test_clean_channel():
    assert clean_channel("ArtistVEVO") == "Artist"
    assert clean_channel(None) is None


def test_similarity():
    assert similarity("Plastic Love", "plastic love!") == 1.0
    assert similarity("Beyoncé", "Beyonce") == 1.0
    assert similarity("The Beatles", "Beatles") == 1.0
    assert similarity("Beyonce", "Beyonce, Jay-Z") >= 0.9
    assert similarity("Plastic Love", "Ride on Time") < 0.5
    assert normalize("Song (Live at X)") == "song"


def test_error_messages_lose_terminal_colours():
    from trackdigger.youtube import _friendly

    msg = "\x1b[0;31mERROR:\x1b[0m [youtube] x: Video unavailable"
    assert _friendly(msg) == "[youtube] x: Video unavailable"
